"""MCP server: the same graph tools for any MCP client (Claude Code, Claude Desktop, Cursor, ...).

    docker compose exec -T app python -m faultline.mcp_server            # stdio
    docker compose exec app python -m faultline.mcp_server --http        # streamable HTTP on :8091

Approving actions is deliberately missing: an agent can propose a fix, only a person in the UI can run it.
"""
from __future__ import annotations

import json
import os
import sys

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import agent, db

TENANT = os.environ.get("FAULTLINE_TENANT", "kestrel")
db.ensure_reader(TENANT)     # every read this server makes goes through the tenant's read-only database user

# Clients use these to decide what to ask a person about: reads are safe to run, a rollout changes what users get.
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
PROPOSES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
CHANGES = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)

server = MCPServer(
    name="hypocenter",
    instructions=(
        "Outage investigation over a FalkorDB graph of services, owners, changes, alerts and past incidents. "
        "Start an incident with rank_suspects. Actions you propose wait for human approval."),
)


def _call(name: str, **args) -> str:
    res, queries, err = agent.call_tool(TENANT, name, {k: v for k, v in args.items() if v is not None})
    if err:
        raise ValueError(err)
    return json.dumps({"result": res, "cypher": [q["cypher"] for q in queries]}, default=str)


@server.tool(annotations=READ, description="Open incidents (or all with status=null).")
def list_incidents(status: str | None = "open") -> str:
    from .db import Graph
    from . import tools
    return json.dumps(tools.list_incidents(Graph(TENANT), status), default=str)


@server.tool(annotations=READ, description="Incident details and alerts on its symptom service.")
def get_incident(incident_id: str) -> str:
    return _call("get_incident", incident_id=incident_id)


@server.tool(annotations=READ, description="Ranked root-cause suspects for an incident with factor breakdowns, paths, owners and a recommended action.")
def rank_suspects(incident_id: str) -> str:
    return _call("rank_suspects", incident_id=incident_id)


@server.tool(annotations=READ, description=(
    "Do the incident's two flag changes break only together? Compares the four groups of users (neither flag, only "
    "one, only the other, both) from the app's per-flag request counts: 'together' means each alone is harmless and "
    "both fail, so turning off one is enough. Read-only."))
def flag_interaction(incident_id: str, window: int | None = None) -> str:
    from .db import Graph
    from . import interaction
    return json.dumps(interaction.check(Graph(TENANT), incident_id, window=window), default=str)


@server.tool(annotations=READ, description=(
    "What the obvious fix would have done: undo the newest change before the incident, tried on a copy of the graph "
    "like any fix. Says whether it is the change the judge blames; if not, what it would clear, what would keep "
    "failing, and, when the guilty flag has a Flagsmith experiment, how many more users a minute it would keep failing."))
def obvious_fix(incident_id: str) -> str:
    from .db import Graph
    from . import flagsmith, proof
    g = Graph(TENANT)
    out = proof.obvious_fix(g, incident_id)
    if out.get("obvious") and not out.get("same"):
        out = {**out, "cost": flagsmith.wrong_fix_cost(g, incident_id)}
    return json.dumps(out, default=str)


@server.tool(annotations=READ, description=(
    "Who changed each flag among an incident's suspects, from Flagsmith (its webhook, an experiment's rollout segment, "
    "or the audit log): the person or API key, when, and the owning team. For the guilty flag, the first person to ask."))
def who_changed_it(incident_id: str) -> str:
    from .db import Graph
    from . import flagsmith
    card = flagsmith.incident_card(Graph(TENANT), incident_id)
    return json.dumps([{"flag": f["key"], "role": f["role"], "change": f["change"], **(f.get("changed_by") or {})}
                       for f in card["flags"]], default=str)


@server.tool(annotations=READ, description=(
    "Who got the guilty flag's variant: identities sampled from Flagsmith when the verdict landed, counted by trait "
    "(country, platform...), with the segment monitoring says is failing. Kept with the incident: after the fix nobody "
    "gets the variant."))
def who_got_it(incident_id: str) -> str:
    from .db import Graph
    from . import flagsmith
    out = flagsmith.affected(Graph(TENANT), incident_id) or {"available": False}
    return json.dumps({k: v for k, v in out.items() if k != "identities"} | {"identities": len(out.get("identities") or [])},
                      default=str)


@server.tool(annotations=READ, description=(
    "Before a change that touches feature flags ships (a pull request a coding agent is about to open): ship, review "
    "or hold for each flag, with every reason: the service's blast radius, incidents the flag caused before, its "
    "experiment's verdict now, open incidents pointing at it, and the first step a guarded rollout should take."))
def flag_check(flags: list[str], summary: str = "") -> str:
    from .db import Graph
    from . import flagcheck
    return json.dumps(flagcheck.check(Graph(TENANT), flags, summary), default=str)


@server.tool(annotations=READ, description="The same incident judged with the search capped at 1, 2, ... 5 hops below the symptom: what a one-hop look blames, and the depth from which the verdict stops changing.")
def depth_sweep(incident_id: str) -> str:
    return _call("depth_sweep", incident_id=incident_id)


@server.tool(annotations=READ, description="How an incident's failure spread: MSF over the alerting services, each call weighted by the gap between their first alerts. One tree per problem, read from the first service to alert.")
def spread_tree(incident_id: str) -> str:
    return _call("spread_tree", incident_id=incident_id)


@server.tool(annotations=READ, description="Every service that calls this one, directly or transitively, with hop counts (SSpaths walking CALLS backwards).")
def callers(service: str) -> str:
    return _call("callers", service=service)


@server.tool(annotations=READ, description="What people said in chat about these services, changes or incidents around an incident. Context, never proof.")
def chat_about(incident_id: str, names: list[str]) -> str:
    return _call("chat_about", incident_id=incident_id, names=names)


@server.tool(annotations=READ, description="Where a change came from: who made it, the chat discussion that led to it, its commits, what was said after, and any revert.")
def decision_trail(change_id: str) -> str:
    return _call("decision_trail", change_id=change_id)


@server.tool(annotations=READ, description="Look a name up anywhere in the graph, with near service names. Nothing found means it isn't modelled, not that it is safe.")
def find_named(name: str) -> str:
    return _call("find_named", name=name)


@server.tool(annotations=READ, description="Skeptic review of the leading suspect: what it doesn't explain, order, timing, margin. May overturn it. Returns the verdict, each check and a calibrated confidence.")
def challenge_leader(incident_id: str) -> str:
    return _call("challenge_leader", incident_id=incident_id)


@server.tool(annotations=READ, description="The evidence gate: eight named checks the leader must pass before it is called proven (in the graph, on a call path, there first, alerts climb the path, explains every alert, no rival survives, every claim checked, nothing failing off the graph), each with the Cypher that decided it. Verdict: confirmed, not_confident or cannot_prove. No path is never treated as safe.")
def evidence_gate(incident_id: str) -> str:
    return _call("evidence_gate", incident_id=incident_id)


@server.tool(annotations=READ, description="Before a change ships: if it broke its service, who would feel it (callers, entry points, journeys, teams paged); open incidents it would land in; what changes like it did there before; changes already stacked on it; who should review. Returns ship, review or hold with each reason. kind: deploy, config or flag. Read-only.")
def preflight_change(service: str, kind: str = "deploy", summary: str = "") -> str:
    return _call("preflight_change", service=service, kind=kind, summary=summary)


@server.tool(annotations=READ, description="The stored argument for an incident: every hypothesis (standing / overturned / rejected) with the evidence for and against it and what each piece cites.")
def argument(incident_id: str) -> str:
    return _call("argument", incident_id=incident_id)


@server.tool(annotations=READ, description="Follow an alert's CAUSED_BY links down to where it started, with each link's lag and confidence.")
def why(alert_id: str) -> str:
    return _call("why", alert_id=alert_id)


@server.tool(annotations=READ, description="The commits a deploy shipped, ranked: which one to look at first.")
def commits_in(change_id: str, incident_id: str | None = None) -> str:
    return _call("commits_in", change_id=change_id, incident_id=incident_id)


@server.tool(annotations=READ, description="Per team: deploys per week, change failure rate, time to restore, lead time.")
def delivery_metrics() -> str:
    return _call("delivery_metrics")


@server.tool(annotations=READ, description="User journeys (and SLOs) that need any of these services.")
def journeys_hit(services: list[str]) -> str:
    return _call("journeys_hit", services=services)


@server.tool(annotations=READ, description="Each journey's SLO and the 30-day error budget its incidents used.")
def slo_status() -> str:
    return _call("slo_status")


@server.tool(annotations=READ, description="Services a service depends on, with hop counts.")
def dependencies(service: str, max_hops: int = 5) -> str:
    return _call("dependencies", service=service, max_hops=max_hops)


@server.tool(annotations=READ, description="Call paths from one service down to another.")
def paths_between(source: str, target: str) -> str:
    return _call("paths_between", source=source, target=target)


@server.tool(annotations=READ, description="Resolved incidents caused on a service: cause, fix and lesson.")
def similar_incidents(service: str, kind: str | None = None) -> str:
    return _call("similar_incidents", service=service, kind=kind)


@server.tool(annotations=READ, description="Owning team and on-call person for a service.")
def who_owns(service: str) -> str:
    return _call("who_owns", service=service)


@server.tool(annotations=READ, description="Everything that calls a service, internet-facing entry points, and its PageRank rank.")
def blast_radius(service: str) -> str:
    return _call("blast_radius", service=service)


@server.tool(annotations=READ, description="What-if before you ship: if a service failed, the waves in which alerts would arrive, entry points hit, teams paged.")
def simulate_failure(service: str) -> str:
    return _call("simulate_failure", service=service)


@server.tool(annotations=READ, description="The team's runbooks for a service.")
def runbooks(service: str) -> str:
    return _call("runbooks", service=service)


@server.tool(annotations=READ, description="WCC over the alerting services under an incident's symptom: each connected group of alerts is a separate problem.")
def alert_clusters(incident_id: str) -> str:
    return _call("alert_clusters", incident_id=incident_id)


@server.tool(annotations=READ, description="algo.SPpaths: the k shortest call paths from one service down to another.")
def failure_paths(source: str, target: str, k: int = 3) -> str:
    return _call("failure_paths", source=source, target=target, k=k)


@server.tool(annotations=READ, description="Betweenness over CALLS: the services the most call paths run through.")
def single_points_of_failure(limit: int = 8) -> str:
    return _call("single_points_of_failure", limit=limit)


@server.tool(annotations=READ, description="Label propagation over CALLS: groups of services that mostly talk to each other, with their teams.")
def failure_domains() -> str:
    return _call("failure_domains")


@server.tool(annotations=READ, description="Who actually knows a service: fixes they approved there, changes they made, owning team.")
def experts(service: str) -> str:
    return _call("experts", service=service)


@server.tool(annotations=READ, description="Full-text search over past lessons, changes, alerts and incident titles.")
def search_memory(query: str) -> str:
    return _call("search_memory", query=query)


@server.tool(annotations=READ, description="Resolved incidents shaped like this incident's leading suspect (vector index).")
def shape_matches(incident_id: str) -> str:
    return _call("shape_matches", incident_id=incident_id)


@server.tool(annotations=READ, description="Services ranked by PageRank over the call graph.")
def critical_services(limit: int = 10) -> str:
    return _call("critical_services", limit=limit)


@server.tool(annotations=READ, description="Read-only Cypher against the graph (200-row cap, 3 s timeout).")
def run_cypher(query: str) -> str:
    return _call("run_cypher", query=query)


def propose_action(incident_id: str, kind: str, target: str, summary: str, change_id: str | None = None,
                   reason: str = "", also_for: list[str] | None = None) -> str:
    return _call("propose_action", incident_id=incident_id, kind=kind, target=target, summary=summary,
                 change_id=change_id, reason=reason, also_for=also_for)


@server.tool(annotations=READ, description=(
    "Where a guarded rollout stands: its Flagsmith experiment, what a sample of users is served now, Flagsmith's "
    "latest verdict on the guardrail metric, and any alert the guardrail watchdog raised for it."))
def rollout_status(flag: str) -> str:
    from . import flagsmith
    return json.dumps(flagsmith.rollout_status(TENANT, flag), default=str)


@server.tool(annotations=READ, description=(
    "The flag drift audit: every flag in the linked Flagsmith environment whose configuration and what users actually "
    "get disagree (a flag that's off while an experiment still serves its variant, a completed experiment still "
    "serving, a split that doesn't match), with the cause and the exact fix. run=true audits now (100 sampled users); "
    "otherwise the latest audit the watchdog ran."))
def flag_drift(run: bool = False) -> str:
    from . import drift
    return json.dumps(drift.audit(TENANT) if run else (drift.latest(TENANT) or {"ran": False}), default=str)


def guarded_rollout(flag: str, percent: float, metric: str = "checkout_error", variant: str | None = None,
                    hypothesis: str | None = None, override_hold: bool = False) -> str:
    from . import flagsmith
    return json.dumps(flagsmith.guarded_rollout(TENANT, flag, percent, metric, variant, hypothesis, override_hold,
                                                "Claude Code, through Hypocenter's guarded_rollout"), default=str)


def ramp_rollout(flag: str, percent: float | None = None) -> str:
    from . import flagsmith
    return json.dumps(flagsmith.ramp_rollout(TENANT, flag, percent), default=str)


# On a public server (FAULTLINE_PUBLIC=1) the MCP endpoint is read-only: the tools that write aren't registered.
if os.environ.get("FAULTLINE_PUBLIC") != "1":
    server.tool(annotations=CHANGES, description=(
        "Roll out a Flagsmith flag's variant to a small share of users (at most 50%) as a guarded experiment: Hypocenter "
        "preflights the flag's service first (refusing on 'hold' unless override_hold), refuses if an experiment is "
        "already live on the flag, then starts a Flagsmith experiment with `metric` as a guardrail that must not "
        "increase. The guardrail watchdog watches it from then on and raises an alert if the variant is losing. "
        "This changes what users are served: confirm with the person first."))(guarded_rollout)
    server.tool(annotations=CHANGES, description=(
        "Take a guarded rollout one step up: 5% → 20% → 50%. Only when its experiment is running, Flagsmith's verdict on "
        "the guardrail (newer than the last step) says the variant's users don't fail more with at least 50 users per "
        "arm, and nothing live is failing on the service; otherwise it says why. rollout_status shows the next step. "
        "This changes what users are served: confirm with the person first."))(ramp_rollout)
    server.tool(annotations=PROPOSES, description=(
        "Propose a fix (rollback, revert_config, disable_flag, page_owner). A human approves it in the Hypocenter UI. "
        "also_for: other open incidents the same change explains, so one approval mitigates all of them."))(propose_action)


if __name__ == "__main__":
    if "--http" in sys.argv:
        server.run(transport="streamable-http", host="0.0.0.0", port=8091)
    else:
        server.run()

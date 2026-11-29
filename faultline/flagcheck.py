"""Before a pull request that touches a flag merges: what Hypocenter knows about each flag it touches.

    check(g, ["new_payment_flow"], summary="PR #42: switch payments to the v2 provider client")

A pull request that reads a flag in new code, or changes its default, is a rollout waiting to happen. For each flag:
the pre-deploy check of the service that reads it (preflight.preflight with kind 'flag': blast radius, chokepoints,
what is changing on it now, open incidents through it), plus what the flag itself has done:
  - incidents it caused before, from the graph and, when linked, from the flag's own `INC-...` tags in Flagsmith;
  - whether its running experiment says its users fail more right now;
  - whether an open incident's verdict points at it.
The answer is ship, review or hold per flag, the worst of them for the pull request, and the first step a guarded
rollout should take (5% for a flag with a past incident, as guarded_rollout enforces). Read-only: nothing is written.

From CI: scripts/flag_check.py finds the flags a diff touches and comments on the pull request
(.github/workflows/flag-check.yml).
"""
from __future__ import annotations

import time

from . import flagsmith, preflight, tools
from .db import Graph

ORDER = {"ship": 0, "review": 1, "hold": 2, "unknown": 1}


def known_flags(g: Graph) -> dict[str, str | None]:
    """Every flag this tenant knows, with the service that reads it: from changes it has seen, experiments, and the
    linked Flagsmith project's mapping."""
    out: dict[str, str | None] = {}
    for r in g.read("""MATCH (c:Change {kind: 'flag'})-[:CHANGED]->(s:Service) WHERE c.key IS NOT NULL
                       RETURN c.key AS key, s.name AS service ORDER BY c.at"""):
        out[r["key"]] = r["service"]
    for r in g.read("MATCH (e:Experiment) WHERE e.key IS NOT NULL RETURN DISTINCT e.key AS key, e.service AS service"):
        out.setdefault(r["key"], r["service"])
    if flagsmith.linked(g.tenant):
        out.update(flagsmith.cfg()["services"])
    return out


def _past(g: Graph, key: str) -> list[dict]:
    """Incidents this flag caused: a root cause, or a verified fix that turned it off."""
    rows = g.read("""
        MATCH (i:Incident)-[:ROOT_CAUSE]->(c:Change {kind: 'flag', key: $key})
        RETURN DISTINCT i.id AS incident, i.title AS title, i.started AS at
        UNION
        MATCH (a:Action {kind: 'disable_flag', status: 'executed'})-[:REVERTS]->(c:Change {key: $key}),
              (a)-[:FOR]->(i:Incident) WHERE coalesce(a.verified, false)
        RETURN DISTINCT i.id AS incident, i.title AS title, i.started AS at""", {"key": key})
    return sorted(rows, key=lambda r: r["at"] or 0)


def _same_incident(p: dict, tag: str) -> bool:
    """A Flagsmith tag (`INC-501 · 28 Nov`) for an incident still in the graph. Ids repeat across demo runs, so the
    tag's date has to match the day the incident started (or the next, if it was fixed after midnight)."""
    if not p.get("at"):
        return False
    return tag in {f"{p['incident']} · {time.strftime('%d %b', time.gmtime(p['at'] + d))}" for d in (0, 86400)}


def _open_leaders(g: Graph) -> dict[str, str]:
    """Each open incident's leading flag, as {incident: flag key}: one evidence gate per open incident."""
    out = {}
    for i in g.read("MATCH (i:Incident) WHERE i.status IN ['open', 'mitigated'] RETURN i.id AS id"):
        try:
            gate = tools.evidence_gate(g, i["id"])
        except (KeyError, ValueError):
            continue
        lead = next((s for s in gate.get("sweep") or [] if s["status"] == "leader"), None)
        if lead and lead.get("change"):
            row = g.read("MATCH (c:Change {id: $id}) WHERE c.key IS NOT NULL RETURN c.key AS key", {"id": lead["change"]})
            if row:
                out[i["id"]] = row[0]["key"]
    return out


def _open_on(g: Graph, key: str, leaders: dict[str, str] | None = None) -> list[str]:
    """Open incidents whose verdict leads with a change to this flag. Checking several flags, pass _open_leaders(g)
    once instead of running every gate again for each flag."""
    leaders = _open_leaders(g) if leaders is None else leaders
    return [i for i, k in leaders.items() if k == key]


def check_flag(g: Graph, key: str, summary: str = "", service: str | None = None,
               leaders: dict[str, str] | None = None) -> dict:
    svc = service or known_flags(g).get(key)
    if not svc:
        return {"flag": key, "service": None, "decision": "unknown",
                "headline": f"{key} isn't mapped to a service, so Hypocenter can't say what it would break. Map it "
                            f"(flags: in services.yml, or 'service: <name>' in its Flagsmith description)",
                "reasons": [], "past": [], "first_step": None}
    try:
        pre = preflight.preflight(g, svc, "flag", summary, live_only=True, flag=key)
    except KeyError as e:
        return {"flag": key, "service": svc, "decision": "unknown", "headline": str(e).strip("'"), "reasons": [],
                "past": [], "first_step": None}
    reasons = [{"level": r["level"], "text": r["text"]} for r in pre["reasons"]]
    decision = pre["decision"]

    def raise_to(level: str, text: str) -> None:
        nonlocal decision
        reasons.insert(0, {"level": level, "text": text})
        if ORDER[level if level in ORDER else "ship"] > ORDER[decision]:
            decision = level

    past = _past(g, key)
    tags = [t for t in (flagsmith.flag_history(key) if flagsmith.linked(g.tenant) else [])
            if not any(_same_incident(p, t["tag"]) for p in past)]
    if past or tags:
        names = [p["incident"] for p in past] + [t["tag"] for t in tags]
        raise_to("review", f"{key} has caused {len(names)} incident{'s' if len(names) != 1 else ''} before "
                           f"({', '.join(names[:4])}): roll it out guarded, from {flagsmith.HISTORY_MAX_PCT}%")
    worse = [v for v in flagsmith.experiment_verdicts(g, svc, key) if v["verdict"] == "worse"]
    if worse:
        v = worse[0]
        raise_to("hold", f"its experiment says {v['arm']} users fail more right now on {v['metric']}: "
                         f"{v['arm_rate']:.1%} vs {v['control_rate']:.1%} without it")
    live = _open_on(g, key, leaders)
    if live:
        raise_to("hold", f"{', '.join(live)} {'is' if len(live) == 1 else 'are'} open with {key} as the leading cause")
    first = flagsmith.HISTORY_MAX_PCT if (past or tags) else 20
    look = sum(r["level"] == "review" for r in reasons)
    held = [r["text"] for r in reasons if r["level"] == "hold"]
    if decision == "hold":
        headline = f"Hold: {held[0]}" if held else pre["headline"]
    elif decision == "review":
        headline = f"Ship with a reviewer: {look} thing{'s' if look != 1 else ''} to look at first."
    else:
        headline = pre["headline"]
    return {"flag": key, "service": svc, "decision": decision, "headline": headline, "reasons": reasons[:8],
            "past": past + [{"incident": t["tag"], "title": t["what"]} for t in tags], "first_step": first,
            "owner": pre.get("owner"), "blast": {"affected": pre["blast"]["affected"],
                                                 "internet_exposed": pre["blast"]["internet_exposed"]}}


def check(g: Graph, flags: list[str], summary: str = "", services: dict | None = None) -> dict:
    leaders = _open_leaders(g)          # every open incident's gate once, not once per flag
    checks = [check_flag(g, k, summary, (services or {}).get(k), leaders) for k in dict.fromkeys(flags)]
    worst = max((c["decision"] for c in checks), key=lambda d: ORDER[d], default="ship")
    return {"decision": worst, "checks": checks, "tenant": g.tenant}

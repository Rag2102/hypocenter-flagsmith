"""Graph tools the agent (Claude, the offline investigator, or an MCP client) calls.

Every tool takes a tenant Graph, returns plain JSON, and records the Cypher it ran in g.trace.
Reads go through GRAPH.RO_QUERY. The only writes are actions, investigations and resolutions,
and those are explicit tools a human gates in the UI.
"""
from __future__ import annotations

import json
import math
import re
import time
import uuid
from typing import Any

from .db import Graph, assert_read_only
from .seed import NOW

WINDOW_MIN = 120          # look for changes up to 2h before the incident started
AFTER_GRACE_MIN = 5       # and a few minutes after (clock skew, slow rollouts)
MAX_HOPS = 5
RECENCY_HALF_MIN = 45

WEIGHTS = {"recency": 0.20, "proximity": 0.05, "alert_chain": 0.30, "risk": 0.15, "precedent": 0.15, "footprint": 0.15}
SIGNAL_WEIGHTS = {"alert_chain": 0.25, "earliness": 0.15, "precedent": 0.15, "proximity": 0.05, "footprint": 0.20,
                  "unchanged": 0.20}
HOUR_S = 3600
SYMPTOM_CAN_BE_CAUSE = True
# Where alerts carry an anomaly strength (how many standard deviations their metrics moved: the RCAEval tenants),
# a silent-failure suspect's score blends in its strength relative to the strongest alert in the area. Kestrel's
# alerts carry none, so its scores are unchanged.
STRENGTH_W = 0.5
# Where spans are in the graph (Service.self_ratio, the growth of a service's own time against its callees'), a
# silent-failure suspect's score also blends in how much its own work slowed, relative to the other suspects.
OWN_W = 0.15
RISK = {"high": 1.0, "medium": 0.5, "low": 0.2}


def now() -> int:
    """Demo clock. The synthetic world is frozen at the seed's NOW so every run tells the same story."""
    return NOW


def clock(g: Graph, incident_ids: list[str]) -> int:
    """The time a decision on these incidents happens. The demo world is frozen at NOW, but incidents opened
    from live alerts can be later than that, so a decision is never stamped before the alerts it answers."""
    r = g.read("""
        MATCH (i:Incident)-[:SYMPTOM_ON]->(:Service) WHERE i.id IN $ids
        OPTIONAL MATCH (a:Alert) WHERE a.at >= i.started - 3600 AND a.at <= i.started + 7200
        RETURN max(i.started) AS started, max(a.at) AS last""", {"ids": incident_ids})
    latest = max([x for x in (r[0]["started"], r[0]["last"]) if x is not None], default=0) if r else 0
    # live: the decision happens now (real time), never before the alerts it answers
    return max(now(), max(latest + 1, int(time.time())) if latest > now() else 0)


# --- reading the graph -------------------------------------------------------------------------

def list_incidents(g: Graph, status: str | None = "open") -> list[dict]:
    rows = g.read("""
        MATCH (i:Incident)-[:SYMPTOM_ON]->(s:Service)
        WHERE $status IS NULL OR i.status = $status
        RETURN i.id AS id, i.title AS title, i.severity AS severity, i.status AS status,
               i.started AS started, s.name AS symptom, i.source AS source
        ORDER BY i.started DESC""", {"status": status})
    return rows


def get_incident(g: Graph, incident_id: str) -> dict:
    rows = g.read("""
        MATCH (i:Incident {id: $id})-[:SYMPTOM_ON]->(s:Service)-[:OWNED_BY]->(t:Team)
        OPTIONAL MATCH (a:Alert)-[:FIRED_ON]->(s) WHERE a.at >= i.started - 3600 AND a.at <= i.started + 3600
        RETURN i.id AS id, i.title AS title, i.severity AS severity, i.status AS status,
               i.started AS started, s.name AS symptom, t.name AS team,
               collect({id: a.id, at: a.at, signal: a.signal, severity: a.severity}) AS alerts""",
                  {"id": incident_id})
    if not rows:
        raise KeyError(f"no incident {incident_id}")
    inc = rows[0]
    inc["alerts"] = [a for a in inc["alerts"] if a.get("id")]
    return inc


def dependencies(g: Graph, service: str, max_hops: int = MAX_HOPS) -> list[dict]:
    """Everything `service` calls, directly or through other services, with the fewest hops to reach it.

    One `algo.BFS` over CALLS: the BFS tree's levels are the hop counts. A service on a call cycle (Train Ticket
    has them) also depends on itself, one hop past whichever service on the cycle calls it back."""
    max_hops = max(1, min(int(max_hops), MAX_HOPS))
    rows = g.read("""
        MATCH (s:Service {name: $svc})
        CALL algo.BFS(s, $hops, 'CALLS') YIELD nodes, edges
        OPTIONAL MATCH (back:Service)-[:CALLS]->(s)
        RETURN [n IN nodes | [n.name, n.kind]] AS reached, [e IN edges | [startNode(e).name, endNode(e).name]] AS tree,
               s.kind AS kind, collect(back.name) AS back""", {"svc": service, "hops": max_hops})
    if not rows:
        return []
    r = rows[0]
    parent = {b: a for a, b in r["tree"]}
    level = {service: 0}

    def depth(n: str) -> int:
        if n not in level:
            level[n] = depth(parent[n]) + 1
        return level[n]

    kinds = {n: k for n, k in r["reached"] if n != service}
    out = [{"service": n, "kind": k, "hops": depth(n)} for n, k in kinds.items()]
    loop = [depth(b) + 1 for b in r["back"] if b == service or b in kinds]
    if loop and min(loop) <= max_hops:
        out.append({"service": service, "kind": r["kind"], "hops": min(loop)})
    return sorted(out, key=lambda d: (d["hops"], d["service"]))


def callers(g: Graph, service: str) -> list[dict]:
    """Every service that calls `service`, directly or transitively, with the fewest hops: `algo.SSpaths` walking
    CALLS backwards from it. On a call cycle a service is also its own caller, as with dependencies()."""
    rows = g.read(f"""
        MATCH (s:Service {{name: $svc}})
        CALL algo.SSpaths({{sourceNode: s, relTypes: ['CALLS'], relDirection: 'incoming', maxLen: {MAX_HOPS},
                            pathCount: 1000000}}) YIELD path, pathWeight
        WITH last(nodes(path)) AS u, min(pathWeight) AS hops
        RETURN u.name AS service, toInteger(hops) AS hops, u.internet_exposed AS internet_exposed, u.tier AS tier""",
                  {"svc": service})
    out = {r["service"]: r for r in rows}
    fwd = g.read("""MATCH (s:Service {name: $svc})-[:CALLS]->(f:Service) RETURN f.name AS f, s.internet_exposed AS e,
                    s.tier AS tier""", {"svc": service})
    loop = [out[f["f"]]["hops"] + 1 for f in fwd if f["f"] in out] + [1 for f in fwd if f["f"] == service]
    if loop and min(loop) <= MAX_HOPS:
        out[service] = {"service": service, "hops": min(loop), "internet_exposed": fwd[0]["e"], "tier": fwd[0]["tier"]}
    return sorted(out.values(), key=lambda r: (r["hops"], r["service"]))


def own_changes(g: Graph) -> set[str]:
    """Flag changes Hypocenter made itself: its fix, its undo, its diagnostic split, coming back through Flagsmith's
    webhook as ordinary changes. They are what was done about an incident, never a suspect for it (and, on the same
    flag, they would inherit the culprit's experiment evidence and split the verdict with it)."""
    return {r["id"] for r in g.read("""
        MATCH (a:Action {status: 'executed'})-[:REVERTS]->(t:Change {kind: 'flag'})
        WHERE a.kind IN ['disable_flag', 'restore_flag', 'diagnostic_split'] AND a.decided_at IS NOT NULL
        MATCH (c:Change {kind: 'flag', key: t.key})
        WHERE c.id <> t.id AND c.at >= a.decided_at - 5 AND c.at <= a.decided_at + 120
        RETURN DISTINCT c.id AS id""")}


def changes_near(g: Graph, services: list[str], start: int, window_min: int = WINDOW_MIN) -> list[dict]:
    own = own_changes(g)
    return [c for c in _changes_near(g, services, start, window_min) if c["id"] not in own]


def _changes_near(g: Graph, services: list[str], start: int, window_min: int = WINDOW_MIN) -> list[dict]:
    return g.read("""
        MATCH (c:Change)-[:CHANGED]->(s:Service)
        WHERE s.name IN $svcs AND c.at >= $from AND c.at <= $to AND c.kind IN ['deploy', 'config', 'flag']
        OPTIONAL MATCH (p:Person)-[:MADE]->(c)
        RETURN c.id AS id, c.kind AS kind, c.at AS at, c.summary AS summary, c.risk AS risk,
               c.version AS version, c.key AS key, c.old AS old, c.new AS new,
               s.name AS service, coalesce(p.handle, c.author) AS author
        ORDER BY c.at DESC""",
                  {"svcs": services, "from": start - window_min * 60, "to": start + AFTER_GRACE_MIN * 60})


def alerts_near(g: Graph, services: list[str], start: int, window_min: int = WINDOW_MIN) -> list[dict]:
    return g.read("""
        MATCH (a:Alert)-[:FIRED_ON]->(s:Service)
        WHERE s.name IN $svcs AND a.at >= $from AND a.at <= $to
              AND (a.cleared_at IS NULL OR a.cleared_at >= $start)   // one that cleared before is an earlier episode
        RETURN a.id AS id, s.name AS service, a.at AS at, a.severity AS severity, a.signal AS signal,
               a.cleared_at AS cleared_at, a.strength AS strength
        ORDER BY a.at""", {"svcs": services, "from": start - window_min * 60, "to": start + 30 * 60, "start": start})


def all_changes_near(g: Graph, start: int, window_min: int = WINDOW_MIN) -> list[dict]:
    own = own_changes(g)
    return [c for c in g.read("""
        MATCH (c:Change)-[:CHANGED]->(s:Service)
        WHERE c.at >= $from AND c.at <= $to AND c.kind IN ['deploy', 'config', 'flag']
        RETURN c.id AS id, c.kind AS kind, c.at AS at, c.summary AS summary, s.name AS service
        ORDER BY c.at DESC""", {"from": start - window_min * 60, "to": start + AFTER_GRACE_MIN * 60}) if c["id"] not in own]


def paths_between(g: Graph, source: str, target: str) -> list[list[str]]:
    if source == target:
        return [[source]]
    rows = g.read(f"""
        MATCH p = (a:Service {{name: $a}})-[:CALLS*1..{MAX_HOPS}]->(b:Service {{name: $b}})
        RETURN [n IN nodes(p) | n.name] AS path, length(p) AS hops
        ORDER BY hops
        LIMIT 20""", {"a": source, "b": target})
    return [r["path"] for r in rows]


def similar_incidents(g: Graph, service: str, kind: str | None = None) -> list[dict]:
    """Resolved incidents whose root cause was on `service`: what broke, how it was fixed, what we learned."""
    return g.read("""
        MATCH (i:Incident {status: 'resolved'})-[:ROOT_CAUSE]->(c:Change)-[:CHANGED]->(s:Service {name: $svc})
        WHERE $kind IS NULL OR c.kind = $kind
        OPTIONAL MATCH (i)-[:RESOLVED_BY]->(a:Action)
        OPTIONAL MATCH (i)-[:TAUGHT]->(l:Lesson)
        OPTIONAL MATCH (i)-[:SYMPTOM_ON]->(sym:Service)
        RETURN i.id AS incident, i.title AS title, i.started AS started, sym.name AS symptom,
               c.kind AS cause_kind, c.summary AS cause, a.kind AS fix, a.summary AS fix_summary,
               l.text AS lesson
        ORDER BY i.started DESC""", {"svc": service, "kind": kind})


def who_owns(g: Graph, service: str) -> dict:
    rows = g.read("""
        MATCH (s)-[:OWNED_BY]->(t:Team) WHERE (s:Service OR s:Node) AND s.name = $svc
        OPTIONAL MATCH (p:Person)-[:MEMBER_OF]->(t)
        RETURN s.name AS service, t.name AS team,
               [x IN collect({handle: p.handle, name: p.name, on_call: p.on_call}) WHERE x.handle IS NOT NULL] AS people""",
                  {"svc": service})
    if not rows:
        raise KeyError(f"no service {service}")
    r = rows[0]
    r["on_call"] = next((p for p in r["people"] if p["on_call"]), None)
    return r


def blast_radius(g: Graph, service: str) -> dict:
    """Who is hurt if `service` fails: every service that calls it, directly or transitively."""
    up = callers(g, service)
    rank = critical_services(g, limit=100)
    pr = next((r for r in rank if r["service"] == service), None)
    return {
        "service": service,
        "callers": up,
        "exposed_entry_points": [c["service"] for c in up if c["internet_exposed"]],
        "pagerank": pr["score"] if pr else None,
        "criticality_rank": pr["rank"] if pr else None,
    }


def critical_services(g: Graph, limit: int = 10) -> list[dict]:
    """PageRank over CALLS: services many paths lead into are the ones an outage spreads from."""
    rows = g.read("""
        CALL algo.pageRank('Service', 'CALLS') YIELD node, score
        RETURN node.name AS service, node.kind AS kind, score
        ORDER BY score DESC""")
    for i, r in enumerate(rows, 1):
        r["rank"] = i
        r["score"] = round(r["score"], 4)
    return rows[:limit]


def find_named(g: Graph, name: str, limit: int = 5) -> dict:
    """Look a name up across the whole graph (any node whose name or id matches), plus near names.

    An empty result is an answer in itself: nothing in the graph is called that, which means it isn't modelled,
    not that it is safe."""
    exact = g.read("""
        MATCH (n) WHERE toLower(n.name) = toLower($x) OR toLower(n.id) = toLower($x)
        OPTIONAL MATCH (n)-[:CHANGED|FIRED_ON]->(s:Service)
        RETURN labels(n)[0] AS label, coalesce(n.name, n.id) AS name, s.name AS service LIMIT 5""", {"x": name})
    stem = re.split(r"[-_]", name.lower())[0]
    near = g.read("""
        MATCH (s:Service) WHERE toLower(s.name) CONTAINS $stem OR $stem CONTAINS toLower(s.name)
        RETURN s.name AS name ORDER BY name LIMIT $n""", {"stem": stem, "n": limit}) if len(stem) >= 3 else []
    return {"name": name, "found": exact, "near": [r["name"] for r in near]}


def run_cypher(g: Graph, query: str) -> list[dict]:
    """Read-only escape hatch for questions the fixed tools don't cover. Capped and time-limited."""
    assert_read_only(query)
    return g.read(query)


# --- the judge -----------------------------------------------------------------------------------

def _alerted(alerts: list[dict], service: str, after: int) -> dict | None:
    return next((a for a in alerts if a["service"] == service and a["at"] >= after), None)


def _alert_chain(path: list[str], alerts: list[dict], after: int) -> tuple[float, list[dict]]:
    """How well alerts trace a path from the suspect back up to the symptom.

    1.0: every service below the symptom on the path (the suspect included) alerted after the change, and
    in the order a failure spreading upwards would produce (deeper services first). Out-of-order alerts
    keep 70%. A suspect that never alerts itself (queues and databases often don't) still earns 0.6 when
    every service between it and the symptom alerted, as long as there is at least one. Otherwise a broken
    chain counts half of its unbroken run from the suspect upwards."""
    below = path[1:] if len(path) > 1 else path
    seen = [(svc, _alerted(alerts, svc, after)) for svc in below]
    if all(a for _, a in seen):
        return (1.0 if _in_order(path, alerts, after) else 0.7), [a for _, a in seen]
    middle = seen[:-1]
    if middle and all(a for _, a in middle) and not seen[-1][1]:
        return 0.6, [a for _, a in middle]
    run = 0
    for _, a in reversed(seen):
        if not a:
            break
        run += 1
    return 0.5 * run / len(seen), [a for _, a in seen if a]


def _in_order(path: list[str], alerts: list[dict], after: int) -> bool:
    """A failure spreads upwards: walking from the suspect to the symptom, first alerts should not go back in time."""
    times = [a["at"] for a in (_alerted(alerts, svc, after) for svc in reversed(path)) if a]
    return all(x <= y for x, y in zip(times, times[1:]))


def _callers(g: Graph, service: str, cache: dict) -> dict[str, int]:
    """Every service that calls `service`, directly or transitively, with its distance."""
    if service not in cache:
        cache[service] = {r["service"]: r["hops"] for r in callers(g, service)}
    return cache[service]


def _recency(lag_min: float) -> float:
    """Halves every 45 minutes before the incident; a change after it started gets a flat 0.3."""
    return math.exp(-max(lag_min, 0) / RECENCY_HALF_MIN * math.log(2)) if lag_min >= 0 else 0.3


def _from_below(g: Graph, service: str, cone: set[str], alerts: list[dict], at: int) -> bool:
    """True when a service below `service` in the symptom's alert cone was already alerting by the time of the
    change, or alerted before `service` itself did: the failure started deeper, not here."""
    below = {d["service"] for d in dependencies(g, service)} & cone
    if not below:
        return False
    own = min((a["at"] for a in alerts if a["service"] == service and a["at"] >= at), default=None)
    first_below = min((a["at"] for a in alerts if a["service"] in below), default=None)
    if first_below is None:
        return False
    return first_below <= at or (own is not None and first_below < own)


def _alert_cone(g: Graph, symptom: str, area: set[str], alerts: list[dict]) -> set[str]:
    """Alerting services joined to the symptom through other alerting services. Faults elsewhere below the
    symptom are real but separate; they shouldn't count against the cause of this one."""
    alerting = {a["service"] for a in alerts} | {symptom}
    edges = g.read("""
        MATCH (a:Service)-[:CALLS]->(b:Service) WHERE a.name IN $area AND b.name IN $area
        RETURN a.name AS a, b.name AS b""", {"area": sorted(area)})
    down: dict[str, list[str]] = {}
    for e in edges:
        down.setdefault(e["a"], []).append(e["b"])
    cone, todo = {symptom}, [symptom]
    while todo:
        for nxt in down.get(todo.pop(), []):
            if nxt in alerting and nxt not in cone:
                cone.add(nxt)
                todo.append(nxt)
    return cone


def _footprint(g: Graph, service: str, alerts: list[dict], after: int, area: set[str], cache: dict,
               cone: set[str] | None = None) -> dict:
    """The fault simulator: if `service` broke at `after`, which alerting services would that explain?

    A failure can only show up on the service itself and on what calls it. Of the services alerting in the
    incident's area, the ones in that predicted footprint are explained; the rest need another cause."""
    observed = {a["service"] for a in alerts if a["service"] in area}
    reach = {service: 0, **_callers(g, service, cache)}
    explained = sorted((svc for svc in observed if svc in reach and _alerted(alerts, svc, after)),
                       key=lambda svc: (reach[svc], svc))
    sequence = [{"service": svc, "distance": reach[svc], "at": _alerted(alerts, svc, after)["at"]} for svc in explained]
    in_cone = observed & (cone or observed)
    return {
        "explained": explained,
        "unexplained": sorted(observed - set(explained)),
        "observed": len(observed),
        "coverage": round(len(explained) / len(observed), 3) if observed else 0.0,
        "cone": sorted(in_cone),
        "cone_coverage": round(len(in_cone & set(explained)) / len(in_cone), 3) if in_cone else 0.0,
        "sequence": sequence,
        "in_order": all(a["at"] <= b["at"] for a, b in zip(sequence, sequence[1:]) if a["distance"] < b["distance"]),
    }


def simulate_failure(g: Graph, service: str) -> dict:
    """What-if before you ship: if `service` failed now, the order in which the alerts would arrive,
    the internet-facing entry points hit, and the teams that would be paged."""
    cache: dict = {}
    reach = _callers(g, service, cache)
    if not g.read("MATCH (s:Service {name: $svc}) RETURN s.name AS s", {"svc": service}):
        raise KeyError(f"no service {service}")
    teams = g.read("""
        MATCH (s:Service)-[:OWNED_BY]->(t:Team) WHERE s.name IN $svcs
        OPTIONAL MATCH (p:Person {on_call: true})-[:MEMBER_OF]->(t)
        RETURN t.name AS team, collect(DISTINCT s.name) AS services, collect(DISTINCT p.name) AS on_call""",
                   {"svcs": [service, *reach]})
    exposed = {r["service"] for r in g.read(
        "MATCH (s:Service) WHERE s.name IN $svcs AND s.internet_exposed RETURN s.name AS service",
        {"svcs": list(reach)})}
    waves: dict[int, list[str]] = {}
    for svc, d in sorted(reach.items(), key=lambda x: (x[1], x[0])):
        waves.setdefault(d, []).append(svc)
    return {"service": service, "waves": [{"distance": d, "services": v} for d, v in sorted(waves.items())],
            "affected": len(reach), "internet_exposed": sorted(exposed), "teams_paged": teams,
            "runbooks": runbooks(g, service)}


SHAPE_MIN = 0.9      # cosine similarity a past incident needs before its shape counts as precedent


def _shape_precedent(g: Graph, inc: dict, suspects: list[dict], incident_id: str) -> None:
    """Precedent by shape: resolved incidents on other services that told the same story (same kind of cause,
    same kind of thing broken, same depth below a similar symptom) are attached to each suspect as evidence.
    They do not change the score: in the planted-fault eval, crediting them helped look-alike decoys as much as
    real causes (learning round 98.2% -> 97.5% on seed 3), so only same-service precedent is scored."""
    for s in suspects:
        try:
            matches = similar_by_shape(g, suspect_signature(g, inc, s), k=3, exclude=incident_id)
        except Exception:      # graphs built before the vector index existed
            matches = []
        s["shape_matches"] = [m for m in matches if m["similarity"] >= SHAPE_MIN and m["cause_service"] != s["service"]]


def _precedent(g: Graph, service: str, kind: str | None) -> tuple[float, list[dict]]:
    same = similar_incidents(g, service)
    if not same:
        return 0.0, []
    if kind is None:
        hits = [s for s in same if s["cause_kind"] not in ("deploy", "config", "flag")]
    else:
        hits = [s for s in same if s["cause_kind"] == kind]
    return (1.0, hits) if hits else (0.5, same)


def fix_track_record(g: Graph, service: str | None = None, kind: str | None = None) -> list[dict]:
    """Procedural memory: how each kind of fix has done on each service. Counted at read time from executed
    actions and whether verify_fix saw the alerts clear (verified), never kept as counters that could drift."""
    rows = g.read("""
        MATCH (a:Action {status: 'executed'})-[:TARGETS]->(s)
        WHERE ($svc IS NULL OR s.name = $svc) AND ($kind IS NULL OR a.kind = $kind)
        OPTIONAL MATCH (a)-[:FOR]->(i:Incident)
        WITH a, s, collect(DISTINCT i.id) AS incs
        WITH a.kind AS kind, s.name AS service,
             sum(CASE WHEN a.verified = true THEN 1 ELSE 0 END) AS worked,
             sum(CASE WHEN a.verified = false THEN 1 ELSE 0 END) AS failed,
             sum(CASE WHEN a.verified IS NULL THEN 1 ELSE 0 END) AS unchecked,
             collect({action: a.id, incidents: incs, verified: a.verified, at: coalesce(a.decided_at, a.at),
                      summary: a.summary}) AS history
        RETURN kind, service, worked, failed, unchecked, history
        ORDER BY worked + failed DESC, failed DESC, service, kind""", {"svc": service, "kind": kind})
    for r in rows:
        for k in ("worked", "failed", "unchecked"):
            r[k] = int(r[k])
        r["history"] = sorted(r["history"], key=lambda h: -(h["at"] or 0))[:5]
    return rows


def _record_note(g: Graph, kind: str, target: str) -> dict | None:
    """What memory says about the fix the responder is about to propose."""
    rec = fix_track_record(g, target, kind)
    if not rec:
        return None
    r = rec[0]
    tried = r["worked"] + r["failed"]
    if not tried:
        return None
    incs = sorted({i for h in r["history"] for i in h["incidents"]})
    note = (f"{kind} on {target} worked {r['worked']} of {tried} time{'s' if tried > 1 else ''} before"
            f" ({', '.join(incs)})")
    if r["failed"]:
        note += ": it has not always cleared the alerts, so watch them after approving"
    return {"worked": r["worked"], "failed": r["failed"], "incidents": incs, "note": note}


def _recommend(g: Graph, cand: dict) -> dict:
    act = _recommend_kind(g, cand)
    rec = _record_note(g, act["kind"], act["target"])
    if rec:
        act["track_record"] = rec
    return act


def _recommend_kind(g: Graph, cand: dict) -> dict:
    if cand["type"] == "host":
        h = cand["host"]
        return {"kind": "page_owner", "target": h["node"],
                "summary": f"Cordon and drain {h['node']} ({h['zone']}) so {' and '.join(h['services'])} reschedule elsewhere; "
                           f"page the node's owner"}
    if cand["type"] == "signal":
        return {"kind": "page_owner", "target": cand["service"],
                "summary": f"No change explains this. Page the {cand['service']} owner to check the infrastructure."}
    kind = cand["change"]["kind"]
    svc = cand["service"]
    if kind == "deploy":
        prev = g.read("""
            MATCH (c:Change {kind: 'deploy'})-[:CHANGED]->(s:Service {name: $svc})
            WHERE c.at < $at AND c.version IS NOT NULL
            RETURN c.version AS version ORDER BY c.at DESC LIMIT 1""", {"svc": svc, "at": cand["change"]["at"]})
        to = prev[0]["version"] if prev else "previous release"
        return {"kind": "rollback", "target": svc, "change_id": cand["change"]["id"], "to_version": to,
                "summary": f"Roll back {svc} {cand['change'].get('version') or ''} to {to}".replace("  ", " ")}
    if kind == "config":
        c = cand["change"]
        return {"kind": "revert_config", "target": svc, "change_id": c["id"],
                "summary": f"Revert {c.get('key') or 'config'} on {svc} from {c.get('new')} back to {c.get('old')}"}
    return {"kind": "disable_flag", "target": svc, "change_id": cand["change"]["id"],
            "summary": f"Turn off {cand['change'].get('key') or 'the flag'} on {svc}"}


def also_explains(g: Graph, change: dict, exclude: str) -> list[dict]:
    """Other open incidents this change fully explains: it sits on their symptom's dependency path, landed
    inside their window, and alerts trace an unbroken path from it up to their symptom. One change behind
    several incidents means one fix for all of them."""
    out = []
    others = g.read("""
        MATCH (i:Incident {status: 'open'})-[:SYMPTOM_ON]->(s:Service)
        WHERE i.id <> $exclude AND i.started >= $at - $grace AND i.started <= $at + $window
        RETURN i.id AS id, i.title AS title, i.started AS started, s.name AS symptom""",
                    {"exclude": exclude, "at": change["at"], "grace": AFTER_GRACE_MIN * 60, "window": WINDOW_MIN * 60})
    for other in others:
        start = other["started"]
        sym = other["symptom"]
        if change["service"] != sym and change["service"] not in {d["service"] for d in dependencies(g, sym)}:
            continue
        paths = paths_between(g, sym, change["service"])
        alerts = alerts_near(g, sorted({svc for p in paths for svc in p}), start)
        full = next((p for p in paths if _alert_chain(p, alerts, change["at"])[0] >= 1.0), None)
        if full:
            out.append({"id": other["id"], "title": other["title"], "symptom": sym, "path": full})
    return out


def _other_faults(g: Graph, suspects: list[dict], incident_id: str) -> list[dict]:
    """Alerts the leading suspect can't explain point at independent faults. Greedily pick the suspects that
    explain most of what is left, and name the open incidents those faults already belong to."""
    if not suspects:
        return []
    left = set(suspects[0]["footprint"]["unexplained"])
    anchor = get_incident(g, incident_id)["started"]
    found = []
    # An independent fault need not reach this symptom; it must explain leftover alerts on its own, in order.
    pool = [s for s in suspects[1:] if len(s["footprint"]["explained"]) >= 2 and s["footprint"]["in_order"]]
    while left and pool:
        best = max(pool, key=lambda s: (len(left & set(s["footprint"]["explained"])), s["score"]))
        hit = left & set(best["footprint"]["explained"])
        if not hit:
            break
        linked = g.read("""
            MATCH (i:Incident {status: 'open'})-[:SYMPTOM_ON]->(s:Service)
            WHERE i.id <> $inc AND s.name IN $svcs AND abs(i.started - $at) <= $window
            RETURN i.id AS id, i.title AS title""",
                        {"inc": incident_id, "svcs": best["footprint"]["explained"], "at": anchor, "window": WINDOW_MIN * 60})
        found.append({"service": best["service"], "change": best["change"], "type": best["type"],
                      "explains": sorted(hit), "incidents": [{"id": i["id"], "title": i["title"]} for i in linked]})
        left -= hit
        pool.remove(best)
    return found


def unlinked_failures(g: Graph, inc: dict, on_path: set[str], until: int) -> list[dict]:
    """Services that started alerting before the symptom did (by `until`) with no CALLS link to it: not below it
    within MAX_HOPS, not one of its callers, and not under another open incident's symptom. The graph can't connect
    them to this incident, and that doesn't make them safe: each is a question about the topology, which the evidence
    gate raises instead of ruling the service out. The changes they carry come with them. Another open incident
    accounts for a service when it is that incident's symptom, below it or above it (a caller feeling its failure)."""
    sym, start = inc["symptom"], inc["started"]
    rows = g.read("""
        MATCH (a:Alert)-[:FIRED_ON]->(s:Service)
        WHERE a.at >= $from AND a.at <= $until AND NOT s.name IN $known
        WITH s, min(a.at) AS first
        OPTIONAL MATCH (c:Change)-[:CHANGED]->(s) WHERE c.at >= $from AND c.at <= first AND c.kind IN ['deploy', 'config', 'flag']
        RETURN s.name AS service, first, collect(c.id) AS changes
        ORDER BY first, service""", {"from": start - WINDOW_MIN * 60, "until": until, "known": sorted(on_path)})
    if not rows:
        return []
    known = set(on_path) | {c["service"] for c in callers(g, sym)}
    others = g.read("""
        MATCH (i:Incident)-[:SYMPTOM_ON]->(s:Service)
        WHERE i.id <> $inc AND i.status <> 'resolved' AND abs(i.started - $at) <= $window
        RETURN DISTINCT s.name AS symptom""", {"inc": inc["id"], "at": start, "window": WINDOW_MIN * 60})
    for o in others:          # what sits under another open incident's symptom, or above it, is that incident's
        known |= {o["symptom"]} | {d["service"] for d in dependencies(g, o["symptom"])} | {c["service"] for c in callers(g, o["symptom"])}
    out = []
    for r in rows:
        if r["service"] in known:
            continue
        lead = round((until - r["first"]) / 60, 1)
        out.append({"service": r["service"], "first_alert": r["first"], "minutes_before_symptom": lead,
                    "changes": sorted(x for x in r["changes"] if x),
                    "reason": f"{r['service']} started alerting {lead:g} min before {sym} did, and the graph has no CALLS "
                              f"path between them within {MAX_HOPS} hops: not ruled out, not proven. Check the topology."})
    return out


def runbooks(g: Graph, service: str) -> list[dict]:
    """Procedural memory: how the team fixes things on this service."""
    return g.read("""
        MATCH (r:Runbook)-[:FOR_SERVICE]->(:Service {name: $svc})
        RETURN r.id AS id, r.title AS title, r.when AS applies_to, r.steps AS steps""", {"svc": service})


CONF_SLOPE, CONF_MID = 12.0, 0.10
# A flag's own experiment is a randomised split, stronger evidence than timing and the call path. When it says the
# flag's users fail more, the flag's score moves most of the way to 1; when it shows no difference (or that they
# fail less), most of the way to 0. Young experiments (too few users) change nothing.
EXPERIMENT_W = 0.8


HOST_WEIGHTS = {"co_location": 0.25, "simultaneity": 0.15, "footprint": 0.25, "alert_chain": 0.15, "earliness": 0.10,
                "unchanged": 0.10}
HOST_SPREAD_MIN = 5          # services failing from one host do so within minutes of each other


def _host_suspects(g: Graph, signals: list[dict], alerts: list[dict], first_symptom_alert: int,
                   power: dict[str, float], top_power: float) -> list[dict]:
    """A machine as the cause. When two or more services each failed on their own (nothing below them was
    alerting first, nothing changed on them), and none of them calls another, a node they share is a better
    answer than either: one cause that explains both. Needs placement in the graph
    ((Service)-[:DEPLOYED_AS]->(:Deployment)-[:HAS_POD]->(:Pod)-[:ON_NODE]->(:Node)); without it, nothing."""
    if len(signals) < 2:
        return []
    by = {s["service"]: s for s in signals}
    rows = g.read("""
        MATCH (s:Service)-[:DEPLOYED_AS]->(:Deployment)-[:HAS_POD]->(:Pod)-[:ON_NODE]->(n:Node)
        WHERE s.name IN $svcs
        RETURN n.name AS node, n.zone AS zone, collect(DISTINCT s.name) AS services""", {"svcs": sorted(by)})
    out = []
    for r in rows:
        hosted = sorted(r["services"])
        if len(hosted) < 2:
            continue
        # one of them calling another is a chain, which the signal suspects already explain
        if any(h2 in {d["service"] for d in dependencies(g, h1)} for h1 in hosted for h2 in hosted if h1 != h2):
            continue
        sus = [by[h] for h in hosted]
        firsts = [x["first_alert"] for x in sus]
        spread_min = (max(firsts) - min(firsts)) / 60
        explained = sorted({e for x in sus for e in x["footprint"]["explained"]})
        fp0 = sus[0]["footprint"]
        cone = set(fp0["cone"])
        seq = sorted((q for x in sus for q in x["footprint"]["sequence"]), key=lambda q: (q["at"], q["service"]))
        seen, sequence = set(), []
        for q in seq:
            if q["service"] not in seen:
                seen.add(q["service"])
                sequence.append(q)
        fp = {"explained": explained, "unexplained": sorted((set(fp0["explained"]) | set(fp0["unexplained"])) - set(explained)),
              "observed": fp0["observed"], "coverage": round(len(explained) / fp0["observed"], 3) if fp0["observed"] else 0.0,
              "cone": fp0["cone"], "cone_coverage": round(len(cone & set(explained)) / len(cone), 3) if cone else 0.0,
              "sequence": sequence, "in_order": all(x["footprint"]["in_order"] for x in sus)}
        factors = {
            "co_location": round(len(hosted) / len(signals), 3),
            "simultaneity": round(math.exp(-spread_min / HOST_SPREAD_MIN), 3),
            "footprint": fp["cone_coverage"],
            "alert_chain": max(x["factors"]["alert_chain"] for x in sus),
            "earliness": 1.0 if min(firsts) <= first_symptom_alert else 0.3,
            "unchanged": min(x["factors"]["unchanged"] for x in sus),
        }
        score = sum(HOST_WEIGHTS[k] * v for k, v in factors.items())
        if top_power > 0:
            factors["strength"] = round(max(math.log1p(power.get(h, 0.0)) for h in hosted) / math.log1p(top_power), 3)
            score = (1 - STRENGTH_W) * score + STRENGTH_W * factors["strength"]
        lead = min(sus, key=lambda x: (x["first_alert"], x["service"]))
        out.append({
            "type": "host", "service": r["node"], "change": None, "hops": min(x["hops"] for x in sus),
            "path": lead["path"], "minutes_before": max(x["minutes_before"] for x in sus), "factors": factors,
            "score": round(score, 3), "evidence_alerts": [a for x in sus for a in x["evidence_alerts"]],
            "precedents": [], "footprint": fp, "first_alert": min(firsts),
            "host": {"node": r["node"], "zone": r["zone"], "services": hosted, "spread_min": round(spread_min, 1)},
        })
    return out


# --- learning from outcomes ----------------------------------------------------------------------------

LEARNED_FEATURES = ["alert_chain", "earliness", "proximity", "footprint", "unchanged", "strength", "track"]


def outcome_history(g: Graph) -> list[dict]:
    """Every solved incident with its root-cause service and the services that alerted in its window: the
    outcomes the learned model and the track record are counted from."""
    return g.read("""
        MATCH (i:Incident {status: 'resolved'})-[:ROOT_CAUSE]->(:Change)-[:CHANGED]->(c:Service)
        OPTIONAL MATCH (a:Alert)-[:FIRED_ON]->(s:Service) WHERE a.at >= i.started - 7200 AND a.at <= i.started + 1800
        RETURN i.id AS id, c.name AS cause, collect(DISTINCT s.name) AS alerting""")


def track_record(history: list[dict], service: str, exclude: str | None = None) -> float:
    """Of the solved incidents where `service` alerted, the share it caused (smoothed: 1 of 2 with no history).
    A service that alerts in every incident and is rarely the cause scores low."""
    seen = [h for h in history if h["id"] != exclude and service in h["alerting"]]
    caused = sum(h["cause"] == service for h in seen)
    return round((caused + 1) / (len(seen) + 2), 3)


def learned_model(g: Graph) -> dict | None:
    rows = g.read("MATCH (m:Model {kind: 'signal'}) RETURN m.weights AS w, m.bias AS b, m.n AS n, m.enabled AS on")
    if not rows or not rows[0]["on"]:
        return None
    return {"w": json.loads(rows[0]["w"]), "b": rows[0]["b"], "n": rows[0]["n"]}


def learned_score(model: dict, factors: dict) -> float:
    z = model["b"] + sum(model["w"][k] * factors.get(k, 0.0) for k in LEARNED_FEATURES)
    return 1 / (1 + math.exp(-z))


def feedback_on(g: Graph, incident_id: str) -> dict[str, dict]:
    """What people said about this incident's suspects, keyed by the suspect's label."""
    rows = g.read("""
        MATCH (f:Feedback)-[:ABOUT]->(:Incident {id: $inc})
        RETURN f.target AS target, f.verdict AS verdict, f.by AS by, f.note AS note, f.at AS at ORDER BY f.at""",
                  {"inc": incident_id})
    return {r["target"]: r for r in rows}


def give_feedback(g: Graph, incident_id: str, target: str, verdict: str, by: str, note: str = "") -> dict:
    """A person's verdict on one suspect: 'not_cause' rules it out for this incident at once; 'confirmed' backs
    it. Either way it is kept as a labelled outcome the model learns from. `target` is a suspect's label as the
    judge prints it (a change id, 'svc (no change)', 'node (shared host)')."""
    if verdict not in ("not_cause", "confirmed"):
        raise ValueError("verdict is not_cause or confirmed")
    get_incident(g, incident_id)
    g.write("""
        MATCH (i:Incident {id: $inc})
        OPTIONAL MATCH (old:Feedback {target: $t})-[:ABOUT]->(i)
        DETACH DELETE old""", {"inc": incident_id, "t": target})
    g.write("""
        MATCH (i:Incident {id: $inc})
        CREATE (:Feedback {target: $t, verdict: $v, by: $by, note: $note, at: $at})-[:ABOUT]->(i)""",
            {"inc": incident_id, "t": target, "v": verdict, "by": by[:60], "note": note[:300], "at": clock(g, [incident_id])})
    return {"incident": incident_id, "target": target, "verdict": verdict, "by": by}


def service_order(suspects: list[dict], alerts: list[dict], quiet: dict[str, float] | None = None) -> list[str]:
    """The whole ranking as services: the judge's suspects first (a shared host stands for the services it runs),
    then every other service that alerted on the symptom's dependency path, the ones whose metrics moved most
    first, then the earliest. The judge's rules can set a service aside (something below it alerted first, a
    recent change explains it better); it still belongs lower in the list rather than nowhere."""
    order: list[str] = []
    for s in suspects:
        for svc in (s["host"]["services"] if s["type"] == "host" else [s["service"]]):
            if svc not in order:
                order.append(svc)
    first: dict[str, int] = {}
    power: dict[str, float] = {}
    for a in alerts:
        first[a["service"]] = min(first.get(a["service"], a["at"]), a["at"])
        power[a["service"]] = max(power.get(a["service"], 0.0), a.get("strength") or 0.0)
    rest = sorted((svc for svc in first if svc not in order), key=lambda svc: (-power[svc], first[svc], svc))
    # then services on the path that never alerted, by how far their metrics moved anyway (the detector can miss)
    tail = sorted((svc for svc in (quiet or {}) if svc not in order and svc not in first),
                  key=lambda svc: (-(quiet[svc] or 0.0), svc))
    return order + rest + tail


def confidence_from(top: float, gap: float) -> tuple[float, str]:
    """Confidence comes from how far the leader is ahead, not from its raw score: a 0.9 with a 0.88 runner-up
    is a coin toss. A logistic on the gap to the runner-up (0.5 at a 0.10 gap), damped when the leader itself
    scores low."""
    p = 1 / (1 + math.exp(-CONF_SLOPE * (gap - CONF_MID))) * min(1.0, top / 0.6)
    p = round(p, 3)
    return p, "high" if p >= 0.85 else "medium" if p >= 0.6 else "low"


def rank_suspects(g: Graph, incident_id: str, limit: int = 6, depth: int = MAX_HOPS) -> dict:
    """Score every change on the symptom's dependency path, plus alerting dependencies with no change.

    Returns the ranked suspects with a per-factor breakdown, the path each one travels to the symptom,
    and the changes ruled out because nothing connects them to the symptom. `depth` caps how many CALLS hops
    below the symptom the search may go (see depth_sweep)."""
    inc = get_incident(g, incident_id)
    sym, start = inc["symptom"], inc["started"]
    depth = max(1, min(int(depth), MAX_HOPS))
    deps = dependencies(g, sym, depth)
    hops = {sym: 0, **{d["service"]: d["hops"] for d in deps}}
    on_path = list(hops)
    changes = changes_near(g, on_path, start)
    # A flag or config that was changed again before the incident started: what users got then is the later change,
    # so the earlier one is superseded (a flag turned on, off, and on again is judged by its last change).
    latest: dict = {}
    for c in changes:                                   # newest first
        if c["kind"] in ("flag", "config") and c["key"] and c["at"] <= start:
            latest.setdefault((c["service"], c["key"]), c)
    superseded = [{**c, "reason": f"superseded: {c['key']} was changed again by {latest[(c['service'], c['key'])]['id']} "
                                  f"at {_hm(latest[(c['service'], c['key'])]['at'])}, before the incident started"}
                  for c in changes if c["kind"] in ("flag", "config") and c["key"] and c["at"] <= start
                  and latest[(c["service"], c["key"])]["id"] != c["id"]]
    changes = [c for c in changes if c["id"] not in {x["id"] for x in superseded}]
    alerts = alerts_near(g, on_path, start)
    first_symptom_alert = min((a["at"] for a in alerts if a["service"] == sym), default=start)
    area, cache = set(on_path), {}
    cone = _alert_cone(g, sym, area, alerts)

    suspects: list[dict] = []
    for c in changes:
        svc = c["service"]
        paths = [p for p in paths_between(g, sym, svc) if len(p) - 1 <= depth]
        best = max(((_alert_chain(p, alerts, c["at"]), p) for p in paths), key=lambda x: (x[0][0], -len(x[1])))
        (chain, chain_alerts), path = best
        below_first = _from_below(g, svc, cone, alerts, c["at"])
        if below_first:
            chain *= 0.5  # the failure was already climbing from deeper down: this change is not where it started
        lag_min = (start - c["at"]) / 60
        recency = _recency(lag_min)
        prec, prec_rows = _precedent(g, svc, c["kind"])
        fp = _footprint(g, svc, alerts, c["at"], area, cache, cone)
        factors = {
            "recency": round(recency, 3),
            "proximity": round(1 / (1 + hops[svc]), 3),
            "alert_chain": round(chain, 3),
            "risk": RISK.get(c["risk"] or "low", 0.2),
            "precedent": prec,
            "footprint": fp["cone_coverage"],
        }
        suspects.append({
            "type": "change", "service": svc, "change": c, "hops": hops[svc], "path": path,
            "minutes_before": round(lag_min, 1), "factors": factors,
            "score": round(sum(WEIGHTS[k] * v for k, v in factors.items()), 3),
            "evidence_alerts": chain_alerts, "precedents": prec_rows, "footprint": fp, "from_below": below_first,
        })

    alerting = {a["service"] for a in alerts}
    model = learned_model(g)
    history = outcome_history(g) if model else []
    power = {a["service"]: max(a.get("strength") or 0.0, 0.0) for a in alerts if a.get("strength") is not None}
    top_power = max(power.values(), default=0.0)
    own = {r["s"]: r["v"] for r in g.read("""MATCH (s:Service) WHERE s.name IN $svcs AND s.self_ratio IS NOT NULL
                                             RETURN s.name AS s, s.self_ratio AS v""", {"svcs": sorted(alerting)})} if OWN_W else {}
    top_own = max((math.log(max(v, 1.0)) for v in own.values()), default=0.0)
    # The symptom service itself competes too: it can be where the failure started, when nothing it depends on
    # was alerting by the time it did (a fault in the entry point's own code, say).
    for svc in alerting if SYMPTOM_CAN_BE_CAUSE else alerting - {sym}:
        first = min(a["at"] for a in alerts if a["service"] == svc)
        # Only where the failure started: if something below this service was already alerting by the time it
        # alerted, that one is the lead. Things below that alert *later* are knock-on effects, not the origin.
        below = {d["service"] for d in dependencies(g, svc)} if svc in hops else set()
        if any(a["at"] <= first for a in alerts if a["service"] in below):
            continue
        # A recent change on this service or beneath it explains the alert better than "it just broke":
        # then this is a symptom (possibly of a silent cause below), not an independent failure.
        before = [c for c in changes if c["service"] in below | {svc} and c["at"] <= first]
        last = max((c["at"] for c in before), default=None)
        recent = _recency((start - last) / 60) if last is not None else 0.0
        if recent >= 0.5:
            continue
        paths = [p for p in paths_between(g, sym, svc) if len(p) - 1 <= depth] if svc != sym else [[sym]]
        if not paths:
            continue
        best = max(((_alert_chain(p, alerts, first - 1), p) for p in paths), key=lambda x: (x[0][0], -len(x[1])))
        (chain, chain_alerts), path = best
        prec, prec_rows = _precedent(g, svc, None)
        fp = _footprint(g, svc, alerts, first - 1, area, cache, cone)
        factors = {
            "alert_chain": round(chain, 3),
            "earliness": 1.0 if first <= first_symptom_alert else 0.3,
            "precedent": prec,
            "proximity": round(1 / (1 + hops[svc]), 3),
            "footprint": fp["cone_coverage"],
            "unchanged": round(1 - recent, 3),
        }
        score = sum(SIGNAL_WEIGHTS[k] * v for k, v in factors.items())
        if top_power > 0:
            factors["strength"] = round(math.log1p(power.get(svc, 0.0)) / math.log1p(top_power), 3)
            score = (1 - STRENGTH_W) * score + STRENGTH_W * factors["strength"]
        if top_own > math.log(1.05) and svc in own:
            factors["own"] = round(math.log(max(own[svc], 1.0)) / top_own, 3)
            score = (1 - OWN_W) * score + OWN_W * factors["own"]
        if model:
            # weights learned from this company's own solved incidents, plus how often this service turned out
            # to be the cause when it alerted before
            factors["track"] = track_record(history, svc, exclude=incident_id)
            score = (1 - SIGNAL_WEIGHTS["precedent"]) * learned_score(model, factors) + SIGNAL_WEIGHTS["precedent"] * prec
        suspects.append({
            "type": "signal", "service": svc, "change": None, "hops": hops[svc], "path": path,
            "minutes_before": round((start - first) / 60, 1), "factors": factors,
            "score": round(score, 3),
            "evidence_alerts": chain_alerts, "precedents": prec_rows, "footprint": fp, "first_alert": first,
        })

    suspects += _host_suspects(g, [s for s in suspects if s["type"] == "signal"], alerts, first_symptom_alert, power, top_power)
    said = feedback_on(g, incident_id)
    for s in suspects:
        f = said.get(_label(s))
        if f:
            s["feedback"] = f
            if f["verdict"] == "not_cause":
                s["score"] = 0.0          # a person who looked ruled it out: it goes to the bottom, with the reason
    _shape_precedent(g, inc, suspects, incident_id)
    before = _experiment_evidence(g, suspects)
    # Ties go to whichever started first (a change's time, a silent failure's first alert), then by name, so
    # the same graph always gives the same answer whatever order the database returned rows in.
    suspects.sort(key=lambda s: (s["change"]["id"] if s["change"] else s["service"]))
    suspects.sort(key=lambda s: (s["score"], s["footprint"]["coverage"],
                                 -(s["change"]["at"] if s["change"] else s["first_alert"])), reverse=True)
    suspects = suspects[:limit] + [s for s in suspects[limit:] if s.get("feedback")]
    for i, s in enumerate(suspects):
        s["recommended_action"] = _recommend(g, s)
        s["owner"] = who_owns(g, s["service"])
        s["also_explains"] = also_explains(g, s["change"], incident_id) if s["change"] and i < 3 else []
        if s["also_explains"]:
            s["recommended_action"]["also_for"] = [o["id"] for o in s["also_explains"]]

    other_faults = _other_faults(g, suspects, incident_id)

    path_set = set(on_path)
    # No path is not proof of safety: a change on a service that was already failing before the symptom, with no
    # CALLS link the judge could follow, is a question about the topology, not a change ruled out.
    unlinked = unlinked_failures(g, inc, path_set, first_symptom_alert) if depth == MAX_HOPS else []
    gap = {cid for u in unlinked for cid in u["changes"]}
    ruled_out = [
        {**c, "reason": f"{c['service']} is not on {sym}'s dependency path"
                        + (f" within {depth} hop{'s' if depth > 1 else ''}" if depth < MAX_HOPS else "")}
        for c in all_changes_near(g, start) if c["service"] not in path_set and c["id"] not in gap
    ] + superseded
    top = suspects[0] if suspects else None
    margin = round(top["score"] - suspects[1]["score"], 3) if len(suspects) > 1 else (top["score"] if top else 0)
    p_conf, confidence = confidence_from(top["score"] if top else 0.0, margin) if top else (0.0, "none")
    # what the judge would say on timing and the call path alone, when an experiment moved a score
    timing = None
    if before and top:
        ranked = sorted(before.values(), reverse=True)
        tp, tl = confidence_from(ranked[0], ranked[0] - (ranked[1] if len(ranked) > 1 else 0.0))
        timing = {"confidence": tl, "confidence_p": tp}
    return {
        "incident": inc, "dependency_count": len(deps), "suspects": suspects, "alert_cone": sorted(cone),
        "ruled_out": ruled_out, "unlinked": unlinked, "confidence": confidence, "confidence_p": p_conf, "margin": margin,
        "timing_only": timing,
        "other_faults": other_faults, "alerts": alerts,
        "weights": {"change": WEIGHTS, "signal": SIGNAL_WEIGHTS, "host": HOST_WEIGHTS}, "depth": depth,
    }



def _experiment_evidence(g: Graph, suspects: list[dict]) -> dict[str, float]:
    """Fold each flag's own experiment into its score (EXPERIMENT_W). Returns every suspect's score as it was on
    timing and the call path alone, by label, when an experiment changed anything (else empty)."""
    from . import flagsmith
    before = {_label(s): s["score"] for s in suspects}
    moved = False
    for s in suspects:
        c = s.get("change") or {}
        if c.get("kind") != "flag" or not c.get("key") or (s.get("feedback") or {}).get("verdict") == "not_cause":
            continue
        vs = [v for v in flagsmith.experiment_verdicts(g, s["service"], c["key"])
              if v["verdict"] not in ("not_enough_data", "broken_split", "leaning_worse")]
        if not vs:
            continue
        worse = [v for v in vs if v["verdict"] == "worse"]
        pick = (worse or vs)[0]
        s["factors"]["experiment"] = 1.0 if worse else 0.0
        s["experiment"] = {"verdict": pick["verdict"], "source": pick.get("source"), "arm": pick["arm"],
                           "chance_to_win": pick.get("chance_to_win"), "score_before": s["score"]}
        s["score"] = round(s["score"] + (1 - s["score"]) * EXPERIMENT_W if worse else s["score"] * (1 - EXPERIMENT_W), 3)
        moved = True
    return before if moved else {}


def depth_sweep(g: Graph, incident_id: str, depths: tuple[int, ...] = tuple(range(1, MAX_HOPS + 1))) -> dict:
    """The same incident judged with the search capped at 1, 2, ... CALLS hops below the symptom.

    At depth 1 the judge only sees the symptom's direct dependencies, which is what a join could do; a cause
    deeper down is invisible there, and the judge blames whatever is nearest. `settles_at` is the first depth
    from which the verdict no longer changes; the leader's path shows why the deeper answer is there."""
    rows = []
    for d in depths:
        r = rank_suspects(g, incident_id, limit=3, depth=d)
        top = r["suspects"][0] if r["suspects"] else None
        rows.append({"depth": d, "leader": _label(top), "service": top["service"] if top else None,
                     "hops": top["hops"] if top else None, "path": top["path"] if top else [],
                     "confidence": r["confidence"], "services_searched": r["dependency_count"] + 1,
                     "changes_ruled_out": len(r["ruled_out"])})
    settles = rows[-1]["depth"]
    for row in reversed(rows):
        if row["leader"] != rows[-1]["leader"]:
            break
        settles = row["depth"]
    return {"incident": incident_id, "depths": rows, "settles_at": settles, "final": rows[-1]["leader"]}


# --- writes (human-gated) ------------------------------------------------------------------------

def propose_action(g: Graph, incident_id: str, kind: str, target: str, summary: str,
                   change_id: str | None = None, reason: str = "", also_for: list[str] | None = None) -> dict:
    """Propose a fix. also_for links the same fix to other open incidents the change explains, so one
    approval mitigates all of them."""
    if kind not in ("rollback", "revert_config", "disable_flag", "page_owner", "restore_flag", "diagnostic_split",
                    "interaction_split"):
        raise ValueError(f"unknown action kind {kind}")
    get_incident(g, incident_id)
    if not g.read("MATCH (s) WHERE (s:Service OR s:Node) AND s.name = $t RETURN s.name AS n", {"t": target}):
        raise KeyError(f"no service or node {target}")
    same = g.read("""
        MATCH (a:Action {status: 'proposed', kind: $kind})-[:FOR]->(:Incident {id: $inc}),
              (a)-[:TARGETS]->({name: $target})
        RETURN a.id AS id, a.summary AS summary""", {"inc": incident_id, "kind": kind, "target": target})
    done = g.read("""
        MATCH (a:Action {status: 'executed', kind: $kind})-[:FOR]->(:Incident {id: $inc}), (a)-[:TARGETS]->({name: $target})
        WHERE $change IS NULL OR (a)-[:REVERTS]->(:Change {id: $change})
        RETURN a.id AS id, a.summary AS summary LIMIT 1""",
                  {"inc": incident_id, "kind": kind, "target": target, "change": change_id}) if kind not in ("diagnostic_split", "interaction_split") else []
    if done:  # the fix already ran: judging the case again after recovery must not ask for it a second time
        return {"id": done[0]["id"], "kind": kind, "target": target, "summary": done[0]["summary"],
                "status": "executed", "already_executed": True}
    if same:  # re-running an investigation must not stack duplicate proposals
        # ...but the incident may have grown since (a climb, more alerts): prove the fix again on what's there now,
        # or verification would compare recovery with a prediction that never saw the later alerts
        from . import proof
        preview = proof.attach(g, same[0]["id"])
        return {"id": same[0]["id"], "kind": kind, "target": target, "summary": same[0]["summary"],
                "status": "proposed", "already_proposed": True, "preview": preview}
    aid = "ACT-" + uuid.uuid4().hex[:8].upper()
    g.write("""
        MATCH (i:Incident {id: $inc}), (s) WHERE (s:Service OR s:Node) AND s.name = $target
        CREATE (a:Action {id: $id, kind: $kind, summary: $summary, reason: $reason, status: 'proposed',
                          at: $at, change_id: $change})
        CREATE (a)-[:FOR]->(i), (a)-[:TARGETS]->(s)
        WITH a
        OPTIONAL MATCH (c:Change {id: $change})
        FOREACH (_ IN CASE WHEN c IS NULL THEN [] ELSE [1] END | CREATE (a)-[:REVERTS]->(c))""",
            {"inc": incident_id, "target": target, "id": aid, "kind": kind, "summary": summary,
             "reason": reason, "at": clock(g, [incident_id]), "change": change_id})
    linked = [i for i in (also_for or []) if i != incident_id]
    if linked:
        g.write("""
            MATCH (a:Action {id: $id}), (i:Incident) WHERE i.id IN $ids AND i.status = 'open'
            CREATE (a)-[:FOR]->(i)""", {"id": aid, "ids": linked})
    scope = None
    if kind == "disable_flag":
        # a flag in Flagsmith whose failure is confined to one segment: the fix is for that segment only
        try:
            from . import flagsmith
            scope = flagsmith.scope_action(g, aid)
        except Exception:       # noqa: BLE001 - narrowing a fix is a refinement: never lose the proposal over it
            scope = None
        if scope:
            summary = g.read("MATCH (a:Action {id: $id}) RETURN a.summary AS s", {"id": aid})[0]["s"]
        try:
            flagsmith.prepare_fix(g, aid)          # the exact change, the exact undo, and the state they're for
        except Exception:       # noqa: BLE001 - the plan is shown to the person; never lose the proposal over it
            pass
    if kind in ("diagnostic_split", "interaction_split"):   # a test, not a fix: it clears nothing on a copy, it measures
        return {"id": aid, "kind": kind, "target": target, "summary": summary, "status": "proposed", "covers": [incident_id]}
    from . import proof          # proof uses the judge, which lives here: imported when first needed
    preview = proof.attach(g, aid)
    return {"id": aid, "kind": kind, "target": target, "summary": summary, "status": "proposed",
            "covers": [incident_id] + linked, "preview": preview, **({"segment": scope} if scope else {})}


def list_actions(g: Graph, incident_id: str) -> list[dict]:
    rows = g.read("""
        MATCH (a:Action)-[:FOR]->(:Incident {id: $inc})
        OPTIONAL MATCH (a)-[:TARGETS]->(s)
        OPTIONAL MATCH (a)-[:FOR]->(all:Incident)
        OPTIONAL MATCH (cr:ChangeRequest)-[:FOR]->(a)
        OPTIONAL MATCH (a)-[:APPROVED_UNDER]->(sa:StandingApproval)
        WITH a, s, cr, sa, collect(DISTINCT all.id) AS covers
        RETURN a.id AS id, a.kind AS kind, a.summary AS summary, a.reason AS reason, a.status AS status,
               a.at AS at, a.decided_by AS decided_by, s.name AS target, a.change_id AS change_id, covers,
               a.verified AS verified, a.verification AS verification, a.preview AS preview,
               a.applied AS applied, a.applied_detail AS applied_detail, sa.id AS standing, a.segment AS segment,
               a.widened AS widened, a.plan AS plan, a.restores AS restores, a.undone_by AS undone_by,
               a.before IS NOT NULL AS undoable, a.diag AS diag,
               CASE WHEN cr IS NULL THEN null ELSE {id: cr.id, branch: cr.branch, path: cr.path, title: cr.title,
                    diff: cr.diff, body: cr.body, status: cr.status} END AS change_request
        ORDER BY a.at""", {"inc": incident_id})
    for r in rows:
        r["preview"] = json.loads(r["preview"]) if r["preview"] else None
        r["segment"] = json.loads(r["segment"]) if r["segment"] else None
        r["plan"] = json.loads(r["plan"]) if r["plan"] else None
        r["diag"] = json.loads(r["diag"]) if r["diag"] else None
        r["covers"] = sorted(r["covers"])
    return rows


def decide_action(g: Graph, action_id: str, approve: bool, who: str) -> dict:
    """A human approves or rejects. Approval 'executes' the action in the simulated world: it writes the
    compensating change to the graph and marks the incident mitigated. Nothing outside the graph is touched."""
    rows = g.read("""
        MATCH (a:Action {id: $id})-[:FOR]->(i:Incident), (a)-[:TARGETS]->(s)
        OPTIONAL MATCH (a)-[:REVERTS]->(c:Change)
        RETURN a.status AS status, a.kind AS kind, a.summary AS summary, i.id AS incident, s.name AS target,
               c.id AS change_id, c.version AS version, c.old AS old, c.key AS key""", {"id": action_id})
    if not rows:
        raise KeyError(f"no action {action_id}")
    a = rows[0]
    if a["status"] != "proposed":
        raise ValueError(f"{action_id} is already {a['status']}")
    if approve and a["kind"] == "disable_flag":
        from . import flagsmith
        moved = flagsmith.drift(g, action_id)
        if moved:       # the person approved a change to a state that isn't there any more: they see the new one first
            raise ValueError(f"not approved: {moved}. The plan now shows what approving would do on what is there; "
                             f"approve again if it still holds")
    covered = [r["id"] for r in g.read(
        "MATCH (:Action {id: $id})-[:FOR]->(i:Incident) RETURN i.id AS id", {"id": action_id})]
    at = clock(g, covered)
    # The decision is one conditional write: FalkorDB runs a graph's writes one at a time, so of any number of
    # people (or retries) deciding at once, exactly one finds the action still proposed. The rest are refused.
    won = g.write("""
        MATCH (a:Action {id: $id}) WHERE a.status = 'proposed'
        SET a.status = $status, a.decided_by = $who, a.decided_at = $at
        RETURN a.id AS id""", {"id": action_id, "status": "executed" if approve else "rejected", "who": who, "at": at})
    if not won:
        now_ = g.read("MATCH (a:Action {id: $id}) RETURN a.status AS s", {"id": action_id})[0]["s"]
        raise ValueError(f"{action_id} is already {now_}")
    if not approve:
        return {"id": action_id, "status": "rejected"}
    g.write("""
        MATCH (a:Action {id: $id})
        OPTIONAL MATCH (p:Person {handle: $who})
        FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | MERGE (p)-[:APPROVED]->(a))""",
            {"id": action_id, "who": who})
    if a["kind"] in ("diagnostic_split", "interaction_split"):   # a test starts: the incident isn't fixed yet
        return {"id": action_id, "status": "executed", "incident": a["incident"], "incidents": covered}
    if a["kind"] == "restore_flag":     # an undo: the fix is taken back, so the incident is open again
        g.write("""MATCH (a:Action {id: $id})-[:FOR]->(i:Incident) WHERE i.status = 'mitigated' SET i.status = 'open'""",
                {"id": action_id})
        return {"id": action_id, "status": "executed", "incident": a["incident"], "incidents": covered}
    change_request(g, action_id)
    if a["kind"] != "page_owner":
        g.write("""
            MATCH (a:Action {id: $id})-[:FOR]->(i:Incident) WHERE i.status = 'open'
            SET i.status = 'mitigated'""", {"id": action_id})
        g.write("""
            MATCH (a:Action {id: $id})-[:TARGETS]->(s)
            CREATE (a)-[:CREATED]->(:Change {id: 'R-' + $id, kind: 'remediation', at: $at, summary: a.summary,
                                             risk: 'low'})-[:CHANGED]->(s)""", {"id": action_id, "at": at})
    return {"id": action_id, "status": "executed", "incident": a["incident"], "incidents": covered}


def resolve_incident(g: Graph, incident_id: str, root_cause_change_id: str | None, lesson: str,
                     cause_service: str | None = None) -> dict:
    """Close the incident and write what was learned. This is the memory the next investigation reads."""
    get_incident(g, incident_id)
    if root_cause_change_id:
        g.write("""
            MATCH (i:Incident {id: $inc}), (c:Change {id: $cid})
            MERGE (i)-[:ROOT_CAUSE]->(c)""", {"inc": incident_id, "cid": root_cause_change_id})
    elif cause_service:
        g.write("""
            MATCH (i:Incident {id: $inc}), (s:Service {name: $svc})
            CREATE (i)-[:ROOT_CAUSE]->(:Change {id: 'X-' + $inc, kind: 'infra', at: i.started,
                                                summary: 'No change: infrastructure failure on ' + $svc,
                                                risk: 'high'})-[:CHANGED]->(s)""",
                {"inc": incident_id, "svc": cause_service})
    g.write("""
        MATCH (i:Incident {id: $inc})
        SET i.status = 'resolved', i.resolved = $at
        CREATE (i)-[:TAUGHT]->(:Lesson {text: $lesson, at: $at})
        WITH i
        MATCH (a:Action {status: 'executed'})-[:FOR]->(i) WHERE coalesce(a.verified, true)
        MERGE (i)-[:RESOLVED_BY]->(a)""", {"inc": incident_id, "lesson": lesson, "at": clock(g, [incident_id])})
    store_signature(g, incident_id)
    return {"incident": incident_id, "status": "resolved"}


def record_investigation(g: Graph, incident_id: str, mode: str, ranking: dict, summary: str,
                         steps: int) -> str:
    """Each investigation is kept: the next one on the same incident starts from what this one found."""
    iid = "INV-" + uuid.uuid4().hex[:8].upper()
    top = ranking["suspects"][0] if ranking["suspects"] else None
    g.write("""
        MATCH (i:Incident {id: $inc})
        CREATE (v:Investigation {id: $id, at: $at, mode: $mode, summary: $summary, confidence: $conf,
                                 steps: $steps, top_service: $svc, top_change: $chg, wall_at: $wall})
        CREATE (v)-[:INVESTIGATED]->(i)
        WITH v
        OPTIONAL MATCH (c:Change {id: $chg})
        FOREACH (_ IN CASE WHEN c IS NULL THEN [] ELSE [1] END | CREATE (v)-[:BLAMED]->(c))""",
            {"inc": incident_id, "id": iid, "at": now(), "mode": mode, "summary": summary[:2000],
             "conf": ranking["confidence"], "steps": steps, "svc": top["service"] if top else None,
             "chg": top["change"]["id"] if top and top["change"] else None, "wall": int(time.time())})
    return iid


def past_investigations(g: Graph, incident_id: str) -> list[dict]:
    return g.read("""
        MATCH (v:Investigation)-[:INVESTIGATED]->(:Incident {id: $inc})
        RETURN v.id AS id, v.mode AS mode, v.summary AS summary, v.confidence AS confidence,
               v.top_service AS top_service, v.top_change AS top_change, v.wall_at AS wall_at
        ORDER BY v.wall_at DESC LIMIT 5""", {"inc": incident_id})


def graph_view(g: Graph) -> dict:
    """Services and CALLS edges for the UI canvas, with PageRank for node size."""
    nodes = g.read("""
        MATCH (s:Service)-[:OWNED_BY]->(t:Team)
        RETURN s.name AS id, s.kind AS kind, s.tier AS tier, s.internet_exposed AS exposed, t.name AS team""")
    edges = g.read("MATCH (a:Service)-[:CALLS]->(b:Service) RETURN a.name AS source, b.name AS target")
    pr = {r["service"]: r["score"] for r in critical_services(g, limit=100)}
    for n in nodes:
        n["pagerank"] = pr.get(n["id"], 0)
    return {"nodes": nodes, "edges": edges}


def stats(g: Graph) -> dict[str, Any]:
    labels = g.read("MATCH (n) RETURN labels(n)[0] AS label, count(n) AS n ORDER BY n DESC")
    edges = g.read("MATCH ()-[r]->() RETURN type(r) AS type, count(r) AS n ORDER BY n DESC")
    return {"nodes": {r["label"]: r["n"] for r in labels}, "edges": {r["type"]: r["n"] for r in edges}}


# --- agent handoffs and scored links -------------------------------------------------------------

ROLES = ("triage", "investigator", "skeptic", "responder")


def new_run_id() -> str:
    return "RUN-" + uuid.uuid4().hex[:8].upper()


def write_handoff(g: Graph, incident_id: str, role: str, summary: str, data: dict | None = None,
                  run_id: str | None = None) -> dict:
    """An agent's output, written to the graph. The next agent reads it back from there, never from memory,
    so a later session (or a different agent) can pick the incident up where this one stopped."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role}")
    get_incident(g, incident_id)
    eid = "EP-" + uuid.uuid4().hex[:8].upper()
    g.write("""
        MATCH (i:Incident {id: $inc})
        CREATE (e:Episode {id: $id, role: $role, run: $run, summary: $summary, data: $data, at: $at, wall_at: $wall})
        CREATE (e)-[:ABOUT]->(i)
        WITH e
        OPTIONAL MATCH (prev:Episode {run: $run}) WHERE prev.id <> $id AND prev.wall_at <= $wall
        WITH e, prev ORDER BY prev.wall_at DESC LIMIT 1
        FOREACH (_ IN CASE WHEN prev IS NULL THEN [] ELSE [1] END | CREATE (e)-[:READ]->(prev))""",
            {"inc": incident_id, "id": eid, "role": role, "run": run_id or eid, "summary": summary[:2000],
             "data": json.dumps(data or {}, default=str)[:20000], "at": now(), "wall": time.time()})
    return {"id": eid, "role": role, "run": run_id or eid}


def read_handoff(g: Graph, incident_id: str, role: str | None = None, run_id: str | None = None) -> dict | None:
    """The latest handoff on an incident (optionally from one role, or one investigation run)."""
    rows = g.read("""
        MATCH (e:Episode)-[:ABOUT]->(:Incident {id: $inc})
        WHERE ($role IS NULL OR e.role = $role) AND ($run IS NULL OR e.run = $run)
        RETURN e.id AS id, e.role AS role, e.run AS run, e.summary AS summary, e.data AS data
        ORDER BY e.wall_at DESC LIMIT 1""", {"inc": incident_id, "role": role, "run": run_id})
    if not rows:
        return None
    r = rows[0]
    r["data"] = json.loads(r["data"] or "{}")
    return r


def record_suspicions(g: Graph, incident_id: str, ranking: dict) -> None:
    """Keep the judge's verdicts as scored edges: (Incident)-[:SUSPECTED_CAUSE {score, rank}]->(Change|Service),
    and (Incident)-[:SIMILAR_TO {score, reason}]->(past Incident) for every precedent it leaned on."""
    g.write("MATCH (:Incident {id: $inc})-[r:SUSPECTED_CAUSE|SIMILAR_TO]->() DELETE r", {"inc": incident_id})
    rows = [{"rank": i + 1, "score": s["score"], "change": (s["change"] or {}).get("id"), "service": s["service"],
             "coverage": s["footprint"]["coverage"]} for i, s in enumerate(ranking["suspects"][:5])]
    g.write("""
        UNWIND $rows AS r
        MATCH (i:Incident {id: $inc})
        OPTIONAL MATCH (c:Change {id: r.change})
        OPTIONAL MATCH (s:Service {name: r.service})
        OPTIONAL MATCH (n:Node {name: r.service})
        WITH i, r, coalesce(c, s, n) AS target
        CREATE (i)-[:SUSPECTED_CAUSE {rank: r.rank, score: r.score, coverage: r.coverage, confidence: $conf}]->(target)""",
            {"inc": incident_id, "rows": rows, "conf": ranking["confidence"]})
    sims = {}
    for s in ranking["suspects"][:3]:
        for p in s["precedents"]:
            kind = (s["change"] or {}).get("kind")
            score = 1.0 if p["cause_kind"] == kind or (kind is None and p["cause_kind"] not in ("deploy", "config", "flag")) else 0.5
            score = round(score * s["score"], 3)
            if score > sims.get(p["incident"], {}).get("score", 0):
                sims[p["incident"]] = {"past": p["incident"], "score": score,
                                       "reason": f"{p['cause_kind']} on {s['service']}: {p['cause']}"}
    if sims:
        g.write("""
            UNWIND $sims AS x
            MATCH (i:Incident {id: $inc}), (p:Incident {id: x.past})
            CREATE (i)-[:SIMILAR_TO {score: x.score, reason: x.reason}]->(p)""",
                {"inc": incident_id, "sims": list(sims.values())})


# --- the skeptic ---------------------------------------------------------------------------------

SKEPTIC_TOLERANCE = 0.15   # a challenger this close to the leader's score may take over if it explains more
SKEPTIC_ROUNDS = 2


def _challenges(lead: dict, ranking: dict, others: list[dict], groups: list[dict] | None = None) -> tuple[list[dict], dict | None]:
    """Every check the skeptic runs against one leader. Returns the checks and, if one fails in a way another
    suspect answers better, that suspect."""
    cone = set(ranking.get("alert_cone") or [])
    sym = ranking["incident"]["symptom"]
    fp = lead["footprint"]
    explained = set(fp["explained"])
    missing = sorted(cone - explained - {sym}) if cone else []
    checks = []
    better = None
    if missing:
        rivals = [o for o in others if len(cone & set(o["footprint"]["explained"])) > len(cone & explained)
                  and o["score"] >= lead["score"] - SKEPTIC_TOLERANCE]
        better = max(rivals, key=lambda o: (len(cone & set(o["footprint"]["explained"])), o["score"]), default=None)
        checks.append({"check": "explains every alert joined to the symptom", "passed": False,
                       "detail": f"leaves {', '.join(missing)} unexplained"
                                 + (f"; {_label(better)} explains more and scores {better['score']}" if better else
                                    "; no other suspect does better within reach")})
    else:
        checks.append({"check": "explains every alert joined to the symptom", "passed": True,
                       "detail": f"{len(cone & explained)} of {len(cone)}"})
    checks.append({"check": "alerts arrive in the predicted order", "passed": bool(fp["in_order"]),
                   "detail": " → ".join(x["service"] for x in fp["sequence"]) or "no alerts after it"})
    if lead["change"]:
        checks.append({"check": "the change landed before the incident", "passed": lead["minutes_before"] >= 0,
                       "detail": f"{lead['minutes_before']:g} min before"})
    chain = lead["factors"]["alert_chain"]
    checks.append({"check": "alerts trace a full path to the symptom", "passed": chain >= 0.7,
                   "detail": "silent cause under a fully alerting path" if chain == 0.6 else f"alert chain {chain}"})
    if groups:
        # Every connected group of alerts (WCC) needs an owner: the leader's own group, or an independent fault.
        covered = set(explained)
        for o in ranking.get("other_faults") or []:
            covered |= set(o["explains"])
        orphans = [g for g in groups if not g["has_symptom"] and not covered & set(g["services"])]
        checks.append({"check": "every separate group of alerts (WCC) is accounted for", "passed": not orphans,
                       "detail": f"{len(groups)} group(s)" + (f"; nothing explains {', '.join(g['first_to_alert'] for g in orphans)}" if orphans else "")})
    runner = next((o for o in others if o is not lead), None)
    gap = round(lead["score"] - runner["score"], 3) if runner else lead["score"]
    checks.append({"check": "clearly ahead of the runner-up", "passed": gap >= 0.1,
                   "detail": f"{gap} ahead of {_label(runner)}" if runner else "no runner-up"})
    return checks, better


def _label(s: dict | None) -> str:
    if not s:
        return "nothing"
    if s.get("type") == "host":
        return f"{s['service']} (shared host)"
    return (s["change"] or {}).get("id") or f"{s['service']} (no change)"


def skeptic_review(ranking: dict, groups: list[dict] | None = None) -> dict:
    """Challenge the judge's leader: what doesn't it explain, did its alerts come in the right order, did the
    change land before the incident, is it clearly ahead? If another suspect explains more of the symptom's
    alerts and scores within reach, it takes over, and the new leader faces the same checks (two rounds at
    most). Deterministic: the same ranking always gets the same review."""
    sus = list(ranking["suspects"])
    if not sus:
        return {"verdict": "no suspect", "rounds": [], "leader": None, "overturned": False, "failed_checks": 0,
                "confidence_p": 0.0, "confidence": "none", "suspects": sus}
    lead, rounds, tried = sus[0], [], set()
    for _ in range(SKEPTIC_ROUNDS):
        tried.add(_label(lead))
        others = [o for o in sus if o is not lead]
        checks, better = _challenges(lead, ranking, others, groups)
        rounds.append({"leader": _label(lead), "score": lead["score"], "checks": checks,
                       "handed_to": _label(better) if better and _label(better) not in tried else None})
        if not better or _label(better) in tried:
            break
        lead = better
    failed = sum(not c["passed"] for c in rounds[-1]["checks"])
    overturned = lead is not sus[0]
    ordered = [lead] + [o for o in sus if o is not lead]
    runner = ordered[1]["score"] if len(ordered) > 1 else 0.0
    p, _ = confidence_from(lead["score"], lead["score"] - runner)
    p = round(p * (0.85 ** failed), 3)
    label = "high" if p >= 0.85 else "medium" if p >= 0.6 else "low"
    verdict = "overturned" if overturned else "upheld" if failed == 0 else "upheld with doubts"
    return {"verdict": verdict, "overturned": overturned, "leader": _label(lead), "rounds": rounds,
            "failed_checks": failed, "confidence_p": p, "confidence": label, "suspects": ordered}


def apply_review(ranking: dict, review: dict) -> dict:
    """The ranking as the skeptic left it: leader first, confidence from the review."""
    return {**ranking, "suspects": review["suspects"], "confidence": review["confidence"],
            "confidence_p": review["confidence_p"], "skeptic": {k: v for k, v in review.items() if k != "suspects"}}


def challenge_leader(g: Graph, incident_id: str) -> dict:
    """Tool form for agents: rank, split the alerts into connected groups (WCC), then review."""
    ranking = rank_suspects(g, incident_id)
    review = skeptic_review(ranking, alert_clusters(g, incident_id)["groups"])
    return {k: v for k, v in apply_review(ranking, review).items() if k in ("skeptic", "confidence", "confidence_p")} | {
        "leader": review["suspects"][0] if review["suspects"] else None}


# --- checking claims against the graph -----------------------------------------------------------

_ID = re.compile(r"\b(?:H-INC|INC|ACT|RB|[CDFAH])-[0-9A-Z]{1,8}\b")
_TIME = re.compile(r"\b(\d{2}):(\d{2}) UTC\b")


_SVC = r"([a-z][a-z0-9]*(?:-[a-z0-9]+)*)"


def _claim_context(g: Graph, ranking: dict, ids: list[str], services: set[str], start: int) -> dict:
    """What the graph says about the things a verdict might claim: which service each change touched, which
    suspects may be called a cause, which were ruled out, and when each service first alerted."""
    changed = {r["id"]: r["s"] for r in g.read(
        "MATCH (c:Change)-[:CHANGED]->(s:Service) WHERE c.id IN $ids RETURN c.id AS id, s.name AS s", {"ids": ids})}
    sus = ranking.get("suspects") or []
    lead = sus[0] if sus else None
    causes = {_label(lead)} if lead else set()
    if lead and not lead["change"]:
        causes.add(lead["service"])
    for o in ranking.get("other_faults") or []:
        causes.add((o["change"] or {}).get("id") or o["service"])
    scores = {_label(x): x["score"] for x in sus}
    ruled = {c["id"]: c["reason"] for c in ranking.get("ruled_out") or []}
    first = {}
    for a in alerts_near(g, sorted(services), start):
        first[a["service"]] = min(first.get(a["service"], a["at"]), a["at"])
    return {"changed": changed, "causes": causes, "lead": _label(lead) if lead else None, "scores": scores,
            "ruled": ruled, "first": first, "services": services}


def _meaning_problems(text: str, sem: dict) -> list[str]:
    """Claims must also be right, not just refer to real things: a change must have touched the service the
    claim pairs it with, only the leader or an independent fault may be called a cause, and "A alerted
    before B" must match the alert times."""
    out = []
    for cid, svc in re.findall(rf"\b([CDF]-\d+)\)?\s+(?:changed|on|to|touched|deployed to)\s+{_SVC}", text):
        real = sem["changed"].get(cid)
        if real and svc in sem["services"] and svc != real:
            out.append(f"{cid} changed {real}, not {svc}")
    causal = re.findall(r"\b([CDF]-\d+)\)?\s+(?:caused|is the (?:most likely |likely |root )?cause|is behind)\b", text) + \
        re.findall(r"\bcaused by ([CDF]-\d+)\b", text)
    for cid in causal:
        if cid in sem["causes"]:
            continue
        if cid in sem["ruled"]:
            out.append(f"{cid} cannot be the cause: {sem['ruled'][cid]}")
        elif cid in sem["scores"]:
            out.append(f"{cid} is not the cause: it scored {sem['scores'][cid]}, the leader is {sem['lead']}")
        elif cid in sem["changed"]:
            out.append(f"{cid} is not among the suspects")
    for a, rel, b in re.findall(rf"\b{_SVC} alerted (before|after) {_SVC}\b", text):
        ta, tb = sem["first"].get(a), sem["first"].get(b)
        if ta is None or tb is None:
            out.append(f"no alert on {a if ta is None else b} to compare")
        elif (rel == "before" and not ta < tb) or (rel == "after" and not ta > tb):
            clock = lambda x: time.strftime("%H:%M UTC", time.gmtime(x))  # noqa: E731
            out.append(f"{a} first alerted at {clock(ta)}, {b} at {clock(tb)}: {a} did not alert {rel} {b}")
    for a in re.findall(rf"\b{_SVC} alerted first\b", text):
        if sem["first"] and a in sem["first"] and sem["first"][a] > min(sem["first"].values()):
            earliest = min(sem["first"], key=sem["first"].get)
            out.append(f"{earliest} alerted before {a}")
    return out


def verify_claims(g: Graph, incident_id: str, findings: dict, ranking: dict) -> dict:
    """Every id, service and clock time a verdict cites must exist in the graph, and the verdict itself must
    hang together: the blamed change exists, changed the named service, and is one of the judge's suspects.
    Claims that fail are reported (and dropped from the evidence by the caller)."""
    items = [("summary", findings.get("summary") or "")] + [("evidence", e) for e in findings.get("evidence") or []]
    ids = sorted({m for _, t in items for m in _ID.findall(t)} | ({findings["change_id"]} if findings.get("change_id") else set()))
    known = {r["id"]: r for r in g.read("""
        MATCH (n) WHERE n.id IN $ids
        RETURN n.id AS id, labels(n)[0] AS label, n.at AS at""", {"ids": ids})} if ids else {}
    services = {r["s"] for r in g.read("MATCH (s:Service) RETURN s.name AS s")}
    hosts = {r["s"] for r in g.read("MATCH (n:Node) RETURN n.name AS s")}
    start = get_incident(g, incident_id)["started"]
    times = {r["at"] for r in g.read("""
        MATCH (n) WHERE (n:Alert OR n:Change) AND n.at >= $a AND n.at <= $b RETURN n.at AS at""",
                                     {"a": start - 3 * HOUR_S, "b": start + HOUR_S})}
    clock = {(t // 60) % 1440 for t in times}
    sem = _claim_context(g, ranking, ids, services, start)

    claims = []
    for kind, text in items:
        problems = [f"{i} is not in the graph" for i in _ID.findall(text) if i not in known]
        for hh, mm in _TIME.findall(text):
            minute = int(hh) * 60 + int(mm)
            if not any(abs(minute - c) <= 1 for c in clock):
                problems.append(f"nothing in the graph happened at {hh}:{mm} UTC")
        problems += _meaning_problems(text, sem)
        named = {w for w in re.findall(r"[a-z][a-z0-9-]+", text) if w in services}
        claims.append({"kind": kind, "text": text, "ok": not problems, "problems": problems, "services": sorted(named)})

    verdict = []
    cid, svc = findings.get("change_id"), findings.get("root_cause_service")
    if cid:
        hit = g.read("MATCH (c:Change {id: $id})-[:CHANGED]->(s:Service) RETURN s.name AS s", {"id": cid})
        if not hit:
            verdict.append(f"{cid} is not a change in the graph")
        elif svc and hit[0]["s"] != svc:
            verdict.append(f"{cid} changed {hit[0]['s']}, not {svc}")
    if svc and svc not in services | hosts:
        verdict.append(f"{svc} is not a service or a node")
    top3 = [(_label(s), s["service"]) for s in ranking["suspects"][:3]]
    if svc and not any((cid and lab == cid) or (not cid and s == svc) for lab, s in top3):
        verdict.append("the blamed cause is not among the judge's top three suspects")
    ok = [c for c in claims if c["ok"]]
    return {"total": len(claims), "supported": len(ok), "claims": claims, "verdict_problems": verdict,
            "verdict_consistent": not verdict}


# --- the evidence gate ---------------------------------------------------------------------------------------

# Every check a verdict goes through before it is called proven, each with the question it asks. G1, G2 and G8 are
# about what the graph can show at all: if one fails, the answer is that the graph can't prove this. The others
# are about how strong the case is: if one fails, the leader stands but not with confidence.
GATE = [
    ("G1", "In the graph", "the blamed change, service or host is a node in this company's graph"),
    ("G2", "On a call path", "a CALLS path runs from the symptom down to it"),
    ("G3", "There first", "it landed (or failed) before the symptom did, and nothing below it was failing earlier"),
    ("G4", "Alerts climb the path", "every service between it and the symptom alerted after it, deepest first"),
    ("G5", "Explains every alert", "its footprint covers every alert joined to the symptom, and every separate alert group has a cause"),
    ("G6", "No rival survives", "every other suspect fails at least one of G2 to G5 (and G9, for a flag)"),
    ("G7", "Every claim checked", "every id, service and time in the verdict is backed by the graph"),
    ("G8", "Nothing failing off the graph", "no service started failing before the symptom without a CALLS link the judge could follow"),
    ("G9", "The flag's own experiment", "a flag is blamed only if Flagsmith's experiment shows its users failing more than the ones without it; "
     "a flag whose experiment shows no difference is cleared, and no flag the experiments call harmful is left out"),
]
GATE_NAMES = {k: name for k, name, _ in GATE}
GATE_HARD = {"G1", "G2", "G8"}
VERDICTS = {"confirmed": "Confirmed", "not_confident": "Not confident", "cannot_prove": "The graph can't prove this"}


def _traced(g: Graph, fn, *args, **kw):
    """Run fn and return its result with the queries it ran, so each check shows the Cypher that decided it."""
    mark = len(g.trace.queries)
    out = fn(*args, **kw)
    return out, g.trace.queries[mark:]


def _check(cid: str, passed: bool, detail: str, queries: list[dict] | None = None) -> dict:
    asks = next(a for k, _, a in GATE if k == cid)
    return {"id": cid, "name": GATE_NAMES[cid], "asks": asks, "passed": bool(passed), "detail": detail,
            "queries": queries or []}


def _hm(ts: int) -> str:
    return time.strftime("%H:%M", time.gmtime(ts))


def _flag_verdicts(g: Graph, suspects: list[dict]) -> dict[str, list[dict]]:
    """Flagsmith's experiment verdicts for every flag change among the suspects, by change id."""
    from . import flagsmith
    out = {}
    for s in suspects:
        c = s.get("change") or {}
        if c.get("kind") == "flag" and c.get("key"):
            out[c["id"]] = flagsmith.experiment_verdicts(g, s["service"], c["key"])
    return out


def _pct(x) -> str:
    return "?" if x is None else "under 0.1%" if x < 0.001 else f"{x:.1%}" if x < 0.1 else f"{x:.0%}"


def _flag_check(c: dict, verdicts: list[dict]) -> dict | None:
    """G9 for one flag: None when Flagsmith has no experiment on it (nothing to read, so nothing to check)."""
    if not verdicts:
        return None
    worse = [v for v in verdicts if v["verdict"] == "worse"]
    leans = [v for v in verdicts if v["verdict"] == "leaning_worse"]
    clear = [] if leans else [v for v in verdicts if v["verdict"] == "no_difference"]   # leaning against it: not cleared
    pick = (worse or leans or clear or verdicts)[0]
    diag = pick.get("source") == "diagnostic"
    who = ("Flagsmith experiment" if pick.get("source") == "flagsmith" else "Hypocenter's diagnostic split" if diag
           else "Experiment (simulated)")
    if pick.get("computed_by") == "hypocenter":
        who += " (Flagsmith's counts; its engine gave no inference, so Hypocenter computed the chance)"
    if diag and pick.get("lift") is not None:
        # a random half had the flag off: the failure rate with it on for everyone, against with it off for half
        said = (f"with it off for a random half of users, {pick['metric']} went from {_pct(pick['arm_rate'])} to "
                f"{_pct(pick['control_rate'])} (n {pick['arm_n']} and {pick['control_n']} requests; {pick['lift']:+.0%} with it on "
                f"for everyone, 95% CI {pick['ci_low']:+.0%} to {pick['ci_high']:+.0%}; chance it's harmless {_pct(pick['chance_to_win'])})")
    else:
        said = (f"{pick['arm']} users {_pct(pick['arm_rate'])} vs {_pct(pick['control_rate'])} without it on {pick['metric']} "
                f"(n {pick['arm_n']} and {pick['control_n']}; lift {pick['lift']:+.0%}, 95% CI {pick['ci_low']:+.0%} to {pick['ci_high']:+.0%}; "
                f"chance it beats control {_pct(pick['chance_to_win'])})" if pick.get("lift") is not None else f"{pick['arm']} on {pick['metric']}")
    exp = {k: pick.get(k) for k in ("arm", "verdict", "metric", "arm_rate", "control_rate", "arm_n", "control_n", "lift",
                                    "ci_low", "ci_high", "chance_to_win", "source", "computed_by")} | {"key": c["key"], "change": c["id"]}
    if worse:
        return {**_check("G9", True, f"{who} on {c['key']}: its users fail more: {said}"), "experiment": exp}
    if leans:
        return {**_check("G9", True, f"{who} on {c['key']} leans against it: {said}. Its 95% interval still spans zero, "
                                     f"so the data fits the flag being harmless too: not proven yet, it needs more traffic. "
                                     f"Timing and path evidence only"),
                "experiment": {**exp, "verdict": "leaning_worse"}}
    if clear:
        return {**_check("G9", False, f"{who} on {c['key']} shows no difference: {said}. The flag's users fail no more "
                                      f"than the others, so it is cleared"), "experiment": exp}
    broken = next((v for v in verdicts if v["verdict"] == "broken_split"), None)
    if broken:
        by = "Flagsmith's" if broken.get("srm_source") == "flagsmith" else "the sample ratio"
        return {**_check("G9", True, f"{who} on {c['key']}: users weren't split as the experiment says ({by} check, "
                                     f"p {broken['srm_p']:.2g}; {broken['arm_n']} and {broken['control_n']} identities). "
                                     f"Its numbers can't blame or clear the flag: timing and path evidence only"),
                "experiment": {**exp, "verdict": "broken_split", "srm_p": broken.get("srm_p")}}
    return {**_check("G9", True, f"{who} on {c['key']} has too few users to judge ({pick['arm_n']} and {pick['control_n']}); "
                              f"timing and path evidence only"), "experiment": exp}


def _suspect_gate(s: dict, ranking: dict) -> list[dict]:
    """G2 to G5 for one suspect, from what the judge already read. The competitor sweep runs these on every
    suspect, so a rival that still stands keeps the leader from being called proven."""
    sym = ranking["incident"]["symptom"]
    cone = set(ranking.get("alert_cone") or [])
    fp = s["footprint"]
    if s["change"]:
        first = s["minutes_before"] >= 0 and not s.get("from_below")
        when = (f"landed {s['minutes_before']:g} min before the incident" if s["minutes_before"] >= 0
                else f"landed {-s['minutes_before']:g} min after the incident started")
        when += "; something below it was failing first" if s.get("from_below") else ""
    else:
        first = s["factors"].get("earliness", 0) >= 1.0
        when = f"first alert {s['minutes_before']:g} min before the incident" + ("" if first else f", after {sym} alerted")
    chain = s["factors"]["alert_chain"]
    seq = " → ".join(f"{x['service']} {_hm(x['at'])}" for x in fp["sequence"])
    missing = sorted(cone - set(fp["explained"]) - {sym})
    covered = set(fp["explained"]) | {x for o in ranking.get("other_faults") or [] for x in o["explains"]}
    orphans = [gr["first_to_alert"] for gr in ranking.get("alert_groups") or []
               if not gr["has_symptom"] and not covered & set(gr["services"])]
    explain = f"explains {len(cone & set(fp['explained']))} of {len(cone)} alerting services joined to {sym}"
    if missing:
        explain += f"; not {', '.join(missing)}"
    if orphans:
        explain += f"; nothing explains the group that starts at {', '.join(orphans)}"
    return [
        _check("G2", bool(s["path"]), " → ".join(s["path"]) + f" ({len(s['path']) - 1} hop{'s' if len(s['path']) != 2 else ''})"
               if s["path"] else f"no CALLS path from {sym}"),
        _check("G3", first, when),
        _check("G4", chain >= 0.7, f"alert chain {chain:g}" + (f": {seq}" if seq else "")
               + (" (the cause itself never alerted)" if chain == 0.6 else "")),
        _check("G5", not missing and not orphans, explain),
    ] + [x for x in [_flag_check(s["change"], (ranking.get("flag_experiments") or {}).get(s["change"]["id"], []))
                     if s.get("change") and s["change"].get("kind") == "flag" else None] if x]


def evidence_gate(g: Graph, incident_id: str, ranking: dict | None = None, findings: dict | None = None) -> dict:
    """The named checks a verdict has to pass before it is called proven, each with the query that decided it.

    The leader goes through all eight. Every other suspect goes through G2 to G5 (the competitor sweep), every
    change the judge ruled out is shown with why, and every failure the graph can't link is shown as a topology
    question rather than as safe. The verdict is `confirmed` (all pass), `not_confident` (the graph can show the
    leader but the case has a hole) or `cannot_prove` (no suspect, or G1, G2 or G8 fails). Read-only; G7 runs only
    when there are findings to check (`claim_check` in the result)."""
    if ranking is None:
        ranking = rank_suspects(g, incident_id)
        groups = alert_clusters(g, incident_id)["groups"]
        ranking = apply_review(ranking, skeptic_review(ranking, groups))
        ranking["alert_groups"] = groups
    inc = ranking["incident"]
    sym, start, depth = inc["symptom"], inc["started"], ranking.get("depth", MAX_HOPS)
    sus = ranking["suspects"]
    lead = sus[0] if sus else None
    flag_x, flag_q = _traced(g, _flag_verdicts, g, sus)
    ranking = {**ranking, "flag_experiments": flag_x}
    checks: list[dict] = []
    claim_check = None

    if lead:
        svc, c = lead["service"], lead["change"]
        # G1: the cause is really there.
        if c:
            rows, q = _traced(g, g.read, """
                MATCH (c:Change {id: $id})-[:CHANGED]->(s:Service)
                RETURN c.id AS id, c.kind AS kind, c.at AS at, s.name AS service""", {"id": c["id"]})
            ok = bool(rows) and rows[0]["service"] == svc
            checks.append(_check("G1", ok, f"{c['id']}: {c['kind']} on {svc} at {_hm(rows[0]['at'])}" if ok
                                 else f"{c['id']} is not a change on {svc} in the graph", q))
        else:
            label = "Node" if lead["type"] == "host" else "Service"
            rows, q = _traced(g, g.read, f"MATCH (n:{label} {{name: $name}}) RETURN n.name AS name", {"name": svc})
            checks.append(_check("G1", bool(rows), f"{label.lower()} {svc}" if rows else f"no {label.lower()} {svc} in the graph", q))
        # G2: a call path from the symptom down to it (for a shared host, to the hosted service that failed first).
        target = lead["path"][-1] if lead["path"] else svc
        paths, q = _traced(g, paths_between, g, sym, target)
        paths = [p for p in paths if len(p) - 1 <= depth]
        checks.append(_check("G2", bool(paths), (" → ".join(paths[0]) + f" ({len(paths[0]) - 1} hop{'s' if len(paths[0]) != 2 else ''}"
                                                 + (f", {len(paths)} paths" if len(paths) > 1 else "") + ")")
                             if paths else f"no CALLS path from {sym} down to {target} within {depth} hops", q))
        # G3: there first. A change inside the window, before the incident, with nothing below it already failing.
        alerts = ranking.get("alerts") or []
        cone = set(ranking.get("alert_cone") or [])
        sym_first = min((a["at"] for a in alerts if a["service"] == sym), default=start)
        if c:
            at = c["at"]
            below, q = _traced(g, _from_below, g, svc, cone, alerts, at)
            inside = start - WINDOW_MIN * 60 <= at <= start
            detail = (f"landed {_hm(at)}, {round((start - at) / 60, 1):g} min before the incident" if at <= start
                      else f"landed {_hm(at)}, after the incident started at {_hm(start)}")
            if inside and below:
                detail += "; something below it was already failing"
            checks.append(_check("G3", inside and not below, detail, q))
        else:
            first = lead.get("first_alert") or min((a["at"] for a in alerts if a["service"] == target), default=start)
            seen, q = _traced(g, alerts_near, g, sorted({target, sym}), start)
            ok = first <= sym_first and bool(seen)
            checks.append(_check("G3", ok, f"{target} first alerted {_hm(first)}, {sym} at {_hm(sym_first)}", q))
        # G4: the alerts climb the path, deepest first.
        on_path, q = _traced(g, alerts_near, g, lead["path"], start)
        chain = lead["factors"]["alert_chain"]
        firsts: dict[str, int] = {}
        for a in on_path:
            if a["at"] >= ((c or {}).get("at") or 0):
                firsts.setdefault(a["service"], a["at"])
        climb = " → ".join(f"{x} {_hm(firsts[x])}" for x in reversed(lead["path"]) if x in firsts)
        checks.append(_check("G4", chain >= 0.7, f"alert chain {chain:g}" + (f": {climb}" if climb else "")
                             + (" (the cause itself never alerted)" if chain == 0.6 else ""), q))
        # G5: the footprint (who calls it: SSpaths backwards) covers the symptom's alerts; WCC groups all owned.
        q = []
        if lead["type"] != "host":
            _, q = _traced(g, callers, g, svc)
        if ranking.get("alert_groups") is not None:
            _, q2 = _traced(g, alert_clusters, g, incident_id)
            q += q2
        g5 = _suspect_gate(lead, ranking)[3]
        checks.append({**g5, "queries": q})
        # G6: the competitor sweep. No query of its own: it is G2 to G5 run on every other suspect.
        survivors = [_label(o) for o in sus[1:] if all(x["passed"] for x in _suspect_gate(o, ranking))]
        checks.append(_check("G6", not survivors,
                             (f"{', '.join(survivors)} also pass{'es' if len(survivors) == 1 else ''} G2 to G5" if survivors
                              else f"each of the other {len(sus) - 1} suspect{'s' if len(sus) != 2 else ''} fails at least one of G2 to G5"
                              if len(sus) > 1 else "no other suspect")))
        # G7: the narrative's claims, looked up.
        if findings is not None:
            claim_check, q = _traced(g, verify_claims, g, incident_id, findings, ranking)
            ok = claim_check["supported"] == claim_check["total"] and claim_check["verdict_consistent"]
            checks.append(_check("G7", ok, f"{claim_check['supported']} of {claim_check['total']} claims backed by the graph"
                                 + ("" if claim_check["verdict_consistent"] else "; " + "; ".join(claim_check["verdict_problems"])), q))

    # G8: nothing failing off the graph. Recomputed here so the check carries its own queries.
    if depth == MAX_HOPS:
        deps, q = _traced(g, dependencies, g, sym)
        alerts = ranking.get("alerts") or []
        sym_first = min((a["at"] for a in alerts if a["service"] == sym), default=start)
        unlinked, q2 = _traced(g, unlinked_failures, g, inc, {sym} | {d["service"] for d in deps}, sym_first)
        checks.append(_check("G8", not unlinked, "; ".join(u["reason"] for u in unlinked) if unlinked
                             else f"every service that alerted before {sym} did is linked to it, or to another open incident", q + q2))
    else:
        unlinked = []

    # G9: the flag's own experiment. Flagsmith ran a randomised split; its verdict is evidence the timing can't give.
    lead_flag = lead and (lead.get("change") or {}).get("kind") == "flag"
    mine = _flag_check(lead["change"], flag_x.get(lead["change"]["id"], [])) if lead_flag else None
    key_of = {(x.get("change") or {}).get("id"): (x.get("change") or {}).get("key") for x in sus}
    lead_key = lead["change"]["key"] if lead_flag else None
    harmful = sorted({key_of[c_id] for c_id, vs in flag_x.items()          # other flags, not other changes to this one
                      if any(v["verdict"] == "worse" for v in vs) and key_of.get(c_id) != lead_key})
    cleared = [c_id for c_id, vs in flag_x.items() if vs and not any(v["verdict"] in ("worse", "leaning_worse") for v in vs)
               and any(v["verdict"] == "no_difference" for v in vs)]
    cleared_keys = sorted({key_of[c] for c in cleared if key_of.get(c)})
    if lead and harmful:
        checks.append({**_check("G9", False, f"The experiment on {', '.join(harmful)} says it hurts its users, but the verdict "
                                             f"blames {_label(lead)}: look at the flag", flag_q), "harmful": harmful})
    elif mine:
        rivals = [k for k in cleared_keys if k != lead_key]
        checks.append({**mine, "queries": flag_q, "cleared": rivals,
                       "detail": mine["detail"] + (f". The other flag{'s' if len(rivals) > 1 else ''} changed then, {', '.join(rivals)}, "
                                                  f"{'are' if len(rivals) > 1 else 'is'} cleared by {'their' if len(rivals) > 1 else 'its'} own experiment"
                                                  if rivals and mine["passed"] else "")})
    elif lead:
        checks.append({**_check("G9", True, ("no experiment on " + lead["change"]["key"] + ": timing and path evidence only")
                             if lead_flag else ("not a flag" + (f"; the experiments clear {', '.join(cleared)}" if cleared
                                                                 else ", and no flag on the path has an experiment saying otherwise")),
                             flag_q), "cleared": cleared_keys})

    failed = [x for x in checks if not x["passed"]]
    if not lead:
        verdict = "cannot_prove"
        headline = f"No suspect: nothing on {sym}'s call path changed or failed first, so the graph can't prove a cause."
    elif any(x["id"] in GATE_HARD for x in failed):
        verdict = "cannot_prove"
        why = next(x for x in failed if x["id"] in GATE_HARD)
        headline = f"The graph can't prove {_label(lead)}: " + (why["detail"] if why["id"] != "G8" else unlinked[0]["reason"])
    elif failed:
        verdict = "not_confident"
        names = [x["name"].lower() for x in failed]
        headline = f"{_label(lead)} leads, but fails {', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else names[0]}: not confident."
    else:
        verdict = "confirmed"
        headline = f"{_label(lead)} passes all {len(checks)} checks."

    sweep = []
    for i, s in enumerate(sus):
        mine = checks if i == 0 else _suspect_gate(s, ranking)
        fails = [x["id"] for x in mine if not x["passed"]]
        sweep.append({"label": _label(s), "service": s["service"], "change": (s["change"] or {}).get("id"),
                      "score": s["score"], "status": "leader" if i == 0 else "survives" if not fails else "rejected",
                      "failed": fails, "detail": "; ".join(f"{x['id']} {x['detail']}" for x in mine if not x["passed"])})
    for r in ranking.get("ruled_out") or []:
        sweep.append({"label": r["id"], "service": r["service"], "change": r["id"], "score": None, "status": "rejected",
                      "failed": ["G2"], "detail": r["reason"]})
    for u in unlinked:
        for cid in u["changes"] or [None]:
            sweep.append({"label": cid or f"{u['service']} (no change)", "service": u["service"], "change": cid,
                          "score": None, "status": "not proven", "failed": ["G2"], "detail": u["reason"]})
    out = {"incident": incident_id, "leader": _label(lead) if lead else None, "verdict": verdict,
           "verdict_label": VERDICTS[verdict], "headline": headline, "checks": checks,
           "passed": len(checks) - len(failed), "total": len(checks), "sweep": sweep, "unlinked": unlinked}
    if claim_check is not None:
        out["claim_check"] = claim_check
    return out


def record_gate(g: Graph, investigation_id: str, gate: dict) -> dict:
    """Keep the gate's run with the investigation: (Investigation)-[:GATED]->(GateRun), and a TESTED edge from the
    run to every change, service or host it judged, with how each fared, rejections and topology questions too."""
    rows = [{"change": x["change"], "service": x["service"], "status": x["status"], "failed": x["failed"],
             "score": x["score"], "rank": i + 1} for i, x in enumerate(gate["sweep"])]
    checks = [{k: x[k] for k in ("id", "name", "passed", "detail")} for x in gate["checks"]]
    g.write("""
        MATCH (v:Investigation {id: $inv})
        CREATE (v)-[:GATED]->(gr:GateRun {verdict: $verdict, leader: $leader, passed: $passed, total: $total,
                                         checks: $checks, at: $at})
        WITH gr
        UNWIND $rows AS r
        OPTIONAL MATCH (c:Change {id: r.change})
        OPTIONAL MATCH (s:Service {name: r.service})
        OPTIONAL MATCH (n:Node {name: r.service})
        WITH gr, r, coalesce(c, s, n) AS t
        WHERE t IS NOT NULL
        CREATE (gr)-[:TESTED {status: r.status, failed: r.failed, score: r.score, rank: r.rank}]->(t)""",
            {"inv": investigation_id, "verdict": gate["verdict"], "leader": gate["leader"], "passed": gate["passed"],
             "total": gate["total"], "checks": json.dumps(checks), "at": now(), "rows": rows})
    return {"verdict": gate["verdict"], "tested": len(rows)}


# --- graph algorithms as agent tools -------------------------------------------------------------

BETWEENNESS_SAMPLE = 500    # exact up to this many services; above it, a fixed-seed sample of source nodes


def single_points_of_failure(g: Graph, limit: int = 8) -> list[dict]:
    """Betweenness over CALLS: the services the most call paths run through. A fault there cuts the most
    traffic, so it changes severity and who needs to know. Up to BETWEENNESS_SAMPLE services every node is a
    source, so the ranking is exact; above that (the scale benchmark ran FalkorDB out of memory computing it
    exactly at 3,000 services) it samples that many sources with a fixed seed: approximate, and the same graph
    always gives the same ranking."""
    n = g.read("MATCH (s:Service) RETURN count(s) AS n")[0]["n"]
    rows = g.read("""
        CALL algo.betweenness({nodeLabels: ['Service'], relationshipTypes: ['CALLS'],
                               samplingSize: $k, samplingSeed: 1}) YIELD node, score
        RETURN node.name AS service, score ORDER BY score DESC, service""", {"k": min(max(n, 1), BETWEENNESS_SAMPLE)})
    top = rows[0]["score"] if rows and rows[0]["score"] else 1.0
    out = []
    for i, r in enumerate(rows, 1):
        out.append({"service": r["service"], "rank": i, "betweenness": round(r["score"], 2),
                    "share": round(r["score"] / top, 3), "exact": n <= BETWEENNESS_SAMPLE})
    return out[:limit]


def failure_domains(g: Graph) -> list[dict]:
    """Label propagation over CALLS: groups of services that talk mostly to each other. A fault tends to stay
    inside its domain; alerts in two domains at once point to two problems or a fault on the boundary."""
    rows = g.read("""
        CALL algo.labelPropagation({nodeLabels: ['Service'], relationshipTypes: ['CALLS']}) YIELD node, communityId
        MATCH (node)-[:OWNED_BY]->(t:Team)
        RETURN communityId AS domain, collect(node.name) AS services, collect(DISTINCT t.name) AS teams
        ORDER BY size(services) DESC""")
    return [{"domain": i + 1, "services": sorted(r["services"]), "teams": sorted(r["teams"])}
            for i, r in enumerate(rows)]


def failure_paths(g: Graph, source: str, target: str, k: int = 3) -> list[dict]:
    """algo.SPpaths: the k shortest call paths from `source` down to `target`."""
    if source == target:
        return [{"path": [source], "hops": 0}]
    rows = g.read("""
        MATCH (a:Service {name: $a}), (b:Service {name: $b})
        CALL algo.SPpaths({sourceNode: a, targetNode: b, relTypes: ['CALLS'], maxLen: $max, pathCount: $k})
        YIELD path, pathWeight
        RETURN [n IN nodes(path) | n.name] AS path, pathWeight AS hops
        ORDER BY hops""", {"a": source, "b": target, "k": max(1, min(int(k), 10)), "max": MAX_HOPS})
    return [{"path": r["path"], "hops": int(r["hops"])} for r in rows]


def alert_clusters(g: Graph, incident_id: str) -> dict:
    """WCC over the alerting part of the incident: the services alerting below the symptom (and the symptom),
    with the calls between them, are copied into a scratch graph and split into weakly connected components.
    Each component is a group of alerts joined by calls; separate components are separate problems."""
    inc = get_incident(g, incident_id)
    sym, start = inc["symptom"], inc["started"]
    area = [sym] + [d["service"] for d in dependencies(g, sym)]
    alerts = alerts_near(g, area, start)
    alerting = sorted({a["service"] for a in alerts} | {sym})
    edges = g.read("""
        MATCH (a:Service)-[:CALLS]->(b:Service) WHERE a.name IN $s AND b.name IN $s
        RETURN a.name AS a, b.name AS b""", {"s": alerting})
    scratch = Graph("scratch_" + uuid.uuid4().hex[:10], g.trace)
    try:
        scratch.write("UNWIND $s AS name CREATE (:Service {name: name})", {"s": alerting})
        if edges:
            scratch.write("""
                UNWIND $e AS e MATCH (a:Service {name: e.a}), (b:Service {name: e.b}) CREATE (a)-[:CALLS]->(b)""",
                          {"e": edges})
        rows = scratch.read("""
            CALL algo.WCC({nodeLabels: ['Service'], relationshipTypes: ['CALLS']}) YIELD node, componentId
            RETURN componentId, collect(node.name) AS services""")
    finally:
        scratch.drop()
    first = {}
    for a in alerts:
        first[a["service"]] = min(first.get(a["service"], a["at"]), a["at"])
    groups = []
    for r in rows:
        svcs = sorted(r["services"])
        alerting_svcs = [s for s in svcs if s in first]
        if not alerting_svcs:
            continue
        origin = min(alerting_svcs, key=lambda s: (first[s], s))
        groups.append({"services": svcs, "first_alert": first[origin], "first_to_alert": origin,
                       "has_symptom": sym in svcs})
    groups.sort(key=lambda x: (not x["has_symptom"], x["first_alert"]))
    return {"incident": incident_id, "symptom": sym, "groups": groups, "count": len(groups)}


def spread_tree(g: Graph, incident_id: str) -> dict:
    """How the failure most plausibly spread: `algo.MSF` over the alerting services under the symptom, each call
    between two of them weighted by how far apart their first alerts were.

    The minimum spanning forest joins every alerting service by the smallest timing gaps the call graph allows,
    so each tree is one problem (the same groups WCC finds) and its links read from the first service to alert
    outwards. It is an independent check on the causal chain: it uses timing and topology, never the judge."""
    inc = get_incident(g, incident_id)
    sym, start = inc["symptom"], inc["started"]
    area = [sym] + [d["service"] for d in dependencies(g, sym)]
    first: dict[str, int] = {}
    for a in alerts_near(g, area, start):
        first[a["service"]] = min(first.get(a["service"], a["at"]), a["at"])
    alerting = sorted(first)
    edges = g.read("""
        MATCH (a:Service)-[:CALLS]->(b:Service) WHERE a.name IN $s AND b.name IN $s AND a <> b
        RETURN a.name AS a, b.name AS b""", {"s": alerting})
    rows = [{"services": [x], "links": []} for x in alerting]   # no calls between them: each alert is its own tree
    if edges:                                                     # (MSF needs at least one edge of the type)
        scratch = Graph("scratch_" + uuid.uuid4().hex[:10], g.trace)
        try:
            scratch.write("UNWIND $s AS name CREATE (:Service {name: name})", {"s": alerting})
            scratch.write("""
                UNWIND $e AS e MATCH (a:Service {name: e.a}), (b:Service {name: e.b}) CREATE (a)-[:CALLS {gap: e.gap}]->(b)""",
                          {"e": [{**e, "gap": abs(first[e["a"]] - first[e["b"]])} for e in edges]})
            rows = scratch.read("""
                CALL algo.MSF({nodeLabels: ['Service'], relationshipTypes: ['CALLS'], weightAttribute: 'gap'})
                YIELD nodes, edges
                RETURN [n IN nodes | n.name] AS services, [e IN edges | [startNode(e).name, endNode(e).name, e.gap]] AS links""")
        finally:
            scratch.drop()
    trees = []
    for r in rows:
        svcs = sorted(r["services"])
        links = []
        for a, b, gap in r["links"]:
            early, late = (a, b) if (first[a], a) <= (first[b], b) else (b, a)
            links.append({"from": early, "to": late, "gap_s": gap})
        links.sort(key=lambda x: (first[x["to"]], x["to"]))
        origin = min(svcs, key=lambda x: (first[x], x))
        trees.append({"origin": origin, "first_alert": first[origin], "services": svcs, "links": links,
                      "has_symptom": sym in svcs, "total_gap_s": sum(x["gap_s"] for x in links)})
    trees.sort(key=lambda t: (not t["has_symptom"], t["first_alert"]))
    return {"incident": incident_id, "symptom": sym, "trees": trees, "count": len(trees)}

# --- chat ---------------------------------------------------------------------------------------------

def chat_about(g: Graph, names: list[str], around: int, before_min: int = 180, after_min: int = 60) -> list[dict]:
    """What people said in chat about these services, changes or incidents around a moment: context, never scored."""
    return g.read("""
        MATCH (m:Message)-[:MENTIONS]->(x) WHERE coalesce(x.name, x.id) IN $names AND m.at >= $lo AND m.at <= $hi
        MATCH (m)-[:IN_CHANNEL]->(c:Channel), (m)-[:POSTED_BY]->(p:Person)
        OPTIONAL MATCH (m)-[:REPLY_TO]->(parent:Message)
        RETURN DISTINCT m.id AS id, m.at AS at, '#' + c.name AS channel, p.handle AS by, p.name AS name, m.text AS text,
               parent.id AS reply_to
        ORDER BY at""", {"names": names, "lo": around - before_min * 60, "hi": around + after_min * 60})


def decision_trail(g: Graph, change_id: str) -> dict:
    """Where a change came from: who made it, the chat that led to it (messages about its service in the three hours
    before it landed, and every reply in those threads), what it shipped, what was said once it was out, and
    whether it was later reverted and by whose approval."""
    rows = g.read("""
        MATCH (c:Change {id: $id})-[:CHANGED]->(s:Service)
        OPTIONAL MATCH (p:Person)-[:MADE]->(c)
        OPTIONAL MATCH (c)-[:SHIPS]->(k:Commit)
        OPTIONAL MATCH (a:Action)-[:REVERTS]->(c)
        RETURN c.id AS id, c.kind AS kind, c.at AS at, c.summary AS summary, s.name AS service, p.handle AS by,
               p.name AS by_name, collect(DISTINCT k.message) AS commits,
               collect(DISTINCT {action: a.id, status: a.status, decided_by: a.decided_by}) AS reverts""", {"id": change_id})
    if not rows:
        raise KeyError(f"no change {change_id}")
    c = rows[0]
    before = g.read("""
        MATCH (m:Message)-[:MENTIONS]->(x) WHERE (x:Service AND x.name = $svc OR x:Change AND x.id = $id)
              AND m.at >= $lo AND m.at <= $at
        OPTIONAL MATCH (reply:Message)-[:REPLY_TO]->(m)
        WITH collect(DISTINCT m) + collect(DISTINCT reply) AS ms
        UNWIND ms AS m
        WITH DISTINCT m WHERE m IS NOT NULL
        MATCH (m)-[:IN_CHANNEL]->(ch:Channel), (m)-[:POSTED_BY]->(p:Person)
        RETURN m.id AS id, m.at AS at, '#' + ch.name AS channel, p.handle AS by, p.name AS name, m.text AS text
        ORDER BY at""", {"svc": c["service"], "id": change_id, "lo": c["at"] - 180 * 60, "at": c["at"] + 5 * 60})
    seen = {m["id"] for m in before}
    after = [m for m in chat_about(g, [change_id], c["at"], 0, 24 * 60) if m["id"] not in seen]
    people = list(dict.fromkeys(m["by"] for m in before))
    return {**c, "reverts": [r for r in c["reverts"] if r["action"]], "discussion": before, "said_after": after,
            "people_in_discussion": people}

# --- conversation memory ------------------------------------------------------------------------------

def mentions_in(g: Graph, text: str) -> list[str]:
    """Services, incidents and changes a piece of text names that the graph has, in the order they appear."""
    words = re.findall(r"[A-Za-z][\w-]*", text)
    ids = {w.upper() for w in words if re.fullmatch(r"(?i)(INC|[CDF])-\d+", w)}
    rows = g.read("""
        MATCH (x) WHERE (x:Service AND x.name IN $words) OR ((x:Incident OR x:Change) AND x.id IN $ids)
        RETURN coalesce(x.name, x.id) AS name""", {"words": sorted(set(words)), "ids": sorted(ids)})
    found = {r["name"] for r in rows}
    out = []
    for w in words:              # service names are matched as written: "Payments" the team is not payments
        name = w.upper() if w.upper() in ids else w
        if name in found and name not in out:
            out.append(name)
    return out


def record_turn(g: Graph, session_id: str, question: str, answer: str, mode: str, mentions: list[str],
                subject: str | None = None) -> dict:
    """One question and its answer, kept: (:Session)-[:HAS_TURN]->(:Turn)-[:MENTIONS]->(what it was about), each
    turn linked to the one before, so a later question (or another agent) can pick the conversation up."""
    n = g.read("MATCH (:Session {id: $s})-[:HAS_TURN]->(t:Turn) RETURN count(t) AS n", {"s": session_id})[0]["n"]
    tid = f"{session_id}-{n}"
    g.write("""
        MERGE (s:Session {id: $s}) ON CREATE SET s.started = $at
        CREATE (s)-[:HAS_TURN]->(t:Turn {id: $tid, n: $n, question: $q, answer: $a, mode: $mode, at: $at, subject: $subject})
        WITH s, t
        OPTIONAL MATCH (s)-[:HAS_TURN]->(prev:Turn {n: $n - 1})
        FOREACH (_ IN CASE WHEN prev IS NULL THEN [] ELSE [1] END | CREATE (t)-[:FOLLOWS]->(prev))
        WITH t
        UNWIND $mentions AS m
        MATCH (x) WHERE (x:Service AND x.name = m) OR ((x:Incident OR x:Change) AND x.id = m)
        CREATE (t)-[:MENTIONS]->(x)""",
            {"s": session_id, "tid": tid, "n": n, "q": question, "a": answer[:2000], "mode": mode,
             "at": int(time.time()), "mentions": mentions, "subject": subject})
    return {"session": session_id, "turn": n, "mentions": mentions, "subject": subject}


def conversation(g: Graph, session_id: str, limit: int = 20) -> list[dict]:
    """A session's turns read back from the graph, oldest first, with what each one was about."""
    rows = g.read("""
        MATCH (:Session {id: $s})-[:HAS_TURN]->(t:Turn)
        OPTIONAL MATCH (t)-[:MENTIONS]->(x)
        WITH t, collect({name: coalesce(x.name, x.id), kind: labels(x)[0]}) AS about
        RETURN t.n AS n, t.question AS question, t.answer AS answer, t.mode AS mode, t.at AS at, t.subject AS subject,
               [a IN about WHERE a.name IS NOT NULL] AS about
        ORDER BY n DESC LIMIT $limit""", {"s": session_id, "limit": limit})
    return rows[::-1]

# --- verifying a fix --------------------------------------------------------------------------------

def verify_fix(g: Graph, action_id: str) -> dict:
    """Did the approved fix work? Read only what monitoring reports: for every incident the fix covers, take the
    alerts in that incident's alert cone (the alerting services joined to its symptom through other alerting
    services) and check each one cleared after the fix. All cleared: verified. Any still firing: the fix did
    not work, so the incident goes back to open and the action is marked as not verified."""
    act = g.read("""
        MATCH (a:Action {id: $id})
        RETURN a.status AS status, a.decided_at AS decided_at, a.kind AS kind, a.predicted_clear AS predicted,
               a.preview AS preview""", {"id": action_id})
    if not act:
        raise KeyError(f"no action {action_id}")
    if act[0]["status"] != "executed":
        raise ValueError(f"{action_id} is {act[0]['status']}, not executed")
    fixed_at = act[0]["decided_at"]
    # what the fix was proved to do on a copy of the graph before approval, if it was
    prediction = json.loads(act[0]["preview"]) if act[0]["preview"] else None
    predicted = set(act[0]["predicted"] or [])
    leaves = {x["alert"] for p in (prediction or {}).get("incidents", []) for x in p["leaves"]}
    covers = [r["id"] for r in g.read("MATCH (:Action {id: $id})-[:FOR]->(i:Incident) RETURN i.id AS id ORDER BY id",
                                      {"id": action_id})]
    results = []
    for inc_id in covers:
        inc = get_incident(g, inc_id)
        sym, start = inc["symptom"], inc["started"]
        area = [sym] + [d["service"] for d in dependencies(g, sym)]
        alerts = [a for a in alerts_near(g, area, start) if a["at"] <= fixed_at]
        cone = _alert_cone(g, sym, set(area), alerts)
        watched = [a for a in alerts if a["service"] in cone]
        cleared = sorted({a["service"] for a in watched if a["cleared_at"] is not None and a["cleared_at"] >= fixed_at})
        firing = sorted({a["service"] for a in watched if a["cleared_at"] is None})
        all_clear = bool(watched) and not firing
        held = False
        if prediction is not None:
            # the prediction holds when every alert it said would clear did, and nothing it didn't expect is left
            mine = [a for a in watched if a["id"] in predicted]
            held = bool(mine) and all(a["cleared_at"] is not None and a["cleared_at"] >= fixed_at for a in mine) \
                and all(a["id"] in leaves for a in watched if a["cleared_at"] is None)
        # Live monitoring resolves alerts one at a time. While everything still firing is what the fix was proved to
        # clear, it is recovering, not failed: one resolved alert out of two must not reopen the incident.
        still = [a for a in watched if a["cleared_at"] is None]
        live = g.read("MATCH (i:Incident {id: $id}) RETURN i.source AS s", {"id": inc_id})[0]["s"] == "alertmanager"
        recovering = (live and prediction is not None and bool(still)
                      and all(a["id"] in predicted for a in still))
        # a fix works if everything cleared (whatever was predicted), or if exactly what was predicted happened
        verdict = ("verified" if all_clear or held else "recovering" if recovering else
                   "not verified" if firing else "nothing to check")
        results.append({"incident": inc_id, "verdict": verdict, "cleared": cleared, "still_firing": firing,
                        "as_predicted": held})
    ok = bool(results) and all(r["verdict"] == "verified" for r in results)
    waiting = not ok and bool(results) and all(r["verdict"] in ("verified", "recovering") for r in results)
    matched = bool(results) and all(r["as_predicted"] for r in results)
    lead = ("As predicted on the graph copy. " if prediction and matched else
            "Recovering as predicted on the graph copy. " if waiting else
            "Not what the graph copy predicted. " if prediction else "")
    summary = lead + "; ".join(
        f"{r['incident']}: " + ("all alerts cleared (" + ", ".join(r["cleared"]) + ")" if r["verdict"] == "verified"
                                else ("cleared " + ", ".join(r["cleared"]) + "; " if r["cleared"] else "")
                                + "still firing " + ", ".join(r["still_firing"]) + ", which the fix was proved to clear"
                                if r["verdict"] == "recovering"
                                else "still firing: " + ", ".join(r["still_firing"]) if r["still_firing"]
                                else "no alerts to check")
        for r in results)
    g.write("MATCH (a:Action {id: $id}) SET a.verified = $ok, a.verification = $summary",
            {"id": action_id, "ok": None if waiting else ok, "summary": summary})
    if waiting:
        return {"action": action_id, "verified": None, "summary": summary, "incidents": results,
                "predicted": sorted(predicted)}
    for r in results:
        if r["verdict"] == "verified":
            g.write("MATCH (i:Incident {id: $id}) WHERE i.status IN ['open', 'mitigated'] SET i.status = 'mitigated'",
                    {"id": r["incident"]})
        elif r["verdict"] == "not verified":
            g.write("MATCH (i:Incident {id: $id}) WHERE i.status = 'mitigated' SET i.status = 'open'", {"id": r["incident"]})
    return {"action": action_id, "verified": ok, "summary": summary, "incidents": results,
            "predicted": sorted(predicted) if prediction else None}


# --- the fix as a change request, and checking it landed ---------------------------------------------------

def change_request(g: Graph, action_id: str) -> dict | None:
    """The approved fix written as the change a team would merge: a branch, the file it touches, the diff and a
    description citing the incident, the gate and the proof. (:ChangeRequest)-[:FOR]->(:Action). Paging an owner
    is not a code change, so it has none. Opened in the simulated world only: nothing outside the graph is touched."""
    rows = g.read("""
        MATCH (a:Action {id: $id})-[:TARGETS]->(s)
        OPTIONAL MATCH (a)-[:REVERTS]->(c:Change)
        OPTIONAL MATCH (a)-[:FOR]->(i:Incident)
        RETURN a.kind AS kind, a.summary AS summary, a.preview_verdict AS proof, s.name AS svc, c.id AS cid,
               c.version AS version, c.key AS key, c.old AS old, c.new AS new, c.at AS at, collect(i.id) AS incidents""",
                  {"id": action_id})
    if not rows or rows[0]["kind"] == "page_owner" or not rows[0]["cid"]:
        return None
    r = rows[0]
    svc = r["svc"]
    if r["kind"] == "rollback":
        prev = g.read("""
            MATCH (c:Change {kind: 'deploy'})-[:CHANGED]->(:Service {name: $svc})
            WHERE c.at < $at AND c.version IS NOT NULL RETURN c.version AS v ORDER BY c.at DESC LIMIT 1""",
                      {"svc": svc, "at": r["at"]})
        key, frm, to = "image", f"{svc}:{r['version']}", f"{svc}:{prev[0]['v'] if prev else 'previous'}"
        path = f"deploy/{svc}.yaml"
    elif r["kind"] == "revert_config":
        key, frm, to, path = r["key"] or "config", str(r["new"]), str(r["old"]), f"config/{svc}.yaml"
    else:
        key, frm, to, path = r["key"] or "flag", "true", "false", f"flags/{svc}.yaml"
    cr = {"id": "CR-" + action_id.split("-", 1)[1], "branch": f"hypocenter/{action_id.lower()}", "path": path,
          "key": key, "from": frm, "to": to, "title": r["summary"],
          "diff": f"--- a/{path}\n+++ b/{path}\n-  {key}: {frm}\n+  {key}: {to}",
          "body": f"Reverts {r['cid']} for {', '.join(sorted(r['incidents']))}. Proved on a GRAPH.COPY before approval "
                  f"({r['proof'] or 'no proof'}). Opened by Hypocenter after a person approved {action_id}."}
    g.write("""
        MATCH (a:Action {id: $id})
        CREATE (cr:ChangeRequest {id: $cr.id, branch: $cr.branch, path: $cr.path, key: $cr.key, from: $cr.from,
                                  to: $cr.to, title: $cr.title, diff: $cr.diff, body: $cr.body, status: 'opened',
                                  service: $svc, at: a.decided_at})-[:FOR]->(a)""", {"id": action_id, "cr": cr, "svc": svc})
    return cr


def _flag_in_flagsmith(g: Graph, service: str, key: str) -> bool:
    """Is this flag one Flagsmith reports on (a linked tenant, and its changes came from Flagsmith)?"""
    from . import flagsmith
    return flagsmith.linked(g.tenant) and bool(g.read(
        "MATCH (c:Change {kind: 'flag', key: $key, source: 'flagsmith'})-[:CHANGED]->(:Service {name: $svc}) RETURN c.id LIMIT 1",
        {"key": key, "svc": service}))


def verify_applied(g: Graph, action_id: str) -> dict:
    """The second channel. Alerts clearing says whether the fix worked; this says whether it landed at all: the
    deployer's own report of what is running on the service, compared with what the change request asked for.
    APPLIED (the report matches), NOT_APPLIED (it reports something else), UNKNOWN (no report since approval).
    A fix can be APPLIED and still not work: that is a wrong fix, not a failed deploy."""
    rows = g.read("""
        MATCH (cr:ChangeRequest)-[:FOR]->(a:Action {id: $id})
        OPTIONAL MATCH (r:Rollout {service: cr.service, key: cr.key}) WHERE r.at >= a.decided_at
        WITH cr, r ORDER BY r.at DESC
        RETURN cr.id AS cr, cr.service AS service, cr.key AS key, cr.to AS want, collect(r)[0] AS report""", {"id": action_id})
    who = "Flagsmith" if rows and rows[0]["report"] is not None and rows[0]["report"].properties.get("source") == "flagsmith" else "the deployer"
    if rows and rows[0]["report"] is None and str(rows[0]["key"] or "") and _flag_in_flagsmith(g, rows[0]["service"], rows[0]["key"]):
        who = "Flagsmith"
    if not rows:
        return {"action": action_id, "state": "UNKNOWN", "detail": "no change request: nothing was deployed"}
    r = rows[0]
    rep = r["report"]
    got = rep.properties.get("value") if rep is not None and hasattr(rep, "properties") else None
    state = "UNKNOWN" if rep is None else "APPLIED" if got == r["want"] else "NOT_APPLIED"
    detail = {"APPLIED": f"{who} reports {r['service']} {r['key']} = {got}, as {r['cr']} asked",
              "NOT_APPLIED": f"{who} reports {r['service']} {r['key']} = {got}, not {r['want']}",
              "UNKNOWN": f"no report from {who} on {r['service']} {r['key']} since approval"}[state]
    g.write("MATCH (a:Action {id: $id}) SET a.applied = $state, a.applied_detail = $detail",
            {"id": action_id, "state": state, "detail": detail})
    g.write("MATCH (cr:ChangeRequest {id: $cr}) SET cr.status = $s", {"cr": r["cr"], "s": state.lower()})
    return {"action": action_id, "state": state, "detail": detail, "change_request": r["cr"]}


# --- who knows a service ---------------------------------------------------------------------------

def experts(g: Graph, service: str, limit: int = 5) -> list[dict]:
    """Who actually knows this service, from what they did rather than the org chart: fixes they approved for
    incidents whose root cause was on it (3 points each), changes they made to it (1 each), plus a point for
    being in the owning team. Each person comes with the evidence behind their score."""
    if not g.read("MATCH (s:Service {name: $svc}) RETURN s.name AS s", {"svc": service}):
        raise KeyError(f"no service {service}")
    fixes = g.read("""
        MATCH (p:Person)-[:APPROVED]->(a:Action)<-[:RESOLVED_BY]-(i:Incident)-[:ROOT_CAUSE]->(:Change)-[:CHANGED]->(:Service {name: $svc})
        RETURN p.handle AS handle, collect(DISTINCT i.id) AS incidents""", {"svc": service})
    made = g.read("""
        MATCH (p:Person)-[:MADE]->(c:Change)-[:CHANGED]->(:Service {name: $svc})
        RETURN p.handle AS handle, collect(DISTINCT c.id) AS changes""", {"svc": service})
    team = g.read("""
        MATCH (:Service {name: $svc})-[:OWNED_BY]->(:Team)<-[:MEMBER_OF]-(p:Person)
        RETURN p.handle AS handle, p.on_call AS on_call""", {"svc": service})
    commits = g.read("""
        MATCH (p:Person)-[c:COMMITTED]->(:Service {name: $svc})
        RETURN p.handle AS handle, c.count AS n, c.last AS last""", {"svc": service})
    names = {r["h"]: r["n"] for r in g.read("MATCH (p:Person) RETURN p.handle AS h, p.name AS n")}
    people: dict[str, dict] = {}

    def person(h):
        return people.setdefault(h, {"handle": h, "name": names.get(h, h), "score": 0, "fixed": [], "changed": [],
                                     "owner_team": False, "on_call": False, "commits": 0, "last_commit": None})
    for r in fixes:
        p = person(r["handle"]); p["fixed"] = sorted(r["incidents"]); p["score"] += 3 * len(r["incidents"])
    for r in made:
        p = person(r["handle"]); p["changed"] = sorted(r["changes"]); p["score"] += len(r["changes"])
    for r in team:
        p = person(r["handle"]); p["owner_team"] = True; p["on_call"] = bool(r["on_call"]); p["score"] += 1
    for r in commits:   # commits to the service's code: a point per 3, at most 4, so history counts but can't swamp
        p = person(r["handle"]); p["commits"] = r["n"]; p["last_commit"] = r["last"]; p["score"] += min(4, 1 + r["n"] // 3)
    return sorted(people.values(), key=lambda p: (-p["score"], p["handle"]))[:limit]


# --- full-text memory search -------------------------------------------------------------------------

def search_memory(g: Graph, query: str, limit: int = 8) -> list[dict]:
    """Full-text search (FalkorDB's full-text indexes) over past lessons, changes, alerts, incident titles and chat.
    Any of the words may match; results come with what they belong to."""
    words = [w for w in re.findall(r"[A-Za-z0-9_]+", query) if len(w) > 2][:12]
    if not words:
        return []
    q = "|".join(words)
    rows = []
    for label, prop, back in [
        ("Lesson", "text", "MATCH (i:Incident)-[:TAUGHT]->(node) RETURN 'lesson' AS kind, i.id AS ref, node.text AS text, score"),
        ("Change", "summary", "OPTIONAL MATCH (node)-[:CHANGED]->(s:Service) RETURN 'change' AS kind, node.id AS ref, node.summary AS text, score, s.name AS service"),
        ("Alert", "signal", "OPTIONAL MATCH (node)-[:FIRED_ON]->(s:Service) RETURN 'alert' AS kind, node.id AS ref, node.signal AS text, score, s.name AS service"),
        ("Incident", "title", "RETURN 'incident' AS kind, node.id AS ref, node.title AS text, score"),
        ("Message", "text", "MATCH (node)-[:IN_CHANNEL]->(c:Channel) OPTIONAL MATCH (node)-[:POSTED_BY]->(p:Person) "
                            "RETURN 'chat' AS kind, '#' + c.name AS ref, node.text AS text, score, p.handle AS by"),
    ]:
        rows += g.read(f"""
            CALL db.idx.fulltext.queryNodes('{label}', $q) YIELD node, score
            WITH node, score
            {back}""", {"q": q})
    rows.sort(key=lambda r: -r["score"])
    return [{**r, "score": round(r["score"], 3)} for r in rows[:limit]]


# --- matching past incidents by shape ----------------------------------------------------------------

_KINDS = ["deploy", "config", "flag", "infra", "external"]
_SVC_KINDS = ["service", "datastore", "external"]


def _signature(kind: str, svc_kind: str, hops: int, sym_tier: int, sym_exposed: bool, cause_tier: int,
               risk: str | None) -> list[float]:
    """A fixed 18-number description of what an incident looked like: the kind of cause, what kind of thing
    broke, how far below the symptom, how important the symptom and the broken service are, how risky the
    change was. Two incidents with the same story have nearly the same vector, whatever the service names."""
    v = [0.0] * 18
    v[_KINDS.index(kind) if kind in _KINDS else 3] = 1.0
    v[5 + (_SVC_KINDS.index(svc_kind) if svc_kind in _SVC_KINDS else 0)] = 1.0
    v[8 + min(max(hops, 0), 3)] = 1.0
    v[12 + min(max(sym_tier, 1), 3) - 1] = 1.0
    v[15] = 1.0 if sym_exposed else 0.0
    v[16] = 1.0 if cause_tier == 1 else 0.0
    v[17] = {"high": 1.0, "medium": 0.5, "low": 0.2}.get(risk or "", 1.0 if kind in ("infra", "external") else 0.5)
    return v


def _service_info(g: Graph, names: list[str]) -> dict[str, dict]:
    return {r["name"]: r for r in g.read("""
        MATCH (s:Service) WHERE s.name IN $n
        RETURN s.name AS name, s.kind AS kind, s.tier AS tier, s.internet_exposed AS exposed""", {"n": names})}


def incident_signature(g: Graph, incident_id: str) -> list[float] | None:
    """The signature of a resolved incident, from its symptom and its recorded root cause."""
    rows = g.read("""
        MATCH (i:Incident {id: $id})-[:SYMPTOM_ON]->(sym:Service), (i)-[:ROOT_CAUSE]->(c:Change)-[:CHANGED]->(cs:Service)
        RETURN sym.name AS sym, cs.name AS cause, c.kind AS kind, c.risk AS risk LIMIT 1""", {"id": incident_id})
    if not rows:
        return None
    r = rows[0]
    info = _service_info(g, [r["sym"], r["cause"]])
    path = paths_between(g, r["sym"], r["cause"])
    hops = len(path[0]) - 1 if path else 3
    s, c = info.get(r["sym"], {}), info.get(r["cause"], {})
    return _signature(r["kind"], c.get("kind"), hops, s.get("tier") or 2, bool(s.get("exposed")), c.get("tier") or 2, r["risk"])


def store_signature(g: Graph, incident_id: str) -> bool:
    sig = incident_signature(g, incident_id)
    if sig is None:
        return False
    g.write("MATCH (i:Incident {id: $id}) SET i.signature = vecf32($v)", {"id": incident_id, "v": sig})
    return True


def similar_by_shape(g: Graph, signature: list[float], k: int = 4, exclude: str | None = None) -> list[dict]:
    """Resolved incidents whose story looks like this one (FalkorDB vector index, cosine), most similar first."""
    rows = g.read("""
        CALL db.idx.vector.queryNodes('Incident', 'signature', $k, vecf32($v)) YIELD node, score
        WHERE node.status = 'resolved' AND ($ex IS NULL OR node.id <> $ex)
        OPTIONAL MATCH (node)-[:ROOT_CAUSE]->(c:Change)-[:CHANGED]->(s:Service)
        OPTIONAL MATCH (node)-[:TAUGHT]->(l:Lesson)
        RETURN node.id AS incident, node.title AS title, 1 - score AS similarity, c.kind AS cause_kind,
               s.name AS cause_service, collect(l.text)[0] AS lesson
        ORDER BY similarity DESC""", {"k": k + 1, "v": signature, "ex": exclude})
    return [{**r, "similarity": round(r["similarity"], 3)} for r in rows[:k]]


def suspect_signature(g: Graph, incident: dict, suspect: dict) -> list[float]:
    info = _service_info(g, [incident["symptom"], suspect["service"]])
    s, c = info.get(incident["symptom"], {}), info.get(suspect["service"], {})
    kind = suspect["change"]["kind"] if suspect["change"] else "infra"
    risk = suspect["change"]["risk"] if suspect["change"] else None
    return _signature(kind, c.get("kind"), suspect["hops"], s.get("tier") or 2, bool(s.get("exposed")),
                      c.get("tier") or 2, risk)


def shape_matches(g: Graph, incident_id: str, k: int = 4) -> dict:
    """Past incidents shaped like this one's leading suspect (vector index over incident signatures)."""
    r = rank_suspects(g, incident_id)
    if not r["suspects"]:
        return {"incident": incident_id, "leader": None, "matches": []}
    lead = r["suspects"][0]
    return {"incident": incident_id, "leader": _label(lead),
            "matches": similar_by_shape(g, suspect_signature(g, r["incident"], lead), k=k, exclude=incident_id)}


# --- blast radius, per affected service ----------------------------------------------------------------

SLO_WINDOW_DAYS = 30


def journeys_hit(g: Graph, services: list[str], started: int | None = None, until: int | None = None) -> list[dict]:
    """The user journeys that need any of `services`, busiest first; for a journey with an SLO, how much of its
    30-day error budget this incident has used so far (minutes the journey was failing over the minutes it may)."""
    rows = g.read("""
        MATCH (j:Journey)-[:USES]->(s:Service) WHERE s.name IN $svcs
        WITH j, collect(DISTINCT s.name) AS hit
        MATCH (j)-[:USES]->(all:Service)
        RETURN j.name AS journey, j.slo AS slo, j.rps AS rps, j.source AS source, hit, count(DISTINCT all) AS uses
        ORDER BY j.rps DESC""", {"svcs": services})
    for r in rows:
        r["hit"] = sorted(r["hit"])
        if r["slo"] and started:
            budget = (1 - r["slo"]) * SLO_WINDOW_DAYS * 24 * 60
            burned = max(0.0, ((until or now()) - started) / 60)
            r["budget_min"] = round(budget, 1)
            r["burned_min"] = round(burned, 1)
            r["burned_share"] = round(burned / budget, 3) if budget else None
    return rows


def on_call_at(g: Graph, team: str, at: int) -> dict | None:
    """Who was on call for a team at a given time, from the shift graph (not who is on call now)."""
    rows = g.read("""
        MATCH (p:Person)-[:ON_SHIFT]->(s:OnCallShift)-[:COVERS]->(t:Team {name: $team})
        WHERE s.from <= $at AND $at < s.to
        RETURN p.handle AS handle, p.name AS name, s.from AS from, s.to AS to ORDER BY s.from DESC LIMIT 1""",
                  {"team": team, "at": at})
    return rows[0] if rows else None


def _cause_services(g: Graph, incident: dict) -> list[str]:
    """Where an incident's failure was: the root cause it was closed with, or for an open one the judge's
    current leader (a shared host stands for the services it runs)."""
    if incident["status"] == "resolved":
        rows = g.read("""MATCH (:Incident {id: $id})-[:ROOT_CAUSE]->(:Change)-[:CHANGED]->(s:Service)
                         RETURN s.name AS s""", {"id": incident["id"]})
        return [r["s"] for r in rows]
    sus = rank_suspects(g, incident["id"], limit=1)["suspects"]
    if not sus:
        return []
    return sus[0]["host"]["services"] if sus[0]["type"] == "host" else [sus[0]["service"]]


def slo_status(g: Graph) -> list[dict]:
    """Each journey with an SLO, its 30-day error budget, and what the incidents that broke it used. An incident
    counts against a journey when the journey needs the service the failure was in (not merely the service
    where it was noticed), for as long as it lasted: an upper bound, since not every request failed."""
    journeys = g.read("""
        MATCH (j:Journey)-[:USES]->(s:Service) WHERE j.slo IS NOT NULL
        RETURN j.name AS journey, j.slo AS slo, j.rps AS rps, collect(s.name) AS uses ORDER BY j.rps DESC""")
    if not journeys:
        return []
    since = now() - SLO_WINDOW_DAYS * 86400
    incs = g.read("""MATCH (i:Incident) WHERE i.started >= $since
                     RETURN i.id AS id, i.status AS status, i.started AS started, i.resolved AS resolved""", {"since": since})
    causes = {i["id"]: set(_cause_services(g, i)) for i in incs}
    out = []
    for j in journeys:
        hit = [i for i in incs if causes[i["id"]] & set(j["uses"])]
        budget = (1 - j["slo"]) * SLO_WINDOW_DAYS * 24 * 60
        used = sum(((i["resolved"] or now()) - i["started"]) / 60 for i in hit)
        out.append({"journey": j["journey"], "slo": j["slo"], "rps": j["rps"], "budget_min": round(budget, 1),
                    "used_min": round(used, 1), "remaining_share": round(max(0.0, 1 - used / budget), 3),
                    "incidents": [{"id": i["id"], "status": i["status"]} for i in sorted(hit, key=lambda x: x["started"])]})
    return out


def impact(g: Graph, service: str, incident_id: str | None = None, limit: int = 6) -> dict:
    """Who a failure of `service` reaches, one block per affected caller: the call path that carries the failure
    up to it, whether it faces the internet, who owns it and who is on call, and whether it is alerting now."""
    rows = g.read(f"""
        MATCH p = (u:Service)-[:CALLS*1..{MAX_HOPS}]->(s:Service {{name: $svc}})
        WITH u, p ORDER BY length(p)
        WITH u, collect(p)[0] AS p
        MATCH (u)-[:OWNED_BY]->(t:Team)
        OPTIONAL MATCH (oc:Person {{on_call: true}})-[:MEMBER_OF]->(t)
        RETURN u.name AS service, length(p) AS hops, [n IN nodes(p) | n.name] AS path,
               u.internet_exposed AS exposed, u.tier AS tier, t.name AS team, collect(DISTINCT oc.name)[0] AS on_call,
               size([(x:Service)-[:CALLS]->(u) | x]) AS callers
        ORDER BY exposed DESC, hops""", {"svc": service})
    alerting = set()
    started = resolved = None
    if incident_id:
        inc = get_incident(g, incident_id)
        started = inc["started"]
        resolved = (g.read("MATCH (i:Incident {id: $id}) RETURN i.resolved AS r", {"id": incident_id}) or [{}])[0].get("r")
        alerting = {a["service"] for a in alerts_near(g, [r["service"] for r in rows], inc["started"])}
        for r in rows:
            then = on_call_at(g, r["team"], started)
            r["on_call_then"] = then["name"] if then else None
    blocks = [{**r, "path": list(reversed(r["path"])), "alerting": r["service"] in alerting} for r in rows]
    return {"service": service, "affected": len(rows), "exposed": sum(1 for r in rows if r["exposed"]),
            "blocks": blocks[:limit], "journeys": journeys_hit(g, [service], started, resolved)}


def company(g: Graph) -> dict:
    """The organisation as the graph sees it: teams, what they own, who is on call, who knows what, and the
    services everything depends on."""
    teams = g.read("""
        MATCH (t:Team)
        OPTIONAL MATCH (s:Service)-[:OWNED_BY]->(t)
        OPTIONAL MATCH (p:Person)-[:MEMBER_OF]->(t)
        RETURN t.name AS team, collect(DISTINCT s.name) AS services,
               collect(DISTINCT CASE WHEN p.on_call THEN p.name END) AS on_call, count(DISTINCT p) AS people
        ORDER BY size(services) DESC""")
    for t in teams:
        t["services"] = sorted(t["services"])
        t["on_call"] = [x for x in t["on_call"] if x]
    return {"teams": teams, "chokepoints": single_points_of_failure(g, 6), "domains": failure_domains(g),
            "critical": critical_services(g, 6), "delivery": delivery_metrics(g), "slo": slo_status(g)}


def timeline(g: Graph, incident_id: str) -> dict:
    """Every alert and change in the incident's window, across all services, in time order. Alerts from real
    telemetry (the Boutique tenant) carry the z-score trace of the metric that fired."""
    inc = get_incident(g, incident_id)
    alerts = g.read("""
        MATCH (a:Alert)-[:FIRED_ON]->(s:Service)
        WHERE a.at >= $from AND a.at <= $to
        RETURN a.id AS id, s.name AS service, a.at AS at, a.signal AS signal, a.z AS z, a.series AS series,
               a.offset AS offset, a.cleared_at AS cleared_at
        ORDER BY a.at""", {"from": inc["started"] - WINDOW_MIN * 60, "to": inc["started"] + 30 * 60})
    changes = all_changes_near(g, inc["started"])
    return {"incident": incident_id, "started": inc["started"], "alerts": alerts, "changes": changes}


def endpoints(g: Graph, service: str, limit: int = 12) -> list[dict]:
    """The operations a service serves (from the traces), busiest first, each with what it calls downstream."""
    return g.read("""
        MATCH (:Service {name: $svc})-[:EXPOSES]->(o:Operation)
        OPTIONAL MATCH (o)-[c:CALLS]->(d:Operation)
        WITH o, c, d ORDER BY c.rps DESC
        RETURN o.id AS id, o.name AS op, o.rps AS rps, o.p50_ms AS p50_ms, o.p99_ms AS p99_ms, o.err AS err,
               collect(CASE WHEN d IS NULL THEN NULL ELSE {service: d.service, op: d.name, rps: c.rps, p99_ms: c.p99_ms} END)[..6] AS calls
        ORDER BY o.rps DESC LIMIT $n""", {"svc": service, "n": limit})


_WORD = re.compile(r"[a-z][a-z0-9]{3,}")
COMMON = {"with", "from", "into", "that", "this", "your", "when", "test", "tests", "docs", "bump", "main"}


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in COMMON}


def commits_in(g: Graph, change_id: str, incident_id: str | None = None) -> dict:
    """Which commit inside a deploy most likely did it. Each commit the deploy shipped is ranked by how much
    request-path code it changed (docs, tests and dependency files don't count), and by how many words it
    shares with what the incident shows (the deploy's own summary, the alerts, new error logs). A heuristic,
    and labelled as one: it orders the review, it doesn't convict."""
    rows = g.read("""
        MATCH (ch:Change {id: $id})-[:SHIPS]->(c:Commit)
        RETURN c.sha AS sha, c.message AS message, c.files AS files, c.additions AS additions,
               c.deletions AS deletions, c.code_lines AS code_lines, c.author AS author, c.at AS at,
               ch.summary AS summary ORDER BY c.at""", {"id": change_id})
    if not rows:
        return {"change": change_id, "commits": [], "best": None}
    context = _words(rows[0]["summary"])
    if incident_id:
        inc = get_incident(g, incident_id)
        sym = inc["symptom"]
        area = [sym] + [d["service"] for d in dependencies(g, sym)]
        for a in alerts_near(g, area, inc["started"]):
            context |= _words(a["signal"])
        for lp in g.read("MATCH (l:LogPattern)-[:SEEN_IN]->(:Incident {id: $i}) RETURN l.template AS t", {"i": incident_id}):
            context |= _words(lp["t"])
    top_code = max((r["code_lines"] or 0) for r in rows) or 1
    for r in rows:
        words = _words(r["message"] + " " + " ".join(r["files"] or []))
        r["shared_words"] = sorted(words & context)
        r["code_share"] = round((r["code_lines"] or 0) / top_code, 3)
        r["overlap"] = round(len(words & context) / max(1, min(len(words), len(context))), 3)
        r["suspicion"] = round(0.6 * r["code_share"] + 0.4 * r["overlap"], 3)
        del r["summary"]
    rows.sort(key=lambda r: (-r["suspicion"], r["at"]))
    return {"change": change_id, "commits": rows, "best": rows[0]}


def delivery_metrics(g: Graph, days: int = 14, history_days: int = 90) -> list[dict]:
    """Delivery metrics per team, all from the graph: deploys per week (last `days`), change failure rate (of the
    deploys in the last `history_days`, those a resolved incident names as its root cause), time to restore
    (resolved incidents on the team's services, same window) and lead time (first commit to deploy, where
    commits are in the graph)."""
    since, long_since = now() - days * 86400, now() - history_days * 86400
    rows = g.read("""
        MATCH (t:Team)<-[:OWNED_BY]-(s:Service)
        OPTIONAL MATCH (d:Change {kind: 'deploy'})-[:CHANGED]->(s) WHERE d.at >= $long
        WITH t, collect(DISTINCT d) AS all_deploys
        WITH t, all_deploys, [d IN all_deploys WHERE d.at >= $since] AS deploys
        OPTIONAL MATCH (i:Incident {status: 'resolved'})-[:ROOT_CAUSE]->(bad:Change {kind: 'deploy'}) WHERE bad IN all_deploys
        WITH t, deploys, size(all_deploys) AS n_long, count(DISTINCT bad) AS failed
        OPTIONAL MATCH (r:Incident {status: 'resolved'})-[:ROOT_CAUSE]->(:Change)-[:CHANGED]->(:Service)-[:OWNED_BY]->(t)
        WHERE r.started >= $long
        WITH t, deploys, n_long, failed, collect(DISTINCT r) AS restored
        UNWIND (CASE WHEN size(deploys) = 0 THEN [null] ELSE deploys END) AS d
        OPTIONAL MATCH (d)-[:SHIPS]->(c:Commit)
        WITH t, deploys, n_long, failed, restored, d, min(c.at) AS first_commit
        WITH t, size(deploys) AS n, n_long, failed, restored,
             avg(CASE WHEN first_commit IS NULL THEN null ELSE d.at - first_commit END) AS lead_s
        RETURN t.name AS team, n AS deploys, n_long AS deploys_90d, failed,
               [x IN restored | x.resolved - x.started] AS restore_s, lead_s
        ORDER BY team""", {"since": since, "long": long_since})
    out = []
    for r in rows:
        rs = [x for x in r.pop("restore_s") if x is not None]
        out.append({**r, "per_week": round(r["deploys"] * 7 / days, 1),
                    "change_failure_rate": round(r["failed"] / r["deploys_90d"], 3) if r["deploys_90d"] else None,
                    "restore_min": round(sum(rs) / len(rs) / 60, 1) if rs else None,
                    "lead_min": round(r.pop("lead_s") / 60, 1) if r.get("lead_s") is not None else None})
    return out


def releases(g: Graph, service: str, limit: int = 6) -> list[dict]:
    """The releases that changed this service, newest first: how many files and lines, and the commits whose
    messages name it."""
    return g.read("""
        MATCH (v:Version)-[c:CHANGED]->(:Service {name: $svc})
        OPTIONAL MATCH (v)-[:INCLUDES]->(m:Commit)-[:MENTIONS]->(:Service {name: $svc})
        WITH v, c, [x IN collect(m {.sha, .message, .author, .bot}) WHERE x.sha IS NOT NULL][..4] AS commits
        RETURN v.tag AS tag, v.at AS at, c.files AS files, c.code_files AS code_files, c.additions AS additions,
               c.deletions AS deletions, commits
        ORDER BY v.at DESC LIMIT $n""", {"svc": service, "n": limit})


def runtime(g: Graph, service: str) -> dict | None:
    """How a service runs: its Deployment (replicas, CPU and memory requests and limits, probe), the image it
    runs, the config it reads, and where its pods are scheduled, from the manifests (or the synthetic cluster)."""
    rows = g.read("""
        MATCH (:Service {name: $svc})-[:DEPLOYED_AS]->(d:Deployment)
        OPTIONAL MATCH (d)-[:RUNS_IMAGE]->(i:Image)
        OPTIONAL MATCH (d)-[r:READS]->(k:ConfigKey)
        WITH d, i, collect(DISTINCT {key: k.name, value: r.value}) AS keys
        OPTIONAL MATCH (d)-[:USES_CONFIG]->(cm:ConfigMap)
        OPTIONAL MATCH (d)-[:USES_SECRET]->(sec:Secret)
        WITH d, i, keys, collect(DISTINCT cm.name) AS config_maps, collect(DISTINCT sec.name) AS secrets
        OPTIONAL MATCH (d)-[:HAS_POD]->(p:Pod)-[:ON_NODE]->(n:Node)
        RETURN d.name AS deployment, d.replicas AS replicas, d.cpu_request AS cpu_request, d.cpu_limit AS cpu_limit,
               d.mem_request_mi AS mem_request_mi, d.mem_limit_mi AS mem_limit_mi, d.probe AS probe, d.source AS source,
               i.id AS image, [x IN keys WHERE x.key IS NOT NULL] AS config, config_maps, secrets,
               collect(DISTINCT {pod: p.name, node: n.name, zone: n.zone}) AS pods""", {"svc": service})
    if not rows:
        return None
    r = rows[0]
    r["pods"] = [x for x in r["pods"] if x["pod"]]
    if r["pods"]:
        nodes = sorted({x["node"] for x in r["pods"]})
        r["neighbours"] = g.read("""
            MATCH (n:Node)<-[:ON_NODE]-(:Pod)<-[:HAS_POD]-(:Deployment)<-[:DEPLOYED_AS]-(s:Service)
            WHERE n.name IN $nodes AND s.name <> $svc
            RETURN n.name AS node, collect(DISTINCT s.name) AS services ORDER BY node""", {"nodes": nodes, "svc": service})
    return r


def log_patterns(g: Graph, service: str, limit: int = 8) -> list[dict]:
    """Error log patterns this service printed during incidents, the ones seen in the most incidents first."""
    return g.read("""
        MATCH (l:LogPattern)-[:LOGGED_BY]->(:Service {name: $svc}), (l)-[s:SEEN_IN]->(i:Incident)
        WITH l.template AS template, max(l.example) AS example, count(DISTINCT i) AS incidents, sum(s.count) AS lines,
             collect(DISTINCT i.id)[..5] AS ids, max(CASE WHEN l.new THEN 1 ELSE 0 END) AS new
        RETURN template, example, incidents, lines, ids, new = 1 AS new
        ORDER BY incidents DESC, lines DESC LIMIT $n""", {"svc": service, "n": limit})


def service_card(g: Graph, service: str) -> dict:
    """Everything the graph knows about one service: owners and on-call, who actually knows it, what it calls
    and who calls it, recent changes, past incidents rooted in it, runbooks, and where it sits in the
    PageRank, betweenness and community structure."""
    own = who_owns(g, service)
    br = blast_radius(g, service)
    chokes = {r["service"]: r for r in single_points_of_failure(g, 100)}
    domain = next((d for d in failure_domains(g) if service in d.get("services", [])), None)
    recent = g.read("""
        MATCH (c:Change)-[:CHANGED]->(:Service {name: $svc})
        WHERE c.kind IN ['deploy', 'config', 'flag']
        OPTIONAL MATCH (p:Person)-[:MADE]->(c)
        RETURN c.id AS id, c.kind AS kind, c.at AS at, c.summary AS summary, c.risk AS risk, p.name AS author
        ORDER BY c.at DESC LIMIT 6""", {"svc": service})
    open_ = g.read("""
        MATCH (a:Alert)-[:FIRED_ON]->(:Service {name: $svc})
        WHERE a.cleared_at IS NULL AND a.at >= $since
        RETURN count(a) AS n""", {"svc": service, "since": now() - 2 * HOUR_S})[0]["n"]
    return {
        "service": service, "team": own["team"], "people": own["people"], "on_call": own["on_call"],
        "experts": experts(g, service), "callers": br["callers"], "exposed_via": br["exposed_entry_points"],
        "calls": dependencies(g, service, 1), "pagerank": br["pagerank"], "rank": br["criticality_rank"],
        "betweenness": chokes.get(service), "domain": domain,
        "changes": recent, "history": similar_incidents(g, service), "runbooks": runbooks(g, service),
        "alerting_now": open_, "endpoints": endpoints(g, service), "log_patterns": log_patterns(g, service),
        "runtime": runtime(g, service), "releases": releases(g, service),
        "bot_commits": (g.read("MATCH (s:Service {name: $svc}) RETURN s.bot_commits AS n, s.bots AS b", {"svc": service})
                        or [{}])[0],
    }

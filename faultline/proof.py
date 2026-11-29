"""Prove a fix before anyone approves it, on a copy of the graph.

The argument says *why* Hypocenter blames something; this says *what fixing it will do*, before it is done:

1. Copy the tenant's graph (`GRAPH.COPY`), so nothing real is touched.
2. Write the incident's causal chain into the copy: `(Alert)-[:CAUSED_BY]->...->(Change | Service | Node)`.
3. The alerts the fix should clear are exactly those whose `CAUSED_BY` path ends at what the fix removes (the
   change it reverts, or the service or node it pages about). One Cypher query.
4. Clear them in the copy and ask the judge again. Whatever is still firing is what the fix will *not* clear,
   and the judge on the copy says what explains it (another fault, another incident) or that nothing does.
5. Drop the copy. The prediction is kept on the Action, and when the fix is approved `verify_fix` checks what
   monitoring reports against it: verified means the predicted alerts cleared and nothing outside the
   prediction was left firing.
"""
from __future__ import annotations

import json
import uuid

from . import reasoning, tools
from .db import Graph, client, graph_name


def _root_match(kind: str, target: str, change_id: str | None) -> tuple[str, dict]:
    """The node the fix removes, as a Cypher pattern."""
    if change_id and kind in ("rollback", "revert_config", "disable_flag"):
        return "(root:Change {id: $root})", {"root": change_id}
    return "(root) WHERE (root:Service OR root:Node) AND root.name = $root", {"root": target}


def _is_root(suspect: dict, kind: str, target: str, change_id: str | None) -> bool:
    """Is this suspect what the fix removes: the change it reverts, or the service or node it pages about?"""
    if change_id and kind in ("rollback", "revert_config", "disable_flag"):
        return (suspect.get("change") or {}).get("id") == change_id
    return not suspect.get("change") and tools._label(suspect).split(" (")[0] == target


def preview_fix(g: Graph, incidents: list[str], kind: str, target: str, change_id: str | None = None,
                as_of: float | None = None) -> dict:
    """What the fix would clear and what it would leave, worked out on a throwaway copy of the graph. as_of judges
    the copy as it stood then: alerts that cleared later are firing again in the copy (for a fix tried after the
    real one already worked)."""
    from .agent import judged
    sandbox = Graph(f"proof_{uuid.uuid4().hex[:10]}", g.trace)
    client().connection.execute_command("GRAPH.COPY", graph_name(g.tenant), graph_name(sandbox.tenant))
    try:
        if as_of is not None:
            sandbox.write("MATCH (a:Alert) WHERE a.cleared_at IS NOT NULL AND a.cleared_at > $t SET a.cleared_at = NULL",
                          {"t": as_of})
        rankings = {i: judged(sandbox, i) for i in incidents}
        for i, r in rankings.items():
            reasoning.write(sandbox, i, reasoning.build(sandbox, r))
        pattern, params = _root_match(kind, target, change_id)
        clears = sandbox.read(f"""
            MATCH p = (a:Alert)-[:CAUSED_BY*1..12]->{pattern}
            MATCH (a)-[:FIRED_ON]->(s:Service)
            RETURN DISTINCT a.id AS alert, s.name AS service, a.signal AS signal ORDER BY a.id""", params)
        ids = [c["alert"] for c in clears]
        if ids:
            sandbox.write("MATCH (a:Alert) WHERE a.id IN $ids DETACH DELETE a", {"ids": ids})
        per = []
        for i, before in rankings.items():
            inc = tools.get_incident(sandbox, i)
            sym = inc["symptom"]
            area = [sym] + [d["service"] for d in tools.dependencies(sandbox, sym)]
            firing = [a for a in tools.alerts_near(sandbox, area, inc["started"]) if a["cleared_at"] is None]
            cone = tools._alert_cone(sandbox, sym, set(area), firing)
            left = [a for a in firing if a["service"] in cone]
            after = judged(sandbox, i) if left else None
            lead = after["suspects"][0] if after and after["suspects"] else None
            also = []
            if lead and _is_root(lead, kind, target, change_id):
                # still firing only because no CAUSED_BY link reached it (a second alert on the same service, the
                # watchdog's), and the judge puts it down to the very thing the fix removes: the fix clears it too
                also = [{"alert": a["id"], "service": a["service"], "signal": a["signal"]} for a in left]
                ids += [a["alert"] for a in also if a["alert"] not in ids]
                sandbox.write("MATCH (a:Alert) WHERE a.id IN $ids DETACH DELETE a", {"ids": [a["alert"] for a in also]})
                left, lead = [], None
            per.append({
                "incident": i,
                "clears": [c for c in clears if c["alert"] in {a["id"] for a in before.get("alerts") or []}] + also,
                "leaves": [{"alert": a["id"], "service": a["service"], "signal": a["signal"]} for a in left],
                "then_explained_by": tools._label(lead) if lead else None,
                "resolves": not left,
                # faults below the symptom that belong to other incidents: the fix isn't meant to touch them
                "elsewhere": [{"label": tools._label(o), "incidents": [x["id"] for x in o["incidents"]]}
                              for o in before.get("other_faults") or []],
            })
        verdict = ("resolves" if ids and all(p["resolves"] for p in per) else
                   "partial" if ids else "clears nothing")
        return {"kind": kind, "target": target, "change_id": change_id, "verdict": verdict,
                "predicted_clear": ids, "incidents": per,
                "summary": _summary(verdict, ids, per)}
    finally:
        sandbox.drop()


def _summary(verdict: str, ids: list[str], per: list[dict]) -> str:
    if verdict == "clears nothing":
        return "On a copy of the graph this fix clears no alert: nothing alerting traces back to what it removes."
    parts = []
    for p in per:
        other = "; other faults below it stay with their own incidents: " + ", ".join(
            o["label"] + (f" ({', '.join(o['incidents'])})" if o["incidents"] else "") for o in p["elsewhere"]) if p["elsewhere"] else ""
        if p["resolves"]:
            parts.append(f"{p['incident']}: clears all {len(p['clears'])} of its alerts{other}")
        else:
            svcs = sorted({x["service"] for x in p["leaves"]})
            parts.append(f"{p['incident']}: clears {len(p['clears'])}, leaves {len(p['leaves'])} on {', '.join(svcs)}"
                         + (f" (then explained by {p['then_explained_by']})" if p["then_explained_by"] else ""))
    return "On a copy of the graph: " + "; ".join(parts) + "."


# --- what the obvious fix would have done -----------------------------------------------------------------------
# The obvious move in an incident is to undo the newest change before it broke: the "most recent change" baseline in
# the eval (faultline/eval.py, _most_recent). Here it is tried like any fix, on a copy of the graph, so the case file
# can say what it would have cleared, and what would still be failing, next to the fix Hypocenter proposes.
UNDO = {"flag": "disable_flag", "config": "revert_config", "deploy": "rollback"}
_obvious_cache: dict[tuple, dict] = {}


def obvious_fix(g: Graph, incident_id: str) -> dict:
    """Undo the newest change before the incident, on a GRAPH.COPY, and compare with the judge's verdict."""
    from .agent import judged
    r = judged(g, incident_id, limit=50)
    lead = r["suspects"][0] if r["suspects"] else None
    before = [s for s in r["suspects"] if s["type"] == "change" and s["minutes_before"] >= 0]
    if not before:
        return {"incident": incident_id, "obvious": None, "hypocenter": tools._label(lead),
                "summary": "No change landed before this incident, so there was no obvious change to undo."}
    # the newest by its exact time: minutes_before is rounded to 0.1 min, and two flags 5 s apart would tie
    naive = max(before, key=lambda s: (s["change"].get("at") or 0, -s["minutes_before"]))
    c = naive["change"]
    scoped = g.read("""MATCH (a:Action {kind: 'disable_flag'})-[:FOR]->(:Incident {id: $id}) WHERE a.segment IS NOT NULL
                       RETURN count(a) AS n""", {"id": incident_id})[0]["n"]
    sig = (g.tenant, incident_id, c["id"], tools._label(lead), len(r.get("alerts") or []), scoped)
    if sig in _obvious_cache:
        return _obvious_cache[sig]
    obvious = {"change": c["id"], "kind": c.get("kind"), "key": c.get("key"), "service": naive["service"],
               "summary": c.get("summary"), "minutes_before": naive["minutes_before"],
               "fix": UNDO.get(c.get("kind"), "rollback")}
    out = {"incident": incident_id, "obvious": obvious, "hypocenter": tools._label(lead),
           "same": tools._label(lead) == c["id"]}
    what = f"turn {c['key']} off" if obvious["fix"] == "disable_flag" and c.get("key") else f"undo {c['id']}"
    if out["same"]:
        out["summary"] = (f"The obvious fix, to {what} (the newest change, {naive['minutes_before']:g} min before), "
                          f"is the right one this time: the judge blames the same change.")
        # the same change, but Hypocenter's fix may be narrower: off for the one segment that fails
        seg = g.read("""MATCH (a:Action {kind: 'disable_flag'})-[:FOR]->(:Incident {id: $id}) WHERE a.segment IS NOT NULL
                        AND a.status IN ['proposed', 'executed'] RETURN a.segment AS seg LIMIT 1""", {"id": incident_id})
        if seg:
            sc = json.loads(seg[0]["seg"])
            out["narrower"] = sc
            out["summary"] += (f" Hypocenter's fix is narrower: off for {sc['trait']} = {sc['value']} only, so the "
                               f"{sc['outside']} of {sc['got']} sampled users elsewhere who get {sc['arm']} keep it.")
    else:
        # once the real fix was approved, its alerts cleared: judge the copy as it stood at that decision
        done = g.read("""MATCH (a:Action {status: 'executed'})-[:FOR]->(:Incident {id: $id}) WHERE a.decided_at IS NOT NULL
                         RETURN min(a.decided_at) AS t""", {"id": incident_id})
        p = preview_fix(g, [incident_id], obvious["fix"], naive["service"], c["id"], as_of=done[0]["t"] if done else None)
        mine = p["incidents"][0] if p["incidents"] else {"clears": [], "leaves": []}
        out |= {"verdict": p["verdict"], "clears": mine["clears"], "leaves": mine["leaves"],
                "then_explained_by": mine.get("then_explained_by")}
        left = sorted({a["service"] for a in mine["leaves"]})
        by = mine.get("then_explained_by")
        key = g.read("MATCH (x:Change {id: $id}) RETURN x.key AS k", {"id": by}) if by else []
        if key and key[0]["k"]:
            mine["then_explained_by"] = out["then_explained_by"] = f"{key[0]['k']} ({by})"
        out["then_is_hypocenters"] = by == out["hypocenter"]
        out["summary"] = (
            f"The obvious fix was to {what}: the newest change, {naive['minutes_before']:g} min before it broke. "
            + ("On a copy of the graph it clears nothing" if p["verdict"] == "clears nothing"
               else f"On a copy of the graph it clears {len(mine['clears'])} alert{'s' if len(mine['clears']) != 1 else ''}")
            + (f", and {', '.join(left)} keep{'s' if len(left) == 1 else ''} failing" if left else "")
            + (f", still explained by {mine['then_explained_by']}" if mine.get("then_explained_by") else "") + ".")
    if len(_obvious_cache) > 200:
        _obvious_cache.clear()
    _obvious_cache[sig] = out
    return out


def attach(g: Graph, action_id: str) -> dict:
    """Prove a proposed action and keep the prediction on it."""
    rows = g.read("""
        MATCH (a:Action {id: $id})-[:TARGETS]->(t)
        OPTIONAL MATCH (a)-[:FOR]->(i:Incident)
        RETURN a.kind AS kind, t.name AS target, a.change_id AS change_id, collect(i.id) AS incidents""", {"id": action_id})
    if not rows:
        raise KeyError(f"no action {action_id}")
    r = rows[0]
    out = preview_fix(g, sorted(r["incidents"]), r["kind"], r["target"], r["change_id"])
    g.write("MATCH (a:Action {id: $id}) SET a.predicted_clear = $ids, a.preview = $p, a.preview_verdict = $v",
            {"id": action_id, "ids": out["predicted_clear"], "p": json.dumps(out), "v": out["verdict"]})
    return out

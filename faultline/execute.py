"""What happens once a fix is approved, whoever approved it: a person in the incident room, or a standing approval
that fired during an investigation (opened by the API, an Alertmanager page or the guardrail watchdog).

  - a flag that lives in Flagsmith is changed there, then checked: what users are served, and what the flag's
    configuration says through Flagsmith's MCP server;
  - a real incident (opened from monitoring) waits for monitoring to report recovery: the next resolved alert
    verifies it;
  - anything else is applied to the simulated world and verified at once from the graph.
"""
from __future__ import annotations

from . import flagsmith, tools, world
from .db import Graph


def after_executed(g: Graph, tenant: str, action_id: str) -> dict:
    out: dict = {}
    kind = g.read("MATCH (a:Action {id: $id}) RETURN a.kind AS k", {"id": action_id})[0]["k"]
    if kind == "restore_flag":          # an undo: put the flag back as it was, check what users get
        return {"flagsmith": flagsmith.apply_restore(g, action_id)}
    if kind == "interaction_split":     # a test: two flags, each off for a random half of users (interaction.py)
        from . import interaction
        return {"interaction": interaction.start(g, action_id)}
    if kind == "diagnostic_split":      # a test: the flag off for a random half of users, measured when the window ends
        from . import diagnostic
        return {"diagnostic": diagnostic.start(g, action_id)}
    fs = flagsmith.apply_disable(g, action_id)
    if fs is not None:
        out["flagsmith"] = fs
        out["applied"] = tools.verify_applied(g, action_id)    # from Flagsmith's own report of the flag
    a = g.read("""MATCH (a:Action {id: $id})-[:TARGETS]->(s)
                  OPTIONAL MATCH (a)-[:FOR]->(i:Incident {source: 'alertmanager'})
                  RETURN a.kind AS kind, s.name AS target, a.change_id AS change_id, a.decided_at AS at,
                         count(i) AS live""", {"id": action_id})[0]
    if a["live"]:
        # A real incident: only monitoring can say whether it worked. The next resolved alert verifies it.
        wait = (fs or {}).get("how") if (fs or {}).get("read_only") else "waiting for monitoring to report recovery"
        # unless monitoring already reported recovery while the fix was being checked (the watchdog runs alongside)
        g.write("MATCH (a:Action {id: $id}) WHERE a.verified IS NULL SET a.verification = $w", {"id": action_id, "w": wait})
        out["verification"] = {"action": action_id, "verified": None, "summary": "waiting for monitoring"}
        done = g.read("MATCH (a:Action {id: $id}) RETURN a.verified AS v, a.applied AS applied, a.verification AS t",
                      {"id": action_id})[0]
        if done["v"] is True and done["applied"] == "APPLIED":
            # monitoring reported recovery before the fix finished landing: the recovery steps it skipped run now
            out["verification"] = {"action": action_id, "verified": True, "summary": done["t"]}
            out["recovery"] = flagsmith.after_recovery(g, out["verification"])
    else:
        world.apply_fix(g, tenant, a["kind"], a["target"], a["change_id"], a["at"], action_id)
        out |= {"applied": tools.verify_applied(g, action_id), "verification": tools.verify_fix(g, action_id)}
    return out

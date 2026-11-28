"""The diagnostic split: prove a flag guilty (or clear it) during the incident, when there's no experiment to read.

Most flags are rolled out without an experiment, and then a verdict rests on timing and the call graph alone: check G9
has nothing to read. So Hypocenter proposes a test, beside the fix:

  1. a person approves turning the flag off for a random half of users for DIAG_S seconds (a Flagsmith segment with a
     percentage split, and an override at priority 0 serving them the flag off). Half the users are out of harm's way
     at once;
  2. Hypocenter measures the symptom's error rate before the split and during it, from Prometheus. If the flag is
     the cause, switching it off for half the users roughly halves the failures; if it isn't, nothing moves. Which
     half is random, so nothing else explains a drop that lines up with the split;
  3. the result is recorded as evidence G9 reads (an Experiment with source 'diagnostic'), and the case is judged
     again: convicted, and the fix waits for one more approval; or cleared, and the split is taken down.

It never turns a flag fully off by itself, and the split is taken down when the test clears the flag or the fix lands.
HYPOCENTER_PROMETHEUS_URL is where the rates come from; HYPOCENTER_PROM_ERRORS and HYPOCENTER_PROM_TOTAL are the
queries ({service} and {window} are filled in), defaulting to <service>_requests_total{outcome="error"}.
"""
from __future__ import annotations

import json
import os
import random
import time
import urllib.parse
import urllib.request

from .db import Graph

DIAG_S = int(os.environ.get("HYPOCENTER_DIAG_S", "120"))      # how long half the users have the flag off
SETTLE_S = 20                                                   # skipped at the start: the split reaching every app
SHARE = 50                                                      # % of users who get the flag off
MIN_REQUESTS = 100                                              # per window, to judge at all


def prometheus() -> str:
    return (os.environ.get("HYPOCENTER_PROMETHEUS_URL") or "").rstrip("/")


def _q(kind: str, service: str, window: int) -> str:
    default = {"errors": 'sum(increase({service}_requests_total{{outcome="error"}}[{window}s]))',
               "total": "sum(increase({service}_requests_total[{window}s]))"}[kind]
    tpl = os.environ.get("HYPOCENTER_PROM_ERRORS" if kind == "errors" else "HYPOCENTER_PROM_TOTAL") or default
    return tpl.format(service=service.replace("-", "_"), window=int(window))


def _instant(query: str, at: float) -> float | None:
    url = f"{prometheus()}/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": f"{at:.3f}"})
    with urllib.request.urlopen(url, timeout=10) as r:
        body = json.loads(r.read())
    res = (body.get("data") or {}).get("result") or []
    return float(res[0]["value"][1]) if res else None


def counts(service: str, end: float, window: int) -> tuple[float, float] | None:
    """(errors, requests) on `service` in the `window` seconds up to `end`, from Prometheus."""
    if not prometheus() or window <= 0:
        return None
    e, n = _instant(_q("errors", service, window), end), _instant(_q("total", service, window), end)
    return None if n is None else (e or 0.0, n)


def judge(before: tuple[float, float], during: tuple[float, float], draws: int = 40000, seed: int = 7) -> dict:
    """The evidence, in the shape G9 reads: arm 'on' is everyone with the flag (before), control is the window with it
    off for a random half (during). lift is how much worse the failure rate is with the flag on for everyone."""
    (eb, nb), (ed, nd) = before, during
    eb, nb, ed, nd = round(eb), round(nb), round(ed), round(nd)
    rb, rd = (eb / nb if nb else None), (ed / nd if nd else None)
    out = {"arm": "on", "arm_rate": rb, "control_rate": rd, "arm_n": nb, "control_n": nd, "source": "diagnostic",
           "computed_by": "hypocenter-diagnostic", "lift": None, "ci_low": None, "ci_high": None, "chance_to_win": None}
    if nb < MIN_REQUESTS or nd < MIN_REQUESTS:
        return {**out, "verdict": "too_few"}
    rng = random.Random(seed)
    lifts, harmless = [], 0
    for _ in range(draws):
        pb, pd = rng.betavariate(eb + 1, nb - eb + 1), rng.betavariate(ed + 1, nd - ed + 1)
        lifts.append(pb / pd - 1)
        harmless += pb <= pd
    lifts.sort()
    lo, hi = lifts[int(0.025 * draws)], lifts[int(0.975 * draws)]
    chance = harmless / draws                  # the chance the flag is no worse than without it
    verdict = ("worse" if chance < 0.025 and lo > 0.2 else "leaning_worse" if chance < 0.05
               else "no_difference")
    return {**out, "lift": (rb / rd - 1) if rd else None, "ci_low": lo, "ci_high": hi, "chance_to_win": chance, "verdict": verdict}


def candidate(g: Graph, gate: dict) -> dict | None:
    """The flag a diagnostic split could test: the leader is a flag change and nothing has measured it yet (no
    experiment or earlier diagnostic on it). Only on the tenant linked to Flagsmith, and never read-only."""
    from . import flagsmith
    if not gate or not flagsmith.linked(g.tenant) or flagsmith.cfg()["read_only"]:
        return None
    lead = next((s for s in gate.get("sweep") or [] if s["status"] == "leader"), None)
    if not lead or not lead.get("change"):
        return None
    row = g.read("MATCH (c:Change {id: $id, kind: 'flag'})-[:CHANGED]->(s:Service) RETURN c.key AS key, s.name AS svc",
                 {"id": lead["change"]})
    if not row or not row[0]["key"]:
        return None
    if flagsmith.experiment_verdicts(g, row[0]["svc"], row[0]["key"]):
        return None
    return {"change": lead["change"], "key": row[0]["key"], "service": row[0]["svc"]}


def propose(g: Graph, incident_id: str, gate: dict) -> dict | None:
    """Beside the fix: a 2-minute test that halves the harm at once and convicts or clears the flag."""
    from . import tools
    c = candidate(g, gate)
    if not c:
        return None
    return tools.propose_action(
        g, incident_id, "diagnostic_split", c["service"],
        f"Test {c['key']} first: turn it off for a random {SHARE}% of users for {DIAG_S // 60} minutes",
        change_id=c["change"],
        reason=f"No experiment on {c['key']}: the verdict rests on timing and the call graph. If {c['key']} is the cause, "
               f"turning it off for a random half of users roughly halves the failures; if not, nothing moves. Half the "
               f"users are out of harm's way while it runs.")


def start(g: Graph, action_id: str) -> dict:
    """An approved diagnostic: the split in Flagsmith, checked by sampling what users are served, and the window."""
    from . import flagsmith
    a = g.read("""MATCH (a:Action {id: $id})-[:FOR]->(i:Incident)-[:SYMPTOM_ON]->(sym:Service)
                  OPTIONAL MATCH (a)-[:REVERTS]->(c:Change)
                  RETURN c.key AS key, i.id AS incident, sym.name AS symptom LIMIT 1""", {"id": action_id})[0]
    out = flagsmith.split_off(a["key"], SHARE, a["incident"])
    now = time.time()
    diag = {"key": a["key"], "incident": a["incident"], "symptom": a["symptom"], "share": SHARE, "started": round(now),
            "until": round(now + DIAG_S), "segment": out.get("segment"), "applied": out.get("applied", False),
            "served": out.get("served"), "how": out.get("how"), "reason": out.get("reason")}
    g.write("""MATCH (a:Action {id: $id}) SET a.diag = $d, a.applied = $ap, a.applied_detail = $how,
               a.verification = $v""",
            {"id": action_id, "d": json.dumps(diag), "ap": "APPLIED" if diag["applied"] else "NOT_APPLIED",
             "how": out.get("how") or out.get("reason") or "",
             "v": f"measuring until {time.strftime('%H:%M:%S', time.gmtime(diag['until']))} UTC" if diag["applied"] else None})
    return diag


def due(g: Graph) -> list[str]:
    """Diagnostics whose window has ended and that haven't been judged."""
    rows = g.read("MATCH (a:Action {kind: 'diagnostic_split', status: 'executed'}) WHERE a.diag IS NOT NULL "
                  "AND a.verified IS NULL RETURN a.id AS id, a.diag AS d")
    return [r["id"] for r in rows if json.loads(r["d"]).get("applied") and time.time() >= json.loads(r["d"])["until"]]


def finish(g: Graph, action_id: str, tenant: str | None = None, reinvestigate: bool = True) -> dict:
    """Measure the window, record the evidence, take the split down unless it convicted the flag, judge again."""
    from . import flagsmith
    row = g.read("""MATCH (a:Action {id: $id})-[:TARGETS]->(s:Service) RETURN a.diag AS d, s.name AS svc""", {"id": action_id})[0]
    d = json.loads(row["d"])
    win = DIAG_S - SETTLE_S
    before = counts(d["symptom"], d["started"], win)
    during = counts(d["symptom"], d["until"], win)
    if before is None or during is None:
        v = {"arm": "on", "verdict": "too_few", "arm_n": 0, "control_n": 0, "source": "diagnostic",
             "computed_by": "hypocenter-diagnostic", "reason": "Prometheus gave no rates (HYPOCENTER_PROMETHEUS_URL)"}
    else:
        v = judge(before, during)
    metric = f"{d['symptom']} error rate"
    flagsmith.record_experiment(g, exp_id=f"diag-{action_id}", key=d["key"], service=row["svc"], metric=metric,
                                arm={k: v.get(k) for k in ("arm", "verdict", "arm_rate", "control_rate", "arm_n", "control_n",
                                                           "lift", "ci_low", "ci_high", "chance_to_win", "computed_by")},
                                as_of=int(time.time()), source="diagnostic",
                                name=f"Diagnostic split: {d['key']} off for a random {d['share']}%",
                                split=f"off for {d['share']}%", status="completed", started_at=d["started"])
    convicted = v["verdict"] == "worse"
    if not convicted:
        flagsmith.split_remove(d["key"], d.get("segment"))       # cleared or not enough: everyone back as they were
    said = describe(d, v)
    g.write("MATCH (a:Action {id: $id}) SET a.verified = $ok, a.verification = $t, a.diag = $d",
            {"id": action_id, "ok": convicted, "t": said, "d": json.dumps({**d, "result": v, "split_kept": convicted})})
    out = {"action": action_id, "verdict": v["verdict"], "summary": said, "split_kept": convicted}
    if reinvestigate:
        from . import agent
        try:
            run = agent.investigate(tenant or g.tenant, d["incident"])
            out["gate"] = run["gate"]["verdict"]
        except Exception as e:      # noqa: BLE001 - the evidence is recorded either way
            out["gate_error"] = type(e).__name__
    try:
        from . import notify
        notify.on_outcome(g, action_id, "diagnostic")
    except Exception:       # noqa: BLE001
        pass
    return out


def describe(d: dict, v: dict) -> str:
    pct = lambda x: "?" if x is None else "under 0.1%" if x < 0.001 else f"{x:.1%}"
    if v["verdict"] in ("too_few",) or v.get("arm_rate") is None:
        return (f"Diagnostic split on {d['key']}: not enough traffic to judge "
                f"({v.get('arm_n', 0)} and {v.get('control_n', 0)} requests). The split is taken down; the verdict stays on "
                f"timing and the call graph." + (f" {v['reason']}." if v.get("reason") else ""))
    head = (f"With {d['key']} off for a random {d['share']}% of users, {d['symptom']} errors went from {pct(v['arm_rate'])} "
            f"to {pct(v['control_rate'])} ({v['arm_n']:,} and {v['control_n']:,} requests; with it on for everyone, "
            f"{v['lift']:+.0%}, 95% CI {v['ci_low']:+.0%} to {v['ci_high']:+.0%}; chance it's harmless {pct(v['chance_to_win'])})")
    if v["verdict"] == "worse":
        return head + ". The flag is the cause: the split stays until the fix is approved, so half the users stay out of harm's way."
    if v["verdict"] == "leaning_worse":
        return head + ". It leans against the flag, but not clearly enough to convict: the split is taken down."
    return head + f". No difference: {d['key']} is cleared, and the split is taken down."

"""The guardrail watchdog: catch a bad variant from Flagsmith's numbers while it is still small.

A canary is meant to be small. At 5% of shoppers a variant that fails 30% of its users adds about 1.5 points to the
overall error rate: under every paging threshold, so monitoring stays quiet until someone ramps it up. Inside Flagsmith's
experiment the split is plain. Flagsmith computes that verdict but does nothing with it (guardrail metrics have no
automatic stop and no alert). The watchdog reads it.

Every TICK_S seconds, for each experiment in the linked environment that still serves something:
  - refresh Flagsmith's results when allowed (one refresh per experiment every 5 minutes, Flagsmith's own limit),
    once the experiment has had MIN_AGE_S of traffic;
  - when a guardrail metric (lower is better, expected not to increase) says a variant is losing (Flagsmith's under-5%
    chance to beat control, with at least 50 identities per arm), and its chance is under this look's bar (page_bar:
    the 5% spent over the looks, so watching a harmless canary for as long as it runs pages about it under 5% of the
    time), raise an alert, FlagsmithGuardrail, on the flag's service. It goes through the same opening rule, investigation, gate and human approval as a page from monitoring;
  - when nobody is served that variant any more (the experiment's rollout gives it 0%, or the experiment stopped
    serving), resolve the alert. That recovery is what verifies the fix, like a resolved page.

The watchdog never changes a flag. It raises the alarm; a person approves the fix.
"""
from __future__ import annotations

import math
import os
import threading
import time
from datetime import datetime, timezone

from . import drift, flagsmith
from .db import Graph

TICK_S = int(os.environ.get("FAULTLINE_WATCH_S", "15"))
MIN_AGE_S = int(os.environ.get("FAULTLINE_WATCH_MIN_AGE_S", "45"))   # a little traffic before asking Flagsmith
REFRESH_S = 300                                                     # Flagsmith: one refresh per experiment per 5 min
GUARDRAILS = ("not_increase", "decrease")                          # expected directions that make a metric a guardrail


def look(age_s: float, arm: dict | None = None) -> int:
    """Which fresh look at an arm this is: one per REFRESH_S, counted from the first look that could judge it. Before
    both arms have flagsmith.MIN_PER_ARM identities the verdict can't be "worse", so those looks spend nothing. When
    that was is estimated from the counts so far (identities arrive at a steady pace), not kept in memory, so a
    restarted Hypocenter counts the same. Without the arm's counts: from the experiment's first look, MIN_AGE_S in."""
    start = MIN_AGE_S
    n = min((arm or {}).get("arm_n") or 0, (arm or {}).get("control_n") or 0)
    if arm is not None and n >= flagsmith.MIN_PER_ARM:
        start = max(start, age_s * flagsmith.MIN_PER_ARM / n)
    return 1 + max(0, int((age_s - start) // REFRESH_S))


def page_bar(k: int, total: float | None = None) -> float:
    """The chance to beat control an arm must be under for the watchdog to act at look k: `total` (Flagsmith's
    "losing" 5% to page, AUTOSTOP_CHANCE to stop) spent over the looks as total x 6/(pi^2 k^2). Those shares add up
    to `total` over every look there could ever be, so a harmless canary watched for as long as it runs is paged
    about (or stopped) at most that often. Reading Flagsmith's 5% afresh at every look instead paged about 13.8% of
    harmless canaries in an hour (faultline.blame_eval, 26 Nov 2026)."""
    return (flagsmith.LOSING if total is None else total) * 6 / (math.pi ** 2 * max(1, k) ** 2)


def clears_bar(arm: dict, k: int, total: float | None = None) -> bool:
    return arm["verdict"] == "worse" and arm.get("chance_to_win") is not None and arm["chance_to_win"] < page_bar(k, total)

_lock = threading.Lock()
_refreshed: dict[int, float] = {}
_drift_at = 0.0
_raised: dict[str, dict] = {}          # fingerprint -> the alert as raised (so it can be resolved with the same start)
_stood_down: set[str] = set()           # guardrail fingerprints resolved after a fix for one segment: not raised again
status = {"running": False, "ticks": 0, "last_tick": None, "watching": [], "raised": [], "cleared": [], "errors": []}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _serving(exp: dict, arm: str, options: dict) -> bool:
    """Is any identity still served this arm?"""
    if not flagsmith.still_serving(exp):
        return False
    roll = exp.get("experiment_rollout") or {}
    for m in roll.get("multivariate_feature_state_values") or []:
        o = options.get(m["multivariate_feature_option"]) or {}
        if arm in (o.get("key"), o.get("string_value")) and (m.get("percentage_allocation") or 0) > 0:
            return bool(roll.get("enabled"))
    return False


def _ingest(tenant: str, payload: dict) -> dict:
    """The same path a page from Alertmanager takes: write the alert, open an incident by the same rule, investigate
    it, and let a recovery verify a fix waiting for one."""
    from . import agent, ingest
    g = Graph(tenant)
    out = ingest.ingest_alertmanager(g, payload)
    climbed = sorted({x["incident"] for x in out.get("attached") or [] if x.get("climbed_to")} - set(out["opened"]))
    for iid in out["opened"] + climbed:
        try:
            with ingest.exclusive(tenant, iid):
                agent.investigate(tenant, iid)
        except ingest.Busy:
            pass
    for v in out.get("reverified") or []:
        flagsmith.after_recovery(g, v)
    return out


def tick(tenant: str | None = None) -> dict:
    """One look at every live experiment. Returns what it did."""
    c = flagsmith.cfg()
    tenant = tenant or c["tenant"]
    if not flagsmith.linked(tenant):
        return {"watching": False, "reason": "tenant not linked to Flagsmith"}
    with _lock:
        env, now = c["environment"], time.time()
        if c["changes"] == "poll":
            # no webhook (Flagsmith can't reach Hypocenter): read the flag states instead, every tick
            try:
                p = flagsmith.poll_changes(tenant)
                status["poll"] = {**{k: v for k, v in p.items() if k != "changes"}, "changes": len(p.get("changes") or []),
                                  "at": round(now)}
            except Exception as e:      # noqa: BLE001 - a failed look must not stop the experiments below
                status["errors"] = (status["errors"] + [f"poll: {type(e).__name__}: {e}"[:300]])[-10:]
        st, exps = flagsmith._call("GET", f"/api/v1/environments/{env}/experiments/")
        if st != 200:
            _maybe_drift(tenant, c, now)
            return {"watching": False, "reason": f"experiments: HTTP {st}"}
        st, mets = flagsmith._call("GET", f"/api/v1/environments/{env}/experiment-metrics/")
        metrics = {m["id"]: m for m in flagsmith._rows(mets)} if st == 200 else {}
        watching, raised, cleared = [], [], []
        for listed in flagsmith._rows(exps):
            if listed.get("status") not in ("running", "paused", "completed"):
                continue
            e = flagsmith._experiment(listed["id"]) or listed
            feature = flagsmith._feature(flagsmith._fid(e["feature"]))
            if not feature:
                continue
            svc = flagsmith.service_of(feature["name"], feature.get("description"), c["services"])
            options = feature.get("mv") or {}
            # recovery first: an alert raised for an arm nobody is served any more is resolved. So is one for a variant
            # fixed for the one segment where it failed (flagsmith.segment_fixed): the experiment's numbers are
            # cumulative and can't show that fix working, and the per-segment pages watch the rest
            seg_fix = flagsmith.segment_fixed(Graph(tenant), feature["name"],
                                              flagsmith._ts(e.get("started_at")) if e.get("started_at") else 0) if svc else None
            for fp, a in list(_raised.items()):
                if a["experiment"] == e["id"] and (seg_fix or not _serving(e, a["arm"], options)):
                    if seg_fix:
                        _stood_down.add(fp)
                    if c["read_only"] and svc:
                        # a person stopped the variant in Flagsmith: that is Flagsmith's report the fix landed
                        g = Graph(tenant)
                        flagsmith.report_rollout(g, svc, feature["name"], "off", int(now))
                        flagsmith.reland(g, svc, feature["name"])
                    out = _ingest(tenant, {"status": "resolved", "alerts": [{**a["alert"], "status": "resolved", "endsAt": _iso(now)}]})
                    row = {"fingerprint": fp, "flag": a["flag"], "arm": a["arm"], "at": round(now),
                           "reverified": out.get("reverified")}
                    status["cleared"] = (status["cleared"] + [row])[-20:]
                    cleared.append(row)
                    del _raised[fp]
            if not svc or not flagsmith.still_serving(e) or e.get("status") == "completed":
                continue
            started = flagsmith._ts(e.get("started_at")) if e.get("started_at") else now
            age = now - started
            watching.append({"experiment": e["id"], "flag": feature["name"], "service": svc, "age_s": round(age)})
            if age < MIN_AGE_S:
                continue
            base = f"/api/v1/environments/{env}/experiments/{e['id']}"
            fresh = now - _refreshed.get(e["id"], 0) >= REFRESH_S
            if fresh:
                _refreshed[e["id"]] = now
                st, res = flagsmith._fresh_results(base, wait_s=30)
            else:
                st, res = flagsmith._call("GET", base + "/results/")
            payload = ((res or {}).get("results") or {}).get("payload") if st == 200 else None
            guards = {m.get("metric"): m.get("expected_direction") for m in e.get("metrics") or []}
            srm = flagsmith.split_check(payload, flagsmith.steady_shares(Graph(tenant), e, feature))
            for mr in (payload or {}).get("metrics") or []:
                m = metrics.get(mr.get("metric_id")) or {}
                if m.get("direction") != "down" or guards.get(m.get("id")) not in GUARDRAILS:
                    continue
                for arm in flagsmith.interpret(mr, split=srm):     # a broken split never pages
                    k = look(age, arm)
                    fp = f"flagsmith-guardrail-{e['id']}-{arm['arm']}"
                    if (clears_bar(arm, k, flagsmith.AUTOSTOP_CHANCE) and fp in _raised and fresh
                            and _serving(e, arm["arm"], options)):
                        # stronger evidence since the alert: a standing approval may now stop it (second threshold)
                        row = _retry_autostop(tenant, feature["name"], svc)
                        if row:
                            status["autostop"] = (status.get("autostop", []) + [row])[-20:]
                    if not clears_bar(arm, k) or fp in _raised or fp in _stood_down or not _serving(e, arm["arm"], options):
                        continue
                    summary = (f"Flagsmith guardrail: {feature['name']} {arm['arm']} shoppers fail "
                               f"{arm['arm_rate']:.1%} vs {arm['control_rate']:.1%} without it on {m.get('name')} "
                               f"(n {arm['arm_n']} and {arm['control_n']}; chance it beats control {arm['chance_to_win']:.2%}, "
                               f"under {page_bar(k):.2%} at look {k})")
                    alert = {"labels": {"alertname": "FlagsmithGuardrail", "service": svc, "severity": "critical",
                                        "flag": feature["name"], "variant": arm["arm"]},
                             "annotations": {"summary": summary}, "startsAt": _iso(now), "fingerprint": fp}
                    _raised[fp] = {"alert": alert, "experiment": e["id"], "arm": arm["arm"], "flag": feature["name"]}
                    row = {"fingerprint": fp, "flag": feature["name"], "arm": arm["arm"], "service": svc,
                           "summary": summary, "at": round(now)}
                    status["raised"] = (status["raised"] + [row])[-20:]   # visible before the investigation ends
                    out = _ingest(tenant, {"status": "firing", "alerts": [alert]})
                    row.update(opened=out.get("opened"), attached=out.get("attached"))
                    raised.append(row)
        status.update(ticks=status["ticks"] + 1, last_tick=round(now), watching=watching)
        # a diagnostic split whose window ended: measure it, record the evidence, judge the incident again
        from . import diagnostic
        for aid in diagnostic.due(Graph(tenant)):
            try:
                row = diagnostic.finish(Graph(tenant), aid, tenant)
                status["diagnostics"] = (status.get("diagnostics", []) + [row])[-10:]
            except Exception as e:      # noqa: BLE001 - one failed measurement must not stop the watchdog
                status["errors"] = (status["errors"] + [f"diagnostic {aid}: {type(e).__name__}: {e}"[:300]])[-10:]
        # a four-way test whose window ended: measure the four groups, record it, propose the fix (interaction.py)
        from . import interaction
        for aid in interaction.due(Graph(tenant)):
            try:
                row = interaction.finish(Graph(tenant), aid)
                status["interactions"] = (status.get("interactions", []) + [row])[-10:]
            except Exception as e:      # noqa: BLE001 - one failed measurement must not stop the watchdog
                status["errors"] = (status["errors"] + [f"interaction {aid}: {type(e).__name__}: {e}"[:300]])[-10:]
        # the drift audit last: it samples 100 users per flag, so a restarted watchdog reports what it watches first
        _maybe_drift(tenant, c, now)
        return {"watching": watching, "raised": raised, "cleared": cleared}


def _maybe_drift(tenant: str, c: dict, now: float) -> None:
    """Every DRIFT_S: every flag whose configuration and what users get disagree (the kill switch that doesn't kill)."""
    global _drift_at
    if now - _drift_at < drift.DRIFT_S or c["read_only"]:
        return
    _drift_at = now
    try:
        d = drift.audit(tenant)
        status["drift"] = {"at": d.get("at"), "flags": d.get("flags"), "found": [f["headline"] for f in d.get("findings") or []],
                           "reason": d.get("reason")}
    except Exception as e:      # noqa: BLE001
        status["errors"] = (status["errors"] + [f"drift: {type(e).__name__}: {e}"[:300]])[-10:]


def _retry_autostop(tenant: str, key: str, service: str) -> dict | None:
    """A guardrail alert is open and Flagsmith has fresh numbers: if a standing approval covers turning this flag off,
    try it again against them. Nothing happens without a standing approval, or outside its terms (it says why)."""
    from . import execute, paging, tools
    g = Graph(tenant)
    if not g.read("""MATCH (sa:StandingApproval {kind: 'disable_flag', service: $svc}) WHERE sa.active
                     RETURN sa.id AS id LIMIT 1""", {"svc": service}):
        return None
    rows = g.read("""MATCH (a:Action {kind: 'disable_flag', status: 'proposed'})-[:REVERTS]->(:Change {key: $key}),
                           (a)-[:FOR]->(i:Incident) WHERE i.status <> 'resolved'
                     RETURN a.id AS id, i.id AS incident ORDER BY a.id DESC LIMIT 1""", {"key": key})
    if not rows:
        return None
    flagsmith.sync(tenant)                     # record the fresh verdict the gate and the terms read
    st = paging.try_standing(g, rows[0]["id"], tools.evidence_gate(g, rows[0]["incident"]))
    if st["fired"]:
        st |= execute.after_executed(g, tenant, rows[0]["id"])
    return {"at": round(time.time()), "flag": key, "action": rows[0]["id"], "incident": rows[0]["incident"],
            "fired": st["fired"], "reasons": st["reasons"]}


def _loop(tenant: str) -> None:
    status["running"] = True
    while True:
        try:
            tick(tenant)
        except Exception as e:      # noqa: BLE001 - the watchdog must keep watching
            status["errors"] = (status["errors"] + [f"{time.strftime('%H:%M:%S')} {type(e).__name__}: {e}"[:300]])[-10:]
        time.sleep(TICK_S)


def forget() -> None:
    """The demo graphs were rebuilt: alerts raised before that are gone from the graph, so stop tracking them."""
    with _lock:
        global _drift_at
        _raised.clear()
        _refreshed.clear()
        _drift_at = 0.0
        status.update(raised=[], cleared=[])


def start() -> bool:
    """Start watching the linked tenant in a background thread (FAULTLINE_WATCHDOG=0 turns it off)."""
    c = flagsmith.cfg()
    if os.environ.get("FAULTLINE_WATCHDOG", "1") == "0" or not flagsmith.linked(c["tenant"]) or status["running"]:
        return False
    threading.Thread(target=_loop, args=(c["tenant"],), daemon=True, name="flagsmith-watchdog").start()
    return True

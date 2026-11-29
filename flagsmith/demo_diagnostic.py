"""The diagnostic split, live: a plain flag (no experiment) breaks checkout, and Hypocenter proves it during the incident.

Running (make flagsmith-diagnostic): the shop, shoppers, Prometheus and Alertmanager, as in make flagsmith-demo.
payments reads `fast_provider_timeout`, a plain on/off flag: "fail fast on a slow provider". It has a real bug, the
same units typo as v2 (0.3 s instead of 3 s), and it's turned on for everyone at once, with no experiment, the way most
flags go out. So when checkout breaks, Flagsmith has no numbers to read and the verdict rests on timing alone.

This script does what a person would do and otherwise only watches:
  1. turns `fast_provider_timeout` on for everyone in Flagsmith;
  2. approves the diagnostic split Hypocenter offers: the flag off for a random half of users for two minutes;
  3. approves the fix, once the test has convicted the flag.
Everything else happens on its own: the alerts, the incident, the verdict, the split in Flagsmith, the measurement from
Prometheus, the second verdict, the fix in Flagsmith and its verification.

    flagsmith/.venv/bin/python flagsmith/demo_diagnostic.py
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from fs import login

HYPO, PROM, AM = "http://localhost:8090", "http://localhost:9090", "http://localhost:9093"
TENANT, FLAG = "kestrel", "fast_provider_timeout"
MANUAL = "manual" in sys.argv[1:]   # you click Approve in the app (for filming) instead of the script
s = json.load(open("state.json.cache"))
ek, pid = s["env_key"], s["project"]
fs = login()
t0 = time.time()


def say(step, text):
    print(f"\n[{step}] {time.time() - t0:5.0f}s  {text}", flush=True)


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except Exception as e:                         # noqa: BLE001
        return {"error": str(e)}


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"error": e.code, "body": e.read().decode()[:400]}


def prom(q):
    r = get(f"{PROM}/api/v1/query?query={urllib.parse.quote(q)}")
    res = (r.get("data") or {}).get("result") or [] if isinstance(r, dict) else []
    return float(res[0]["value"][1]) if res else 0.0


def error_rates():
    return {svc: round(prom(f'sum(rate({svc}_requests_total{{outcome="error"}}[20s])) / sum(rate({svc}_requests_total[20s]))'), 3)
            for svc in ("payments", "checkout")}


def firing():
    alerts = get(f"{AM}/api/v2/alerts?active=true")
    return sorted(a["labels"].get("alertname") for a in alerts if isinstance(a, dict)) if isinstance(alerts, list) else []


def wait(what, cond, limit=900, every=5, show=None):
    while time.time() - t0 < limit:
        out = cond()
        if out:
            return out
        if show:
            print("   ", show(), flush=True)
        time.sleep(every)
    raise SystemExit(f"gave up waiting for {what}")


def approve(aid, inc):
    """The approval: posted by the script, or with `manual`, clicked by you in the app (for filming)."""
    if not MANUAL:
        return post(f"{HYPO}/api/{TENANT}/actions/{aid}", {"approve": True, "who": "ade"})
    print(f"\n    >>> MANUAL: open {HYPO}/app?incident={inc} and click Approve on {aid}. Waiting for you...\n", flush=True)
    wait("your approval", lambda: next((a for a in (get(f"{HYPO}/api/{TENANT}/incidents/{inc}") or {}).get("actions") or []
                                       if a["id"] == aid and a.get("status") != "proposed"), None),
         every=2, limit=time.time() - t0 + 900)
    act = wait("it to land", lambda: next((a for a in (get(f"{HYPO}/api/{TENANT}/incidents/{inc}") or {}).get("actions") or []
                                          if a["id"] == aid and (a.get("applied") or a.get("diag"))), None),
               every=2, limit=time.time() - t0 + 60)
    card_fix = lambda: next((f for f in (get(f"{HYPO}/api/{TENANT}/incidents/{inc}/flagsmith") or {}).get("fixes") or []
                             if f.get("action") == aid and f.get("served")), None)
    fix, until = {}, time.time() + 30                # what Flagsmith serves now, as the case file shows it
    while not act.get("diag") and not fix and time.time() < until:
        fix = card_fix() or {}
        time.sleep(0 if fix else 2)
    return {"status": act.get("status"), "applied": {"state": act.get("applied"), "detail": act.get("applied_detail")},
            "flagsmith": {"how": fix.get("how") or act.get("applied_detail"), "served": fix.get("served")},
            "diagnostic": act.get("diag") if isinstance(act.get("diag"), dict) else None}


def incident(iid):
    return get(f"{HYPO}/api/{TENANT}/incidents/{iid}")


def flag_state(on: bool):
    st, rows = fs.get(f"/api/v1/environments/{ek}/featurestates/?feature={feat['id']}")
    row = next(r for r in (rows.get("results", rows) if isinstance(rows, dict) else rows) if not r.get("feature_segment") and not r.get("identity"))
    fs.patch(f"/api/v1/environments/{ek}/featurestates/{row['id']}/", {"enabled": on})


# 0. the plain flag, off; a quiet baseline ------------------------------------------------------------------------
say(0, f"the shop is running; `{FLAG}` exists in Flagsmith as a plain on/off flag, off, with no experiment")
st, feats = fs.get(f"/api/v1/projects/{pid}/features/?search={FLAG}")
feat = next((x for x in (feats.get("results", []) if isinstance(feats, dict) else []) if x["name"] == FLAG), None)
if not feat:
    st, feat = fs.post(f"/api/v1/projects/{pid}/features/", {
        "name": FLAG, "default_enabled": False,
        "description": "payments: fail fast on a slow payment provider (a shorter provider timeout). service: payments"})
flag_state(False)
st, segs = fs.get(f"/api/v1/projects/{pid}/segments/?q=hypocenter")
for x in (segs.get("results", []) if isinstance(segs, dict) else []):
    if x["name"].startswith(("hypocenter diagnostic", "hypocenter INC-")):
        fs.call("DELETE", f"/api/v1/projects/{pid}/segments/{x['id']}/")
        print(f"    removed segment '{x['name']}' (an earlier run's)")
# an earlier run's experiments (make flagsmith-demo's, which its fix pauses rather than completes): finish them, or
# their old numbers would sit in this incident's window as suspects. Zero the rollout first: Flagsmith keeps a completed
# experiment's variants live (flagsmith/FINDINGS.md, "completing an experiment strands its variant").
st, exps = fs.get(f"/api/v1/environments/{ek}/experiments/")
for e in (exps.get("results", exps) if isinstance(exps, dict) else exps or []):
    if e.get("status") in ("running", "paused", "created"):
        roll = fs.get(f"/api/v1/environments/{ek}/experiments/{e['id']}/")[1].get("experiment_rollout")
        if roll:
            fs.patch(f"/api/v1/environments/{ek}/experiments/{e['id']}/rollout/", {
                "enabled": roll["enabled"], "rollout_percentage": roll["rollout_percentage"],
                "feature_state_value": roll["feature_state_value"],
                "multivariate_feature_state_values": [{"multivariate_feature_option": m["multivariate_feature_option"],
                                                       "percentage_allocation": 0} for m in roll["multivariate_feature_state_values"]]})
        fs.post(f"/api/v1/environments/{ek}/experiments/{e['id']}/complete/")
        print(f"    completed experiment {e['id']} (an earlier run's)")
wait("shop traffic", lambda: prom("sum(rate(checkout_requests_total[20s]))") > 1, every=3)
wait("a quiet baseline (nothing firing, errors under 2%)", lambda: not firing() and max(error_rates().values()) < 0.02,
     every=5, show=lambda: f"{time.time() - t0:4.0f}s settling: error rates {error_rates()}, firing {firing()}")
post(f"{HYPO}/api/reset", {})
before = {i["id"] for i in get(f"{HYPO}/api/{TENANT}/incidents?status=open") or []}
print(f"    {prom('sum(rate(checkout_requests_total[20s]))'):.1f} checkouts/s, error rates {error_rates()}")

# 1. a person turns the flag on for everyone --------------------------------------------------------------------
say(1, f"a person turns `{FLAG}` on for everyone, in Flagsmith: no experiment, the way most flags go out")
flag_state(True)
rollout_at = time.time()

# 2. it breaks; Hypocenter opens the incident and offers a test beside the fix ----------------------------------
say(2, "watching: errors climb, Alertmanager pages, Hypocenter investigates")
new = wait("an incident", lambda: next((i for i in get(f"{HYPO}/api/{TENANT}/incidents?status=open") or []
                                        if i["id"] not in before and i.get("source") == "alertmanager"), None),
           every=5, show=lambda: f"{time.time() - t0:4.0f}s error rates {error_rates()}, firing {firing()}")
inc = new["id"]
diag = wait("the diagnostic split offered", lambda: next((a for a in incident(inc).get("actions") or []
                                                         if a["kind"] == "diagnostic_split"), None), every=2, limit=time.time() - t0 + 90)
gate = get(f"{HYPO}/api/{TENANT}/incidents/{inc}/gate")
g9 = next((c for c in gate.get("checks") or [] if c["id"] == "G9"), {})
print(f"    {inc}: {new['title']} ({time.time() - rollout_at:.0f} s after the rollout)")
print(f"    verdict: {gate.get('verdict')} | leader {gate.get('leader')} | G9: {g9.get('detail')}")
print(f"    offered beside the fix: {diag['summary']}")

# 3. a person approves the test ------------------------------------------------------------------------------------
say(3, "the on-call engineer approves the test (the fix waits)")
time.sleep(40)          # reading the case; also lets the "before" window lie wholly after the rollout
r = approve(diag["id"], inc)
d = r.get("diagnostic") or {}
print(f"    {diag['id']}: {r.get('status')} | {d.get('how') or d.get('reason')} | served {d.get('served')}")
if not d.get("applied"):
    raise SystemExit(f"the split didn't land: {r}")

# 4. the measurement ---------------------------------------------------------------------------------------------
say(4, "half the users have the flag off; Hypocenter measures the error rate before and during, from Prometheus")
done = wait("the test's result", lambda: next((a for a in incident(inc).get("actions") or []
                                               if a["id"] == diag["id"] and (a.get("diag") or {}).get("result")), None),
            every=10, show=lambda: f"{time.time() - t0:4.0f}s error rates {error_rates()}, firing {firing()}")
res = done["diag"]["result"]
print(f"    {done['verification']}")
gate = wait("the second verdict", lambda: (lambda gt: gt if any("diagnostic" in (c.get("detail") or "")
                                                                for c in gt.get("checks") or [] if c["id"] == "G9") else None)(
    get(f"{HYPO}/api/{TENANT}/incidents/{inc}/gate")), every=3, limit=time.time() - t0 + 120)
g9 = next(c for c in gate["checks"] if c["id"] == "G9")
print(f"    verdict now: {gate['verdict']} | {gate['passed']}/{gate['total']} | G9: {g9['detail']}")
if res["verdict"] != "worse":
    say("done", "the test didn't convict the flag: the split is down and the verdict stays on timing")
    raise SystemExit(0)

# 5. a person approves the fix -----------------------------------------------------------------------------------
say(5, "convicted: the on-call engineer approves the fix")
case = incident(inc)
fix = next(a for a in case.get("actions") or [] if a["kind"] == "disable_flag" and a["status"] == "proposed")
last_alert = max([a["at"] for a in case.get("alerts") or []] or [time.time()])
pause = last_alert + 65 - time.time()          # Hypocenter stamps a decision at least a minute after the last alert
if pause > 0 and not MANUAL:
    time.sleep(pause)
dec = approve(fix["id"], inc)
fsr = dec.get("flagsmith") or {}
print(f"    {fix['id']}: {dec.get('status')} | Flagsmith: {fsr.get('how')} | served now {fsr.get('served')} | "
      + (f"diagnostic split removed: {fsr['diagnostic_removed']}" if "diagnostic_removed" in fsr else ""))

# 6. recovery --------------------------------------------------------------------------------------------------
say(6, "watching: the errors stop, Prometheus resolves, Alertmanager reports recovery, Hypocenter verifies")
ok = wait("the fix to be verified", lambda: next((a for a in incident(inc).get("actions") or []
                                                 if a["id"] == fix["id"] and a.get("verified") is True), None),
          every=5, show=lambda: f"{time.time() - t0:4.0f}s error rates {error_rates()}, firing {firing()}")
print(f"    {fix['id']} verified: {ok.get('verification')}")
say("done", f"{inc}: a plain flag, proved guilty during the incident by a diagnostic split, fixed and verified, "
            f"{time.time() - rollout_at:.0f} s after the rollout; only the rollout and two approvals came from outside")
json.dump({"incident": inc, "diagnostic": done, "gate": gate, "fix": dec, "verified": ok, "rollout_to_verified_s": round(time.time() - rollout_at)},
          open("demo_diagnostic.json.cache", "w"), indent=1, default=str)

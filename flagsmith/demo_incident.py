"""The Toggle Wars story, live, against the local self-hosted Flagsmith and the running Hypocenter (kestrel tenant).

  1. Flagsmith: a fresh experiment puts new_payment_flow v2 in front of 20% of users
  2. users: 800 through the official SDK; v2 breaks checkout for ~30% of its users, v1 for ~4%
  3. Flagsmith computes its verdict on the checkout_error metric
  4. monitoring: payments, then checkout, start paging (Alertmanager format) -> Hypocenter opens an incident and
     investigates it: the flag change comes from Flagsmith, G9 reads Flagsmith's verdict
  5. Hypocenter marks the flag unhealthy in Flagsmith (Feature Health) and proposes disable_flag
  6. a person approves -> Hypocenter stops v2 in Flagsmith and checks what users are served
  7. monitoring reports recovery -> the fix is verified and the flag is marked healthy again

    flagsmith/.venv/bin/python flagsmith/demo_incident.py
"""
from __future__ import annotations

import json
import random
import sys
import time
import urllib.request
from datetime import datetime, timezone

from fs import BASE, FS, login

HYPO = "http://localhost:8090"
TENANT = "kestrel"
USERS = int(sys.argv[1]) if len(sys.argv) > 1 else 800
s = json.load(open("state.json.cache"))
ek, pid, fid = s["env_key"], s["project"], s["feature"]
fs = login()


def say(step, text):
    print(f"\n[{step}] {text}")


def hypo(method, path, body=None):
    req = urllib.request.Request(HYPO + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:500]


iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")  # noqa: E731

# 1. a fresh experiment --------------------------------------------------------------------------------------
say(1, "Flagsmith: new_payment_flow v2 goes to 20% of users, as an experiment on checkout_error")
st, exps = fs.get(f"/api/v1/environments/{ek}/experiments/")
for e in exps.get("results", exps):
    if (e["feature"]["id"] if isinstance(e["feature"], dict) else e["feature"]) == fid and e["status"] in ("running", "paused", "created"):
        print("  end earlier experiment", e["id"], e["status"], fs.post(f"/api/v1/environments/{ek}/experiments/{e['id']}/complete/")[0])
st, rows = fs.get(f"/api/v1/environments/{ek}/featurestates/?feature={fid}")
row = next(r for r in rows["results"] if r.get("identity") is None and r.get("feature_segment") is None)
FS(api_key=s["admin_api_key"]).patch(f"/api/v1/environments/{ek}/featurestates/{row['id']}/", {"enabled": True})
st, exp = fs.post(f"/api/v1/environments/{ek}/experiments/", {
    "feature": fid, "name": f"new_payment_flow v2 at 20% ({time.strftime('%H:%M')})",
    "hypothesis": "The v2 payment flow does not increase checkout errors.",
    "metrics": [{"metric": str(s["metric"]), "expected_direction": "not_increase"}],
    "experiment_rollout": {"enabled": True, "rollout_percentage": 100, "feature_state_value": {"type": "string", "value": "v1"},
                           "multivariate_feature_state_values": [{"multivariate_feature_option": s["mv_v2"], "percentage_allocation": 20}]}})
assert st == 201, (st, exp)
st, started = fs.post(f"/api/v1/environments/{ek}/experiments/{exp['id']}/start/")
t_start = time.time()
print("  experiment", exp["id"], started.get("status"), "at", started.get("started_at"))

# 2. users -----------------------------------------------------------------------------------------------------
say(2, f"{USERS} users check out through the Flagsmith SDK")
from flagsmith import EventProcessorConfig, Flagsmith  # noqa: E402

sdk = Flagsmith(environment_key=ek, api_url=f"{BASE}/api/v1/", enable_events=True,
                event_processor_config=EventProcessorConfig(events_api_url=f"{BASE}/api/", flush_interval_seconds=2))
rng, tally = random.Random(int(t_start)), {}
for i in range(USERS):
    uid = f"shopper-{exp['id']}-{i:04d}"
    v = sdk.get_experiment_flag("new_payment_flow", identifier=uid).value
    failed = rng.random() < (0.30 if v == "v2" else 0.04)
    n, x = tally.get(v, (0, 0))
    tally[v] = (n + 1, x + failed)
    if failed:
        sdk.track_event("checkout_error", identifier=uid)
sdk.flush_events()
print("  users, errors:", tally)

# 3. Flagsmith's verdict -----------------------------------------------------------------------------------------
say(3, "Flagsmith computes its verdict")
base = f"/api/v1/environments/{ek}/experiments/{exp['id']}"
time.sleep(3)
print("  refresh", fs.post(base + "/exposures/refresh/")[0], fs.post(base + "/results/refresh/")[0])
for _ in range(60):
    st, res = fs.get(base + "/results/")
    r = res["results"]
    if r.get("payload") and r.get("as_of", "") >= r.get("refresh_requested_at", ""):
        break
    time.sleep(2)
m = (r.get("payload") or {}).get("metrics", [{}])[0]
print("  ", json.dumps({"variants": m.get("variants"), "inference": m.get("inference")}))

# 4. monitoring pages --------------------------------------------------------------------------------------------
say(4, "monitoring: payments then checkout start paging; Hypocenter opens an incident and investigates")
now = time.time()
t_pay = t_start + 0.5 * (now - t_start)     # the errors start after v2 reached users: payments first, then checkout
t_chk = t_start + 0.75 * (now - t_start)
alerts = [
    {"labels": {"alertname": "PaymentsErrors", "service": "payments", "severity": "critical"},
     "annotations": {"summary": "payments 5xx 27% on the v2 provider path"}, "startsAt": iso(t_pay), "fingerprint": f"tw-pay-{exp['id']}"},
    {"labels": {"alertname": "CheckoutErrors", "service": "checkout", "severity": "critical"},
     "annotations": {"summary": "checkout failures 6% (SLO 1%)"}, "startsAt": iso(t_chk), "fingerprint": f"tw-chk-{exp['id']}"},
]
st, out = hypo("POST", f"/api/{TENANT}/alerts/alertmanager", {"status": "firing", "alerts": alerts})
print("  ", st, json.dumps({k: out.get(k) for k in ("opened", "investigations")} if isinstance(out, dict) else out)[:700])
inc = out["opened"][0]

st, gate = hypo("GET", f"/api/{TENANT}/incidents/{inc}/gate")
print(f"  verdict: {gate['verdict']} | leader {gate['leader']} | {gate['passed']}/{gate['total']}")
print("   G9:", next(c["detail"] for c in gate["checks"] if c["id"] == "G9"))

# 5. Feature Health ------------------------------------------------------------------------------------------------
say(5, "Flagsmith Feature Health for new_payment_flow")
st, ev = fs.get(f"/api/v1/projects/{pid}/feature-health/events/")
last = max((ev.get("results", ev) if isinstance(ev, dict) else ev), key=lambda e: e["created_at"])
print("  ", last["type"], "|", last["reason"]["text_blocks"][0]["title"], "|", last["reason"]["text_blocks"][0]["text"][:300])
st, acts = hypo("GET", f"/api/{TENANT}/incidents/{inc}")
actions = [a for a in (acts.get("actions") or []) if a["status"] == "proposed"] if isinstance(acts, dict) else []
if not actions:
    st, acts = hypo("GET", f"/api/{TENANT}/incidents/{inc}/case")
    actions = [a for a in (acts.get("actions") or []) if a.get("status") == "proposed"] if isinstance(acts, dict) else []
print("  proposed:", [(a["id"], a["kind"], a.get("summary")) for a in actions])

# 6. approval ------------------------------------------------------------------------------------------------------
say(6, "a person approves; Hypocenter stops v2 in Flagsmith and checks what users are served")
aid = next(a["id"] for a in actions if a["kind"] == "disable_flag")
wait = t_chk + 65 - time.time()     # Hypocenter stamps a decision at least a minute after the last alert
if wait > 0:
    print(f"  (the on-call engineer reads the case file: {wait:.0f} s)")
    time.sleep(wait)
st, dec = hypo("POST", f"/api/{TENANT}/actions/{aid}", {"approve": True, "who": "priya"})
print("  ", st, json.dumps({k: dec.get(k) for k in ("status", "flagsmith", "applied")} if isinstance(dec, dict) else dec)[:900])

# 7. recovery: monitoring sees what users get now, not what Hypocenter says it did ----------------------------------
say(7, "300 more users check out; monitoring reports recovery only if checkout really recovered")
after = {}
for i in range(300):
    v = sdk.get_identity_flags(f"after-fix-{exp['id']}-{i:04d}").get_flag("new_payment_flow").value
    after[v] = after.get(v, 0) + 1
print("  users now served:", after)
if after.get("v2"):
    print("  v2 is still served: checkout is still failing, so monitoring reports nothing. Stopping here.")
    raise SystemExit(1)
end = time.time()
st, rec = hypo("POST", f"/api/{TENANT}/alerts/alertmanager", {"status": "resolved", "alerts": [
    {**a, "status": "resolved", "endsAt": iso(end)} for a in alerts]})
print("  ", st, json.dumps({k: rec.get(k) for k in ("reverified", "flagsmith_health")} if isinstance(rec, dict) else rec)[:900])
st, ev = fs.get(f"/api/v1/projects/{pid}/feature-health/events/")
evs = sorted((ev.get("results", ev) if isinstance(ev, dict) else ev), key=lambda e: e["created_at"], reverse=True)
print("  Feature Health, newest first:", [(e["type"], e["reason"]["text_blocks"][0]["title"]) for e in evs[:2]])
json.dump({"incident": inc, "gate": gate, "decision": dec, "recovery": rec}, open("demo_run.json.cache", "w"), indent=1, default=str)

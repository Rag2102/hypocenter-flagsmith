"""The four-way test, live: two flags on for everyone that break only together, found by splitting the users.

Run with the Flagsmith demo up (make flagsmith-up) and the shop started with the pair bug:
    V2_BUG=pair docker compose -f flagsmith/docker-compose.shop.yml -p hypo-shop up -d --build
  1. no experiments; Hypocenter's demo graph rebuilt; a quiet baseline
  2. new_payment_flow v2 on for everyone, then (5 s later) the new pay button label on for everyone: every checkout
     fails, and there is no experiment for either flag, so neither is convicted and the four groups don't exist
  3. the alerts open an incident; Hypocenter proposes the four-way test (interaction_split)
  4. a person approves it (this script, as `ade`): each flag off for a random half, independently
  5. while it runs, the failure rate drops to about a quarter (only the "both on" group still fails)
  6. the watchdog measures the four groups when the window ends, takes both splits down, records the verdict and
     proposes the fix: the later flag off
Then both flags are put back as they were (v1, "Pay now").

    flagsmith/.venv/bin/python flagsmith/pair_test.py
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request

from fs import login

HYPO, PROM, TENANT = "http://localhost:8090", "http://localhost:9090", "kestrel"
s = json.load(open("state.json.cache"))
ek, pid = s["env_key"], s["project"]
FLAGS = {"new_payment_flow": (s["feature"], "v2", "v1"), "checkout_copy_v2": (s["copy_feature"], "Complete secure checkout", "Pay now")}
fs = login()
t0 = time.time()


def say(step, text):
    print(f"\n[{step}] {time.time() - t0:5.0f}s  {text}", flush=True)


def call(method, path, body=None):
    req = urllib.request.Request(HYPO + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"null")


def prom(q):
    with urllib.request.urlopen(f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": q}), timeout=10) as r:
        res = json.loads(r.read())["data"]["result"]
    return float(res[0]["value"][1]) if res else 0.0


def fail_rate(window="30s"):
    tot = prom(f"sum(rate(checkout_requests_total[{window}]))")
    return prom(f'sum(rate(checkout_requests_total{{outcome="error"}}[{window}]))') / tot if tot else 0.0


def wait(what, cond, limit, every=5):
    end = time.time() + limit
    while time.time() < end:
        out = cond()
        if out:
            return out
        time.sleep(every)
    raise SystemExit(f"gave up waiting for {what}")


def set_flag(key, value):
    fid = FLAGS[key][0]
    st, states = fs.get(f"/api/v1/environments/{ek}/featurestates/?feature={fid}")
    row = next(r for r in states.get("results", states) if not r.get("feature_segment") and not r.get("identity"))
    st, out = fs.patch(f"/api/v1/environments/{ek}/featurestates/{row['id']}/",
                       {"enabled": True, "feature_state_value": value})
    assert st < 400, (st, out)


# 0. a clean start --------------------------------------------------------------------------------------------------
say(0, "no experiments, a fresh demo graph, a quiet baseline")
st, exps = fs.get(f"/api/v1/environments/{ek}/experiments/")
for e in exps.get("results", []):
    if e["status"] in ("running", "paused", "created"):
        full = fs.get(f"/api/v1/environments/{ek}/experiments/{e['id']}/")[1]
        roll = full.get("experiment_rollout")
        if roll:
            fs.patch(f"/api/v1/environments/{ek}/experiments/{e['id']}/rollout/", {
                "enabled": roll["enabled"], "rollout_percentage": roll["rollout_percentage"],
                "feature_state_value": roll["feature_state_value"],
                "multivariate_feature_state_values": [{"multivariate_feature_option": m["multivariate_feature_option"],
                                                       "percentage_allocation": 0} for m in roll["multivariate_feature_state_values"]]})
        st_c, _ = fs.post(f"/api/v1/environments/{ek}/experiments/{e['id']}/complete/")
        if st_c >= 400:
            fs.post(f"/api/v1/environments/{ek}/experiments/{e['id']}/complete/", {"rollout_decision": "control"})
        print(f"    completed experiment {e['id']}")
for key, (_, _, old) in FLAGS.items():
    set_flag(key, old)
call("POST", "/api/reset", {})
wait("a quiet baseline", lambda: fail_rate() < 0.02, 300)
print(f"    checkout failure rate {fail_rate():.1%}")

# 1. both flags on for everyone (a person, twice) ---------------------------------------------------------------------
say(1, "new_payment_flow v2 on for everyone; 5 s later, the new pay button label on for everyone")
set_flag("new_payment_flow", "v2")
time.sleep(5)
set_flag("checkout_copy_v2", "Complete secure checkout")
wait("checkouts failing", lambda: fail_rate() > 0.5, 180)
print(f"    checkout failure rate {fail_rate():.1%}: each change alone was harmless; together every checkout fails")

# 2. the incident and the proposed test ------------------------------------------------------------------------------
say(2, "the alerts open an incident; Hypocenter proposes the four-way test")


def proposed_test():
    for inc in call("GET", f"/api/{TENANT}/incidents") or []:
        if inc.get("status") != "open":
            continue
        d = call("GET", f"/api/{TENANT}/incidents/{inc['id']}")
        for a in d.get("actions") or []:
            if a["kind"] == "interaction_split" and a["status"] == "proposed":
                return inc["id"], a
    return None


def proposed_or_look_again():
    """The first verdict can come before the second flag change reaches the graph; a person then asks Hypocenter to
    look again (Run the agents in the case file), which is what this does after a minute."""
    got = proposed_test()
    if not got and time.time() - asked[0] > 60:
        for inc in call("GET", f"/api/{TENANT}/incidents") or []:
            if inc.get("status") == "open" and inc.get("source") == "alertmanager":
                call("POST", f"/api/{TENANT}/incidents/{inc['id']}/investigate")
                print(f"    asked Hypocenter to look at {inc['id']} again")
        asked[0] = time.time()
    return got


asked = [time.time()]
inc, test = wait("the four-way test to be proposed", proposed_or_look_again, 420, every=10)
print(f"    {inc}: {test['id']} {test['summary']}")
print(f"    why: {test.get('reason')}")

# 3. a person approves it --------------------------------------------------------------------------------------------
say(3, "ade approves the test: each flag off for a random half of users, independently")
call("POST", f"/api/{TENANT}/actions/{test['id']}", {"approve": True, "who": "ade"})
time.sleep(75)
during = fail_rate("45s")
print(f"    checkout failure rate while it runs: {during:.1%} (only 'both on', about a quarter of users, should still fail)")
st, segs = fs.get(f"/api/v1/projects/{pid}/segments/?q=hypocenter")
live = [x["name"] for x in segs.get("results", [])]
print(f"    Flagsmith segments now: {live}")

# 4. the watchdog measures it ----------------------------------------------------------------------------------------
say(4, "the watchdog measures the four groups when the window ends")


def judged():
    d = call("GET", f"/api/{TENANT}/incidents/{inc}")
    a = next(a for a in d["actions"] if a["id"] == test["id"])
    return (a, d) if a.get("verified") is not None else None


a, d = wait("the test to be measured", judged, 420, every=10)
print(f"    {a.get('verification')}")
st, segs = fs.get(f"/api/v1/projects/{pid}/segments/?q=hypocenter")
print(f"    Flagsmith segments after: {[x['name'] for x in segs.get('results', [])]}")
for x in d["actions"]:
    if x["kind"] == "disable_flag" and x["status"] == "proposed":
        print(f"    proposed fix: {x['summary']} | {(x.get('reason') or '')[:160]}")

# 5. put both flags back ---------------------------------------------------------------------------------------------
say(5, "both flags back as they were")
for key, (_, _, old) in FLAGS.items():
    set_flag(key, old)
print(f"\n    done in {time.time() - t0:.0f}s")

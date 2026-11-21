"""The Toggle Wars story, live, with nothing scripted but the shoppers.

Running (docker-compose.shop.yml): checkout -> payments -> provider, shoppers checking out all the time, Prometheus
scraping both services, Alertmanager paging Hypocenter. payments reads `new_payment_flow` through the Flagsmith SDK;
its v2 path has a real bug (a units typo in the new provider client's timeout).

This script does two things a person would do and otherwise only watches:
  1. starts the Flagsmith experiment that puts v2 in front of 20% of shoppers
  2. approves the fix Hypocenter proposes (after a minute, the time a person takes to read the case)
Everything else happens on its own: Prometheus sees errors, Alertmanager pages, Hypocenter investigates (refreshing
Flagsmith's results), marks the flag unhealthy, the fix stops v2 in Flagsmith, the errors stop, Prometheus resolves,
Alertmanager sends the recovery, Hypocenter verifies it and marks the flag healthy.

    flagsmith/.venv/bin/python flagsmith/demo_incident.py
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request

from fs import login

HYPO, PROM, AM = "http://localhost:8090", "http://localhost:9090", "http://localhost:9093"
TENANT = "kestrel"
ARGS = sys.argv[1:]
CANARY = "canary" in ARGS          # one flag at 5%: monitoring stays quiet, the guardrail watchdog catches it
LIMIT_S = next((int(a) for a in ARGS if a.isdigit()), 600)
s = json.load(open("state.json.cache"))
ek, pid, fid = s["env_key"], s["project"], s["feature"]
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
        with urllib.request.urlopen(req, timeout=120) as r:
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


def wait(what, cond, limit=LIMIT_S, every=5, show=None):
    while time.time() - t0 < limit:
        out = cond()
        if out:
            return out
        if show:
            print("   ", show(), flush=True)
        time.sleep(every)
    raise SystemExit(f"gave up waiting for {what}")


def open_incidents():
    r = get(f"{HYPO}/api/{TENANT}/incidents?status=open")
    return r if isinstance(r, list) else []


# 0. a healthy baseline -------------------------------------------------------------------------------------------
say(0, "the shop is running: shoppers check out through checkout -> payments -> provider")
wait("shop traffic", lambda: prom("sum(rate(checkout_requests_total[20s]))") > 1, every=3)
print(f"    {prom('sum(rate(checkout_requests_total[20s]))'):.1f} checkouts/s, error rates {error_rates()}, firing {firing()}")
FLAGS = {fid: "new_payment_flow", s["copy_feature"]: "checkout_copy_v2"}
st, exps = fs.get(f"/api/v1/environments/{ek}/experiments/")
for e in exps.get("results", exps):
    if (e["feature"]["id"] if isinstance(e["feature"], dict) else e["feature"]) in FLAGS and e["status"] in ("running", "paused", "created"):
        # Zero the rollout before completing: Flagsmith keeps a completed experiment's variants live and then refuses
        # to change them (flagsmith/FINDINGS.md, "completing an experiment strands its variant").
        full = fs.get(f"/api/v1/environments/{ek}/experiments/{e['id']}/")[1]
        roll = full.get("experiment_rollout")
        if roll:
            fs.patch(f"/api/v1/environments/{ek}/experiments/{e['id']}/rollout/", {
                "enabled": roll["enabled"], "rollout_percentage": roll["rollout_percentage"],
                "feature_state_value": roll["feature_state_value"],
                "multivariate_feature_state_values": [{"multivariate_feature_option": m["multivariate_feature_option"],
                                                       "percentage_allocation": 0} for m in roll["multivariate_feature_state_values"]]})
        fs.post(f"/api/v1/environments/{ek}/experiments/{e['id']}/complete/")
wait("a quiet baseline (nothing firing, errors under 2%)",
     lambda: not firing() and max(error_rates().values()) < 0.02, every=5,
     show=lambda: f"{time.time() - t0:4.0f}s settling: error rates {error_rates()}, firing {firing()}")
# A clean incident list: alerts left over from an earlier run would otherwise open (or already have opened) an
# incident that this run's alerts attach to. POST /api/reset rebuilds the demo graphs (the Kestrel seed).
post(f"{HYPO}/api/reset", {})
before = {i["id"] for i in open_incidents()}

# 1. two rollouts (a person) ----------------------------------------------------------------------------------------


def experiment(feature, option, control, pct, name, hypothesis):
    st, exp = fs.post(f"/api/v1/environments/{ek}/experiments/", {
        "feature": feature, "name": f"{name} ({time.strftime('%H:%M')})", "hypothesis": hypothesis,
        "metrics": [{"metric": str(s["metric"]), "expected_direction": "not_increase"}],
        "experiment_rollout": {"enabled": True, "rollout_percentage": 100,
                               "feature_state_value": {"type": "string", "value": control},
                               "multivariate_feature_state_values": [{"multivariate_feature_option": option, "percentage_allocation": pct}]}})
    assert st == 201, (st, exp)
    st, started = fs.post(f"/api/v1/environments/{ek}/experiments/{exp['id']}/start/")
    print(f"    experiment {exp['id']} {started.get('status')} at {started.get('started_at')}")
    return exp, started


if CANARY:
    say(1, "a person asks Hypocenter: roll out new_payment_flow v2 to 5%, guarded (the guarded_rollout tool)")
    out = post(f"{HYPO}/api/{TENANT}/flagsmith/rollouts", {"flag": "new_payment_flow", "percent": 5})
    if not out.get("started"):
        raise SystemExit(f"guarded rollout refused: {out}")
    pre = out["preflight"]
    print(f"    preflight on {out['service']}: {pre['decision']} | {pre['headline']}")
    for r in pre["reasons"][:3]:
        print(f"      - {r[:150]}")
    print(f"    Flagsmith experiment {out['experiment']} started: {out['variant']} for {out['percent']:g}%, "
          f"guardrail {out['guardrail']} must not increase")
    exp, started = {"id": out["experiment"]}, {"started_at": out["started_at"]}
else:
    say(1, "Flagsmith: payments' new_payment_flow v2 goes to 20% of shoppers")
    exp, started = experiment(fid, s["mv_v2"], "v1", 20, "new_payment_flow v2 at 20%",
                              "The v2 payment flow does not increase checkout errors.")
    time.sleep(5)
    say(1, "Flagsmith: 5 s later, checkout's pay-button label test starts, 50/50 (the newest change, on the failing service)")
    copy_exp, _ = experiment(s["copy_feature"], s["copy_mv_v2"], "Pay now", 50, "checkout_copy_v2 label test",
                             "The new pay-button label does not increase checkout errors.")

# 2. monitoring pages, Hypocenter investigates (nobody touches anything) ------------------------------------------
seen = {"max_error": 0.0, "paged": set()}


def watch_line():
    r = error_rates()
    seen["max_error"] = max(seen["max_error"], *r.values())
    seen["paged"] |= set(firing())
    wd = get(f"{HYPO}/api/{TENANT}/flagsmith/watchdog")
    return (f"{time.time() - t0:4.0f}s error rates {r}, monitoring firing {sorted(firing())}, "
            f"watchdog raised {[x['flag'] + ' ' + x['arm'] for x in wd.get('raised') or []]}")


if CANARY:
    say(2, "watching: the overall error rate stays under every paging threshold; the watchdog reads Flagsmith")
else:
    say(2, "watching: Prometheus sees it, Alertmanager pages Hypocenter, Hypocenter investigates")
new = wait("an incident in Hypocenter", lambda: next((i for i in open_incidents() if i["id"] not in before), None),
           show=watch_line)
if CANARY:
    wd = get(f"{HYPO}/api/{TENANT}/flagsmith/watchdog")
    print(f"    monitoring: highest error rate {seen['max_error']:.1%}, pages: {sorted(seen['paged']) or 'none'}")
    print(f"    watchdog: {new['title']}")
inc = new["id"]
print(f"    {inc} opened: {new['title']}")
# The incident exists before its investigation ends (Hypocenter opens it, then investigates in the same request):
# wait for the investigation to be saved, or the gate would be read before Flagsmith's results are in.
wait("the investigation", lambda: (get(f"{HYPO}/api/{TENANT}/incidents/{inc}").get("investigations") or None), every=2)
gate = get(f"{HYPO}/api/{TENANT}/incidents/{inc}/gate")
print(f"    verdict: {gate['verdict']} | leader {gate['leader']} | {gate['passed']}/{gate['total']}")
print("    G9:", next((c["detail"] for c in gate["checks"] if c["id"] == "G9"), None))
for row in gate.get("sweep") or []:
    print(f"    suspect {row['label']:<44} {row['status']:<10} {'fails ' + ', '.join(row['failed']) if row['failed'] else ''}")
decoy = next((r for r in gate.get("sweep") or [] if "checkout_copy_v2" in (r.get("detail") or "")), None)
if decoy:
    print("    the decoy:", decoy["detail"][:400])

# 3. Feature Health -------------------------------------------------------------------------------------------------
say(3, "Flagsmith Feature Health for new_payment_flow")
started_iso = started.get("started_at") or ""


def health_since():
    st, ev = fs.get(f"/api/v1/projects/{pid}/feature-health/events/")
    evs = [e for e in (ev.get("results", ev) if isinstance(ev, dict) else ev) if e["created_at"] > started_iso]
    return sorted(evs, key=lambda e: e["created_at"], reverse=True)


evs = wait("Feature Health", health_since, every=2, limit=time.time() - t0 + 30)
print("   ", evs[0]["type"], "|", evs[0]["reason"]["text_blocks"][0]["title"])

# 4. a person approves -----------------------------------------------------------------------------------------------
say(4, "the on-call engineer reads the case and approves the fix")
case = get(f"{HYPO}/api/{TENANT}/incidents/{inc}")
actions = [a for a in (case.get("actions") or []) if a.get("status") == "proposed"]
aid = next(a["id"] for a in actions if a["kind"] == "disable_flag")
last_alert = max([a["at"] for a in case.get("alerts") or []] or [time.time()])
pause = last_alert + 65 - time.time()          # Hypocenter stamps a decision at least a minute after the last alert
if pause > 0:
    print(f"    (reading the case file: {pause:.0f} s)")
    time.sleep(pause)
now_case = get(f"{HYPO}/api/{TENANT}/incidents/{inc}")
if now_case.get("symptom") != new.get("symptom"):
    # the failure climbed (the watchdog caught it on payments, then checkout paged): Hypocenter looked again
    wait("the second look", lambda: len(get(f"{HYPO}/api/{TENANT}/incidents/{inc}").get("investigations") or []) >= 2, every=2, limit=time.time() - t0 + 60)
    gate = get(f"{HYPO}/api/{TENANT}/incidents/{inc}/gate")
    print(f"    the failure climbed: symptom {new.get('symptom')} -> {now_case.get('symptom')}; Hypocenter looked again")
    print(f"    verdict now: {gate['verdict']} | leader {gate['leader']} | {gate['passed']}/{gate['total']}")
    for row in gate.get("sweep") or []:
        print(f"    suspect {row['label']:<44} {row['status']:<10} {'fails ' + ', '.join(row['failed']) if row['failed'] else ''}")
    actions = [a for a in (now_case.get("actions") or []) if a.get("status") == "proposed"] or actions
    aid = next(a["id"] for a in actions if a["kind"] == "disable_flag")
dec = post(f"{HYPO}/api/{TENANT}/actions/{aid}", {"approve": True, "who": "ade"})
fsr = dec.get("flagsmith") or {}
print(f"    {aid}: {dec.get('status')} | Flagsmith: {fsr.get('how')} | served now {fsr.get('served')} | "
      f"{(dec.get('applied') or {}).get('state')}: {(dec.get('applied') or {}).get('detail')}")

# 5. recovery, as monitoring sees it ---------------------------------------------------------------------------------
say(5, "watching: nobody gets v2 any more, so the watchdog resolves its alert and Hypocenter verifies the fix" if CANARY
    else "watching: the errors stop, Prometheus resolves, Alertmanager reports recovery, Hypocenter verifies")


def verified():
    a = next((x for x in get(f"{HYPO}/api/{TENANT}/incidents/{inc}").get("actions") or [] if x["id"] == aid), {})
    return a if a.get("verified") is True else None


done = wait("the fix to be verified", verified, every=5,
            show=lambda: f"{time.time() - t0:4.0f}s error rates {error_rates()}, firing {firing()}")
print(f"    {aid} verified: {done.get('verification')}")
time.sleep(2)
st, ev = fs.get(f"/api/v1/projects/{pid}/feature-health/events/")
evs = sorted((ev.get("results", ev) if isinstance(ev, dict) else ev), key=lambda e: e["created_at"], reverse=True)
print("    Feature Health, newest first:", [(e["type"], e["reason"]["text_blocks"][0]["title"]) for e in evs[:2]])
say("done", f"{inc}: from the rollout to a verified recovery; only the shoppers, the rollout and the approval came from outside")
json.dump({"incident": inc, "gate": gate, "decision": dec, "verified": done}, open("demo_run.json.cache", "w"), indent=1, default=str)

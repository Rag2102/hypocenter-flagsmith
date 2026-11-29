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
    flagsmith/.venv/bin/python flagsmith/demo_incident.py canary            # 5%: the watchdog catches it
    flagsmith/.venv/bin/python flagsmith/demo_incident.py canary autostop   # and a standing approval stops it
    flagsmith/.venv/bin/python flagsmith/demo_incident.py ramp              # a clean canary taken 5% -> 20%
    flagsmith/.venv/bin/python flagsmith/demo_incident.py segment           # one country fails: fixed for it only
                                                                             # (make flagsmith-segment: V2_BUG=currency,
                                                                             # per-country alert rules)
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
MANUAL = "manual" in ARGS          # you click Approve in the app (for filming) instead of the script
CANARY = "canary" in ARGS          # one flag at 5%: monitoring stays quiet, the guardrail watchdog catches it
AUTOSTOP = "autostop" in ARGS      # with canary: a standing approval stops it, no person in the loop (two thresholds)
RAMP = "ramp" in ARGS              # a harmless flag's clean canary, taken one step up (5% -> 20%) after its guardrail
DRIFT = "drift" in ARGS            # the kill switch that doesn't kill, found by the drift audit
SEGMENT = "segment" in ARGS        # v2 breaks yen charges only: Japan pages, the fix is for Japan only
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
        # newer Flagsmith (cloud, and self-hosted 2.295+) needs a rollout decision to complete: keep control
        st_c, out_c = fs.post(f"/api/v1/environments/{ek}/experiments/{e['id']}/complete/")
        if st_c >= 400:
            st_c, out_c = fs.post(f"/api/v1/environments/{ek}/experiments/{e['id']}/complete/", {"rollout_decision": "control"})
        if st_c >= 400:
            raise SystemExit(f"could not complete an earlier run's experiment {e['id']}: {st_c} {out_c}")
        print(f"    completed experiment {e['id']} (an earlier run's)")
st, segs = fs.get(f"/api/v1/projects/{pid}/segments/?q=hypocenter")
for x in (segs.get("results", []) if isinstance(segs, dict) else []):
    if x["name"].startswith("hypocenter INC-"):
        fs.call("DELETE", f"/api/v1/projects/{pid}/segments/{x['id']}/")
        print(f"    removed segment '{x['name']}' (an earlier run's fix)")
wait("a quiet baseline (nothing firing, errors under 2%)",
     lambda: not firing() and max(error_rates().values()) < 0.02, every=5,
     show=lambda: f"{time.time() - t0:4.0f}s settling: error rates {error_rates()}, firing {firing()}")
# A clean incident list: alerts left over from an earlier run would otherwise open (or already have opened) an
# incident that this run's alerts attach to. POST /api/reset rebuilds the demo graphs (the Kestrel seed).
post(f"{HYPO}/api/reset", {})
before = {i["id"] for i in open_incidents()}

if RAMP:
    say(1, "a person asks Hypocenter: roll out checkout_copy_v2 (the new pay-button label) to 5%, guarded")
    out = post(f"{HYPO}/api/{TENANT}/flagsmith/rollouts", {"flag": "checkout_copy_v2", "percent": 5})
    if not out.get("started"):
        raise SystemExit(f"guarded rollout refused: {out}")
    print(f"    Flagsmith experiment {out['experiment']} started: {out['variant']} for 5%, guardrail {out['guardrail']}")
    say(2, "watching the guardrail until Hypocenter says the next step is safe")

    def ready():
        st = get(f"{HYPO}/api/{TENANT}/flagsmith/rollouts/checkout_copy_v2")
        nxt = st.get("next_step") or {}
        print(f"    {time.time() - t0:4.0f}s next step {nxt.get('next')}%: "
              f"{'ready' if nxt.get('ready') else '; '.join(nxt.get('why') or ['?'])}", flush=True)
        return st if nxt.get("ready") else None
    st = wait("a clean guardrail", ready, every=15, limit=time.time() - t0 + 420)
    v = (st.get("next_step") or {}).get("guardrail") or {}
    print(f"    guardrail ({v.get('metric')}): {(v.get('arm_rate') or 0):.1%} vs {(v.get('control_rate') or 0):.1%} without it "
          f"(n {v.get('arm_n')} and {v.get('control_n')}): {v.get('verdict')}")
    say(3, "a person approves the next step (the ramp_rollout tool)")
    r = post(f"{HYPO}/api/{TENANT}/flagsmith/rollouts/checkout_copy_v2/ramp", {})
    if not r.get("ramped"):
        raise SystemExit(f"ramp refused: {r}")
    print(f"    {r['variant']}: {r['from']:g}% -> {r['to']:g}%; 100 sampled users served now: {r['served']}; "
          f"the step after this: {r['next']}%")
    full = fs.get(f"/api/v1/environments/{ek}/experiments/{out['experiment']}/")[1]
    print("    Flagsmith says:", [(m["multivariate_feature_option"], m["percentage_allocation"])
                                  for m in (full.get("experiment_rollout") or {}).get("multivariate_feature_state_values") or []])
    say("done", "a guarded rollout taken one step up on a clean guardrail; the next step waits for fresh numbers")
    raise SystemExit(0)

if AUTOSTOP:
    sa = post(f"{HYPO}/api/{TENANT}/standing", {"kind": "disable_flag", "service": "payments", "who": "ade", "uses": 1, "days": 1})
    print(f"    standing approval {sa.get('id')}: ade lets Hypocenter turn flags off on payments once, without paging, "
          f"when the case is proven and the canary is small with overwhelming evidence")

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


if DRIFT:
    def audit_now():
        d = post(f"{HYPO}/api/{TENANT}/flagsmith/drift", {})
        print(f"    audited {d.get('flags')} flags against {d.get('sample')} sampled users "
              f"(configuration read through {d.get('configuration_via')})")
        for f in d.get("findings") or []:
            print(f"    DRIFT  {f['headline']}\n           configured: {f['configured']}; served: {f['served']}")
            for c, x in zip(f["causes"], f["fixes"]):
                print(f"           cause: {c}\n           fix:   {x}")
        if not d.get("findings"):
            print("    no drift: every flag serves what its configuration says")
        return d
    say(1, "a person starts an A/B test on checkout's pay-button label, 50/50, in Flagsmith")
    exp, _ = experiment(s["copy_feature"], s["copy_mv_v2"], "Pay now", 50, "checkout_copy_v2 label test",
                        "The new pay-button label does not increase checkout errors.")
    say(2, "the label looks wrong to someone, so they hit the kill switch: checkout_copy_v2 off, in the environment")
    st, states = fs.get(f"/api/v1/environments/{ek}/featurestates/?feature={s['copy_feature']}")
    row = next(x for x in states.get("results", states) if x.get("identity") is None and x.get("feature_segment") is None)
    fs.patch(f"/api/v1/environments/{ek}/featurestates/{row['id']}/", {"enabled": False})
    print("    Flagsmith's flag page now says: off")
    say(3, "Hypocenter's drift audit: the configuration against what users actually get")
    audit_now()
    say(4, "putting it back: v2 to 0% in the experiment, complete it, the flag on again")
    full = fs.get(f"/api/v1/environments/{ek}/experiments/{exp['id']}/")[1]
    roll = full["experiment_rollout"]
    fs.patch(f"/api/v1/environments/{ek}/experiments/{exp['id']}/rollout/", {
        "enabled": roll["enabled"], "rollout_percentage": roll["rollout_percentage"], "feature_state_value": roll["feature_state_value"],
        "multivariate_feature_state_values": [{"multivariate_feature_option": m["multivariate_feature_option"],
                                               "percentage_allocation": 0} for m in roll["multivariate_feature_state_values"]]})
    fs.post(f"/api/v1/environments/{ek}/experiments/{exp['id']}/complete/")
    fs.patch(f"/api/v1/environments/{ek}/featurestates/{row['id']}/", {"enabled": True})
    audit_now()
    say("done", "the kill switch that doesn't kill, found by comparing the configuration with what users get")
    raise SystemExit(0)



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
elif SEGMENT:
    say(1, "Flagsmith: payments' new_payment_flow v2 goes to 20% of shoppers, in every country")
    print("    (this run's v2 sends amounts in minor units: right for dollars, 100x too much for yen)")
    exp, started = experiment(fid, s["mv_v2"], "v1", 20, "new_payment_flow v2 at 20%",
                              "The v2 payment flow does not increase checkout errors.")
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


def who_and_whom():
    """Who changed the guilty flag (Flagsmith's webhook) and who got it (Flagsmith's identities, by trait)."""
    card = get(f"{HYPO}/api/{TENANT}/incidents/{inc}/flagsmith")
    lead = next((f for f in card.get("flags") or [] if f["role"] == "leader"), None)
    w = (lead or {}).get("changed_by") or {}
    if w.get("who"):
        print(f"    who changed it: {w['who']} ({w['kind']}), from {w['said_by']}; owner {w.get('owner')}")
    elif w:
        print(f"    who changed it: not known: {w.get('why')}")
    a = get(f"{HYPO}/api/{TENANT}/incidents/{inc}/affected")
    if a.get("available"):
        print(f"    who got it: {a['got']} of the {a['sample']} newest identities get {a['flag']} {a['arm']}"
              + (f"; failing: {a['failing']}" if a.get("failing") else ""))
        for t in a.get("traits") or []:
            print(f"      {t['trait']:<9} " + ", ".join(f"{v['value']} {v['got']}/{v['users']}{' FAILING' if v['failing'] else ''}"
                                                   for v in t["values"]))
    elif a.get("why"):
        print(f"    who got it: {a['why']}")


who_and_whom()

# 3. Feature Health -------------------------------------------------------------------------------------------------
say(3, "Flagsmith Feature Health for new_payment_flow")
started_iso = started.get("started_at") or ""


def health_since():
    st, ev = fs.get(f"/api/v1/projects/{pid}/feature-health/events/")
    evs = [e for e in (ev.get("results", ev) if isinstance(ev, dict) else ev) if e["created_at"] > started_iso]
    return sorted(evs, key=lambda e: e["created_at"], reverse=True)


evs = wait("Feature Health", health_since, every=2, limit=time.time() - t0 + 30)
print("   ", evs[0]["type"], "|", evs[0]["reason"]["text_blocks"][0]["title"])

# 4. a person approves (or, with autostop, a standing approval does on overwhelming evidence) -------------------------
if AUTOSTOP:
    say(4, "nobody approves: the standing approval is tried against Flagsmith's numbers (stop only under 1%, at most 10%)")
    shown = set()

    def stopped():
        for x in get(f"{HYPO}/api/{TENANT}/oncall").get("standing") or []:
            for d in x.get("decisions") or []:
                key = (d.get("action"), d.get("fired"), tuple(d.get("reasons") or []))
                if key not in shown:
                    shown.add(key)
                    print(f"    {time.time() - t0:4.0f}s standing approval {x['id']}: "
                          f"{'fired' if d.get('fired') else 'not yet: ' + '; '.join(d.get('reasons') or [])}", flush=True)
        a = next((a for a in get(f"{HYPO}/api/{TENANT}/incidents/{inc}").get("actions") or []
                  if a["kind"] == "disable_flag" and a["status"] == "executed"), None)
        return a
    act = wait("the auto-stop", stopped, every=10, limit=time.time() - t0 + 480)
    aid = act["id"]
    act = wait("the fix to land", lambda: next((a for a in get(f"{HYPO}/api/{TENANT}/incidents/{inc}").get("actions") or []
                                                if a["id"] == aid and a.get("applied")), None), every=2, limit=time.time() - t0 + 60)
    dec = {"status": act["status"], "applied": {"state": act.get("applied"), "detail": act.get("applied_detail")}}
    print(f"    {aid}: executed by {act.get('decided_by')} | {act.get('applied')}: {act.get('applied_detail')}")
    case = None
else:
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
    prop = next((a for a in get(f"{HYPO}/api/{TENANT}/incidents/{inc}").get("actions") or [] if a["id"] == aid), {})
    print(f"    proposed: {prop.get('summary')}")
    if prop.get("segment"):
        print(f"      why only there: {prop['segment']['why']}")
    elif prop.get("widened"):
        print(f"      {prop['widened']}")
    dec = approve(aid, inc)
    fsr = dec.get("flagsmith") or {}
    print(f"    {aid}: {dec.get('status')} | Flagsmith: {fsr.get('how')} | served now {fsr.get('served')} | "
          f"{(dec.get('applied') or {}).get('state')}: {(dec.get('applied') or {}).get('detail')}")
    if fsr.get("outside"):
        o = fsr["outside"]
        print(f"    outside the segment ({o['traits']}): served {o['served']}: they keep v2")
    if fsr.get("widened"):
        print(f"    {fsr['widened']}")

# 5. recovery, as monitoring sees it ---------------------------------------------------------------------------------
say(5, "watching: nobody gets v2 any more, so the watchdog resolves its alert and Hypocenter verifies the fix" if CANARY
    else "watching: the errors stop, Prometheus resolves, Alertmanager reports recovery, Hypocenter verifies")


def verified():
    a = next((x for x in get(f"{HYPO}/api/{TENANT}/incidents/{inc}").get("actions") or [] if x["id"] == aid), {})
    return a if a.get("verified") is True else None


done = wait("the fix to be verified", verified, every=5,
            show=lambda: f"{time.time() - t0:4.0f}s error rates {error_rates()}, firing {firing()}")
print(f"    {aid} verified: {done.get('verification')}")
card = get(f"{HYPO}/api/{TENANT}/incidents/{inc}/flagsmith")
k = card.get("cost") or {}
if k:
    print(f"    what it cost: {k['exposed']} users got {k['arm']}, {k['failed']} failed; with everyone on it about {k['if_everyone']}")
ob = get(f"{HYPO}/api/{TENANT}/incidents/{inc}/obvious")
print(f"    the obvious fix: {ob.get('summary')}")
if ob.get("cost"):
    w = ob["cost"]
    print(f"      while it stood: about {w['added_per_min']} more users a minute failing on {w['metric']} "
          f"({w['exposed_per_min']} a minute got {w['arm']})")
time.sleep(2)
st, tags = fs.get(f"/api/v1/projects/{pid}/tags/")
st, feat = fs.get(f"/api/v1/projects/{pid}/features/{fid}/")
mine = [t for t in (tags.get("results", tags) if isinstance(tags, dict) else tags)
        if t["id"] in (feat.get("tags") or []) and (t.get("description") or "").endswith("(Hypocenter)")]
if mine:
    print(f"    new_payment_flow now remembers in Flagsmith: {mine[-1]['label']}: {mine[-1].get('description')}")
for c in card.get("cleanup") or []:
    print(f"    cleanup proposed {c['id']} for {c.get('owner')}: {'; '.join(c.get('files') or []) or 'no code found'}")
    print("      " + "\n      ".join((c.get("diff") or "").splitlines()[:14]))
time.sleep(2)
st, ev = fs.get(f"/api/v1/projects/{pid}/feature-health/events/")
evs = sorted((ev.get("results", ev) if isinstance(ev, dict) else ev), key=lambda e: e["created_at"], reverse=True)
print("    Feature Health, newest first:", [(e["type"], e["reason"]["text_blocks"][0]["title"]) for e in evs[:2]])
say("done", f"{inc}: from the rollout to a verified recovery; only the shoppers, the rollout and "
           + ("the standing approval granted beforehand came from outside" if AUTOSTOP else "the approval came from outside"))
json.dump({"incident": inc, "gate": gate, "decision": dec, "verified": done}, open("demo_run.json.cache", "w"), indent=1, default=str)

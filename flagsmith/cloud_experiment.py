"""The experiment incident on Flagsmith cloud: G9 with Flagsmith's own numbers, from its managed warehouse.

    make northwind-cloud-experiment        # setup, connect, start, traffic, incident (KEY_FILE as for northwind-cloud)

Same project as `make northwind-cloud` (Northwind Search, prod), two multivariate flags this time, each a real
Flagsmith experiment with a lower-is-better metric:
  search_ranker  (service: search-api) v2 for 20%: the new ranking model times out, 30% of its searches fail;
  results_grid   (service: web)        v2 for 50%: a harmless layout test, started after it (the newer change).
Simulated searchers go through the official Python SDK (get_experiment_flag records the exposure, track_event the
search_error), so Flagsmith's managed warehouse and its Bayesian engine produce the numbers Hypocenter reads. The
alerts are posted by hand, as in northwind-cloud: there's no Northwind workload or Prometheus.

    setup | stop | start | traffic [minutes] | wait | incident | approve | recover | results
    (one phase each; `all`, the default, runs them in that order)
"""
from __future__ import annotations

import json
import os
import random
import sys
import time

import second_project as sp
from flagsmith import Flagsmith

fs, say, rows, hypo = sp.fs, sp.say, sp.rows, sp.hypo
FLAGS = {"search_ranker": ("New ranking model. service: search-api", "v1", "v2", 20),
         "results_grid": ("Results shown as a grid. service: web", "list", "grid", 50)}
METRIC = "search_error"
FAIL_BASE, FAIL_V2 = 0.01, 0.30


def env():
    p = sp.project()
    st, envs = fs.get(f"/api/v1/environments/?project={p['id']}")
    return p, next(e for e in rows(envs) if e["name"] == "prod")


def ensure_flag(p, name):
    desc, control, variant, _ = FLAGS[name]
    st, feats = fs.get(f"/api/v1/projects/{p['id']}/features/?search={name}")
    feat = next((f for f in rows(feats) if f["name"] == name), None)
    if not feat:
        st, feat = fs.post(f"/api/v1/projects/{p['id']}/features/", {
            "name": name, "description": desc, "default_enabled": True, "initial_value": control,
            "multivariate_options": [{"type": "unicode", "string_value": variant, "key": "v2",
                                      "default_percentage_allocation": 0}]})
        if st not in (200, 201):
            raise SystemExit(f"flag {name} failed {st}: {feat}")
    st, mv = fs.get(f"/api/v1/projects/{p['id']}/features/{feat['id']}/mv-options/")
    opt = next(o for o in rows(mv) if o.get("string_value") == variant)
    if not opt.get("key"):
        # Flagsmith drops the key given at creation (cloud too, 27 Nov 2026), and a variant without a key has its
        # exposures dropped: the experiment then shows control only. A whole-object PUT sets it (a PATCH is a 500).
        st, opt = fs.put(f"/api/v1/projects/{p['id']}/features/{feat['id']}/mv-options/{opt['id']}/",
                         {"type": "unicode", "string_value": variant, "key": "v2", "feature": feat["id"],
                          "default_percentage_allocation": opt["default_percentage_allocation"]})
        if st != 200 or opt.get("key") != "v2":
            raise SystemExit(f"setting the key on {name}'s variant failed {st}: {opt}")
    return feat, opt


def stop_old():
    """End this script's earlier experiments (v2 to 0%, then complete), so only the new ones serve anything."""
    p, e = env()
    st, exps = fs.get(f"/api/v1/environments/{e['api_key']}/experiments/")
    for x in rows(exps):
        if x.get("status") not in ("running", "paused") or not any(n in (x.get("name") or "") for n in FLAGS):
            continue
        base = f"/api/v1/environments/{e['api_key']}/experiments/{x['id']}"
        full = fs.get(base + "/")[1]
        roll = full.get("experiment_rollout") or {}
        fs.patch(base + "/rollout/", {**{k: roll[k] for k in ("enabled", "rollout_percentage", "feature_state_value") if k in roll},
                                      "multivariate_feature_state_values": [{**m, "percentage_allocation": 0} for m in
                                                                             roll.get("multivariate_feature_state_values") or []]})
        st, r = fs.post(base + "/complete/", {"rollout_decision": "control"})   # newer Flagsmith (cloud) requires one
        say("stop", f"experiment {x['id']} ({x.get('name')}): v2 to 0%, complete {st}")


def setup():
    p, e = env()
    for name in FLAGS:
        feat, opt = ensure_flag(p, name)
        say("setup", f"flag {name} (id {feat['id']}), variant v2 = option {opt['id']}")
    m = sp.ensure(f"/api/v1/environments/{e['api_key']}/experiment-metrics/", f"/api/v1/environments/{e['api_key']}/experiment-metrics/",
                  {"name": METRIC, "description": "a search request failed", "aggregation": "occurrence", "direction": "down",
                   "definition": {"version": 1, "event": METRIC}}, name=METRIC)
    st, w = fs.get(f"/api/v1/environments/{e['api_key']}/warehouse-connections/")
    say("setup", f"metric {METRIC} (id {m['id']}); warehouse: {[(x['status'], x['total_events_received']) for x in rows(w)]}")


def start():
    p, e = env()
    st, ms = fs.get(f"/api/v1/environments/{e['api_key']}/experiment-metrics/")
    metric = next(m for m in rows(ms) if m["name"] == METRIC)
    out = {}
    for i, (name, (desc, control, variant, pct)) in enumerate(FLAGS.items()):
        if i:
            time.sleep(20)                     # the decoy is the newer change, as in the self-hosted demo
        feat, opt = ensure_flag(p, name)
        st, exp = fs.post(f"/api/v1/environments/{e['api_key']}/experiments/", {
            "feature": feat["id"], "name": f"{name} v2 at {pct}% ({time.strftime('%H:%M')})",
            "hypothesis": f"{name} v2 doesn't make searches fail more",
            "metrics": [{"metric": str(metric["id"]), "expected_direction": "not_increase"}],
            "experiment_rollout": {"enabled": True, "rollout_percentage": 100,
                                   "feature_state_value": {"type": "string", "value": control},
                                   "multivariate_feature_state_values": [{"multivariate_feature_option": opt["id"],
                                                                          "percentage_allocation": pct}]}})
        if st != 201:
            raise SystemExit(f"experiment on {name} failed {st}: {exp}")
        st, started = fs.post(f"/api/v1/environments/{e['api_key']}/experiments/{exp['id']}/start/")
        if st not in (200, 201):
            raise SystemExit(f"starting experiment {exp['id']} failed {st}: {started}")
        out[name] = exp["id"]
        say("start", f"experiment {exp['id']} on {name}: v2 for {pct}%, {started.get('status')} at {started.get('started_at')}")
    json.dump({"experiments": out, "started": time.time()}, open(sp.HERE / "cloud_experiment.json.cache", "w"))


def traffic(minutes: float = 8, rate: float = 3.0):
    """Searchers, `rate` a second for `minutes`: each reads both flags (an exposure each) and fails with its arm's rate."""
    p, e = env()
    client = Flagsmith(environment_key=e["api_key"], enable_events=True)
    rng, n, failed, end = random.Random(7), 0, {"v2": 0, "v1": 0}, time.time() + 60 * minutes
    seen = {"v2": 0, "v1": 0}
    while time.time() < end:
        user = f"searcher-{int(time.time() * 1000)}-{rng.randrange(10**6)}"
        ranker = client.get_experiment_flag("search_ranker", identifier=user)
        client.get_experiment_flag("results_grid", identifier=user)
        arm = "v2" if ranker.value == "v2" else "v1"
        seen[arm] += 1
        if rng.random() < (FAIL_V2 if arm == "v2" else FAIL_BASE):
            client.track_event(METRIC, identifier=user)
            failed[arm] += 1
        n += 1
        if n % 200 == 0:
            say("traffic", f"{n} searchers: v2 {seen['v2']} ({failed['v2']} failed), v1 {seen['v1']} ({failed['v1']} failed)")
        time.sleep(max(0.0, 1 / rate - 0.05))
    client.flush_events()
    time.sleep(3)
    client.close()
    say("traffic", f"done: {n} searchers; v2 {seen['v2']} ({failed['v2']} failed), v1 {seen['v1']} ({failed['v1']} failed)")


def results():
    """Ask Flagsmith for fresh results on both experiments and print what it says (n, failures, chance, interval)."""
    p, e = env()
    c = json.load(open(sp.HERE / "cloud_experiment.json.cache"))
    for name, eid in c["experiments"].items():
        base = f"/api/v1/environments/{e['api_key']}/experiments/{eid}"
        fs.post(base + "/exposures/refresh/")
        fs.post(base + "/results/refresh/")
        time.sleep(5)
        st, r = fs.get(base + "/results/")
        pay = ((r or {}).get("results") or {}).get("payload") or {}
        for mr in pay.get("metrics") or []:
            v = mr.get("variants") or {}
            inf = (mr.get("inference") or {}).get("v2") or {}
            say("results", f"{name}: v2 {v.get('v2', {}).get('sum')}/{v.get('v2', {}).get('n')} vs control "
                f"{v.get('control', {}).get('sum')}/{v.get('control', {}).get('n')}; chance {inf.get('chance_to_win')}, "
                f"interval {inf.get('ci_low')} to {inf.get('ci_high')}; srm {pay.get('srm_p_value')}; as of {(r.get('results') or {}).get('as_of')}")
        if not pay:
            say("results", f"{name}: no results yet ({st}): {str(r)[:200]}")


def wait_for_results(max_min: float = 20):
    """Until Flagsmith's engine has an inference for both experiments' v2 (the managed warehouse can lag)."""
    p, e = env()
    c = json.load(open(sp.HERE / "cloud_experiment.json.cache"))
    deadline = time.time() + 60 * max_min
    while time.time() < deadline:
        ready = []
        for name, eid in c["experiments"].items():
            base = f"/api/v1/environments/{e['api_key']}/experiments/{eid}"
            fs.post(base + "/exposures/refresh/")
            fs.post(base + "/results/refresh/")
            time.sleep(5)
            st, r = fs.get(base + "/results/")
            pay = ((r or {}).get("results") or {}).get("payload") or {}
            ready.append(any((mr.get("inference") or {}).get("v2") for mr in pay.get("metrics") or []))
        if all(ready):
            results()
            return
        say("results", "Flagsmith has no inference for both yet; asking again in a minute (one refresh per 5 min)")
        time.sleep(60)
    raise SystemExit("Flagsmith gave no results in time")


def incident():
    """search-api pages, then web, in Alertmanager's format. Whole seconds: an alert is named by its fingerprint and
    its startsAt as sent, and the recovery has to send the same startsAt."""
    h = hypo("GET", "/api/health")
    fsh = h.get("flagsmith") or {}
    if not fsh.get("linked") or fsh.get("tenant") != sp.TENANT:
        raise SystemExit(f"Hypocenter isn't connected to Northwind Search as {sp.TENANT}: {fsh}")
    c = json.load(open(sp.HERE / "cloud_experiment.json.cache"))
    t = int(time.time())
    c["alerts_at"] = {"search-api": t - 20, "web": t}
    json.dump(c, open(sp.HERE / "cloud_experiment.json.cache", "w"))
    post_alerts("firing", c["alerts_at"])
    say("incident", "alerts posted by hand: search-api, then web")
    inc = [i for i in hypo("GET", f"/api/{sp.TENANT}/incidents") if i["status"] != "resolved"][0]
    gate = hypo("GET", f"/api/{sp.TENANT}/incidents/{inc['id']}/gate")
    g9 = next(x for x in gate["checks"] if x["id"] == "G9")
    lead = next(s for s in gate["sweep"] if s["status"] == "leader")
    case = hypo("GET", f"/api/{sp.TENANT}/incidents/{inc['id']}/case")
    r = case.get("ranking") or {}
    say("incident", f"{inc['id']}: leader {lead['change']}, verdict {gate['verdict']}, {sum(x['passed'] for x in gate['checks'])} of "
        f"{len(gate['checks'])} checks; confidence {r.get('confidence_p')} (timing alone {(r.get('timing_only') or {}).get('confidence_p')})")
    say("incident", f"G9: {g9['detail']}")


def post_alerts(status, at):
    for svc in ("search-api", "web"):
        hypo("POST", f"/api/{sp.TENANT}/alerts/alertmanager", {"status": status, "alerts": [{
            "status": status, "labels": {"alertname": "HighErrorRate", "service": svc, "severity": "critical"},
            "annotations": {"summary": f"{svc} 5xx above 5% (posted by hand: no Northwind workload here)"},
            "startsAt": sp.iso(at[svc]), "endsAt": sp.iso(int(time.time())) if status == "resolved" else "0001-01-01T00:00:00Z",
            "fingerprint": f"northwind-{svc}"}]})


def approve():
    inc = [i for i in hypo("GET", f"/api/{sp.TENANT}/incidents") if i["status"] != "resolved"][0]
    act = next(a for a in hypo("GET", f"/api/{sp.TENANT}/incidents/{inc['id']}")["actions"]
               if a["kind"] == "disable_flag" and a["status"] == "proposed")
    t = time.time()
    out = hypo("POST", f"/api/{sp.TENANT}/actions/{act['id']}", {"approve": True, "who": "priya"})
    f = out.get("flagsmith") or {}
    say("approve", f"a person approved {act['id']} ({act['summary']}): {f.get('how')}; served now {f.get('served')}; "
        f"landed {out['applied']['state']} ({out['applied']['detail']}); {time.time() - t:.0f} s")


def recover():
    """The alerts resolve, with the same start times; then the watchdog's own alert clears when nobody gets v2."""
    c = json.load(open(sp.HERE / "cloud_experiment.json.cache"))
    post_alerts("resolved", c["alerts_at"])
    inc = [i for i in hypo("GET", f"/api/{sp.TENANT}/incidents") if i["status"] != "resolved"][0]
    for _ in range(40):
        a = next(x for x in hypo("GET", f"/api/{sp.TENANT}/incidents/{inc['id']}")["actions"] if x["kind"] == "disable_flag")
        if a.get("verified"):
            break
        time.sleep(3)
    say("recover", f"alerts resolved: verified {a.get('verified')} ({a.get('verification')})")
    card = hypo("GET", f"/api/{sp.TENANT}/incidents/{inc['id']}/flagsmith")
    say("recover", "Feature Health: " + "; ".join(f"{h.get('health')} {h.get('title')}" for h in card.get("health") or []))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd == "traffic":
        traffic(float(sys.argv[2]) if len(sys.argv) > 2 else 8)
    elif cmd == "all":
        setup(), stop_old(), start(), traffic(), wait_for_results(), incident(), approve(), recover()
    else:
        {"setup": setup, "start": start, "results": results, "wait": wait_for_results, "incident": incident,
         "approve": approve, "recover": recover, "stop": stop_old}[cmd]()

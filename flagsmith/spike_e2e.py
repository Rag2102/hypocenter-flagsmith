"""Day-one check 2, end to end on the local self-hosted Flagsmith:

  1. org / project / environment, a multivariate flag `new_payment_flow` (control v1, treatment v2)
  2. a guardrail metric `checkout_error` (occurrence, lower is better, expected not to increase)
  3. an experiment on the flag, started
  4. 600 simulated users through the official Python SDK: get_experiment_flag (exposure) and
     track_event('checkout_error') with a higher error rate on v2
  5. Flagsmith's own results for the experiment (its Bayesian engine)

Idempotent: re-running reuses what exists. Writes state.json.cache with the ids for the next checks.
"""
from __future__ import annotations

import json
import random
import sys
import time

from fs import BASE, FS, login

ERR_V1, ERR_V2 = 0.04, 0.30          # simulated error rates: control vs the broken treatment
USERS = int(sys.argv[1]) if len(sys.argv) > 1 else 600
OFFSET = int(sys.argv[2]) if len(sys.argv) > 2 else 0
TREATMENT_PCT = 20.0

fs = login()
state = {}


def must(st, r, what, ok=(200, 201)):
    if st not in ok:
        raise SystemExit(f"{what} failed {st}: {json.dumps(r)[:600]}")
    return r


def first(items, **kw):
    items = items.get("results", items) if isinstance(items, dict) else items
    return next((i for i in items if all(i.get(k) == v for k, v in kw.items())), None)


# 1. org / project / env ---------------------------------------------------------------------------
st, orgs = fs.get("/api/v1/organisations/")
org = first(must(st, orgs, "list orgs"), name="Hypocenter Demo") or must(
    *fs.post("/api/v1/organisations/", {"name": "Hypocenter Demo"}), "create org")
st, projs = fs.get(f"/api/v1/projects/?organisation={org['id']}")
proj = first(must(st, projs, "list projects"), name="Kestrel Pay") or must(
    *fs.post("/api/v1/projects/", {"name": "Kestrel Pay", "organisation": org["id"]}), "create project")
st, envs = fs.get(f"/api/v1/environments/?project={proj['id']}")
env = first(must(st, envs, "list envs"), name="Production") or must(
    *fs.post("/api/v1/environments/", {"name": "Production", "project": proj["id"]}), "create env")
ekey = env["api_key"]
print("org", org["id"], "project", proj["id"], "env", env["id"], ekey)

# admin API key (what Hypocenter will use: Authorization: Api-Key ...)
st, keys = fs.get(f"/api/v1/organisations/{org['id']}/master-api-keys/")
if not first(must(st, keys, "list api keys"), name="hypocenter"):
    st, k = fs.post(f"/api/v1/organisations/{org['id']}/master-api-keys/", {"name": "hypocenter", "is_admin": True})
    must(st, k, "create api key")
    state["admin_api_key"] = k.get("key")
    print("admin api key created (prefix)", k.get("prefix"))

# 2. multivariate flag ------------------------------------------------------------------------------
st, feats = fs.get(f"/api/v1/projects/{proj['id']}/features/?search=new_payment_flow")
feat = first(must(st, feats, "list features"), name="new_payment_flow")
if not feat:
    st, feat = fs.post(f"/api/v1/projects/{proj['id']}/features/", {
        "name": "new_payment_flow", "description": "checkout: new payment provider flow (Hypocenter demo)",
        "default_enabled": True, "initial_value": "v1",
        "multivariate_options": [{"type": "unicode", "string_value": "v2", "key": "v2", "default_percentage_allocation": 0}]})
    must(st, feat, "create feature")
st, mvo = fs.get(f"/api/v1/projects/{proj['id']}/features/{feat['id']}/mv-options/")
mv = must(st, mvo, "list mv options")
mv = mv.get("results", mv) if isinstance(mv, dict) else mv
v2 = next(o for o in mv if o.get("string_value") == "v2")
if not v2.get("key"):   # exposures carry the variant *key*; without one Flagsmith cannot attribute them (srm.unkeyed_variant)
    # Flagsmith bug: a PATCH that omits "feature" or "default_percentage_allocation" is a 500
    # (MultivariateFeatureOptionSerializer.validate reads attrs[...] directly), so send the whole option.
    st, v2 = fs.put(f"/api/v1/projects/{proj['id']}/features/{feat['id']}/mv-options/{v2['id']}/",
                    {"type": "unicode", "string_value": "v2", "key": "v2", "feature": feat["id"],
                     "default_percentage_allocation": v2["default_percentage_allocation"]})
    print("set variant key ->", st, v2.get("key") if isinstance(v2, dict) else v2)
print("feature", feat["id"], "mv option v2", v2["id"])

# 3. metric + experiment ------------------------------------------------------------------------------
st, metrics = fs.get(f"/api/v1/environments/{ekey}/experiment-metrics/")
metric = first(must(st, metrics, "list metrics"), name="checkout_error") or must(*fs.post(
    f"/api/v1/environments/{ekey}/experiment-metrics/",
    {"name": "checkout_error", "description": "checkout request failed", "aggregation": "occurrence",
     "direction": "down", "definition": {"version": 1, "event": "checkout_error"}}), "create metric")
print("metric", metric["id"])

st, exps = fs.get(f"/api/v1/environments/{ekey}/experiments/")
exp = first(must(st, exps, "list experiments"), name="new_payment_flow rollout")
if not exp:
    exp = must(*fs.post(f"/api/v1/environments/{ekey}/experiments/", {
        "feature": feat["id"], "name": "new_payment_flow rollout",
        "hypothesis": "The v2 payment flow does not increase checkout errors.",
        "metrics": [{"metric": str(metric["id"]), "expected_direction": "not_increase"}],
        "experiment_rollout": {"enabled": True, "rollout_percentage": 100,
                               "feature_state_value": {"type": "string", "value": "v1"},
                               "multivariate_feature_state_values": [
                                   {"multivariate_feature_option": v2["id"], "percentage_allocation": TREATMENT_PCT}]}}),
        "create experiment")
print("experiment", exp["id"], exp.get("status"))
if exp.get("status") not in ("running", "RUNNING"):
    st, r = fs.post(f"/api/v1/environments/{ekey}/experiments/{exp['id']}/start/")
    print("start ->", st, (r or {}).get("status") if isinstance(r, dict) else r)

state.update({"org": org["id"], "project": proj["id"], "env": env["id"], "env_key": ekey, "feature": feat["id"],
              "mv_v2": v2["id"], "metric": metric["id"], "experiment": exp["id"]})
old = {}
try:
    old = json.load(open("state.json.cache"))
except Exception:
    pass
json.dump(old | {k: v for k, v in state.items() if v is not None}, open("state.json.cache", "w"), indent=1)

# 4. users through the official SDK ---------------------------------------------------------------------
from flagsmith import EventProcessorConfig, Flagsmith  # noqa: E402

sdk = Flagsmith(environment_key=ekey, api_url=f"{BASE}/api/v1/", enable_events=True,
                event_processor_config=EventProcessorConfig(events_api_url=f"{BASE}/api/", flush_interval_seconds=2))
rng = random.Random(7)
seen = {"v1": [0, 0], "v2": [0, 0], None: [0, 0]}
t0 = time.time()
for i in range(USERS):
    uid = f"user-{OFFSET + i:05d}"
    flag = sdk.get_experiment_flag("new_payment_flow", identifier=uid)
    variant = flag.value if flag.value in ("v1", "v2") else None
    failed = rng.random() < (ERR_V2 if variant == "v2" else ERR_V1)
    seen[variant][0] += 1
    if failed:
        seen[variant][1] += 1
        sdk.track_event("checkout_error", identifier=uid)
sdk.flush_events()
print(f"{USERS} users in {time.time() - t0:.1f}s | users/errors per variant:", {k: v for k, v in seen.items() if v[0]})
print("example flag:", flag.value, getattr(flag, "variant", None), getattr(flag, "experiment", None))

# 5. Flagsmith's own results ----------------------------------------------------------------------------
for p in (f"/api/v1/environments/{ekey}/experiments/{exp['id']}/exposures/refresh/",
          f"/api/v1/environments/{ekey}/experiments/{exp['id']}/results/refresh/"):
    st, r = fs.post(p)
    print("refresh", p.rsplit("/", 3)[-3], st, str(r)[:200])
for attempt in range(15):
    st, res = fs.get(f"/api/v1/environments/{ekey}/experiments/{exp['id']}/results/")
    st2, ex = fs.get(f"/api/v1/environments/{ekey}/experiments/{exp['id']}/exposures/")
    if st == 200 and res:
        break
    time.sleep(2)
json.dump({"results": res, "exposures": ex}, open("results.json.cache", "w"), indent=1)
print("results", st, json.dumps(res)[:1500])
print("exposures", st2, json.dumps(ex)[:600])

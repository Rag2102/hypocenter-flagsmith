"""Set up the local self-hosted Flagsmith for Hypocenter, from nothing, idempotently:

  - a localhost-only test account (generated into local-credentials.env if missing)
  - organisation "Hypocenter Demo", project "Kestrel Pay", environment "Production"
  - an organisation API key named "hypocenter" (Hypocenter's changes show up as made by it)
  - event storage in Flagsmith's own Postgres (warehouse connection postgres/flagsmith_database: without it events
    are refused; the "flagsmith" type routes results to ClickHouse, which a plain self-host doesn't have)
  - flag `new_payment_flow` (multivariate, control v1, variant key v2; exposures carry the variant key): the broken one
  - flag `checkout_copy_v2` (pay-button label A/B test on checkout): the innocent one
  - metric `checkout_error` (occurrence, lower is better)
  - the environment webhook to Hypocenter (http://hypocenter.internal:8090/api/flagsmith/webhook) with a fresh secret
  - link.env for docker-compose.link.yml, shop.env for docker-compose.shop.yml, state.json.cache for demo_incident.py

    flagsmith/.venv/bin/python flagsmith/bootstrap.py
"""
from __future__ import annotations

import json
import secrets
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CRED = HERE / "local-credentials.env"
if not CRED.exists():
    CRED.write_text("# Local self-hosted Flagsmith test account (localhost only, not a real account)\n"
                    "FS_URL=http://localhost:8000\nFS_EMAIL=admin@hypocenter.test\n"
                    f"FS_PASSWORD=hypo-{secrets.token_urlsafe(12)}\n")

from fs import FS, login  # noqa: E402  (reads local-credentials.env)

HOOK = "http://hypocenter.internal:8090/api/flagsmith/webhook"

for _ in range(90):                                   # wait for the API
    try:
        with urllib.request.urlopen("http://localhost:8000/health/liveness/", timeout=3) as r:
            if r.status == 200:
                break
    except Exception:
        time.sleep(2)
else:
    raise SystemExit("Flagsmith is not answering on http://localhost:8000")

fs = login()


def rows(r):
    return r.get("results", r) if isinstance(r, dict) else r


def ensure(list_path, create_path, body, **match):
    st, r = fs.get(list_path)
    hit = next((x for x in rows(r) if all(x.get(k) == v for k, v in match.items())), None)
    if hit:
        return hit
    st, hit = fs.post(create_path, body)
    if st not in (200, 201):
        raise SystemExit(f"create {create_path} failed {st}: {hit}")
    return hit


org = ensure("/api/v1/organisations/", "/api/v1/organisations/", {"name": "Hypocenter Demo"}, name="Hypocenter Demo")
proj = ensure(f"/api/v1/projects/?organisation={org['id']}", "/api/v1/projects/",
              {"name": "Kestrel Pay", "organisation": org["id"]}, name="Kestrel Pay")
env = ensure(f"/api/v1/environments/?project={proj['id']}", "/api/v1/environments/",
             {"name": "Production", "project": proj["id"]}, name="Production")
ek = env["api_key"]

old = {}
try:
    old = json.load(open(HERE / "state.json.cache"))
except Exception:
    pass
key = old.get("admin_api_key") if old.get("org") == org["id"] else None
if key and FS(api_key=key).get(f"/api/v1/projects/{proj['id']}/")[0] != 200:
    key = None
if not key:
    st, k = fs.post(f"/api/v1/organisations/{org['id']}/master-api-keys/", {"name": "hypocenter", "is_admin": True})
    if st not in (200, 201):
        raise SystemExit(f"API key failed {st}: {k}")
    key = k["key"]

st, conns = fs.get(f"/api/v1/environments/{ek}/warehouse-connections/")
if not any((c.get("config") or {}).get("source") == "flagsmith_database" for c in rows(conns)):
    for c in rows(conns):
        fs.delete(f"/api/v1/environments/{ek}/warehouse-connections/{c['id']}/")
    st, c = fs.post(f"/api/v1/environments/{ek}/warehouse-connections/",
                    {"warehouse_type": "postgres", "config": {"source": "flagsmith_database"}})
    if st not in (200, 201):
        raise SystemExit(f"event storage failed {st}: {c}")

def ensure_flag(name: str, description: str, control: str, variant: str) -> tuple[dict, dict]:
    """A multivariate flag with a control value and one variant keyed `v2` (exposures carry the variant key)."""
    st, feats = fs.get(f"/api/v1/projects/{proj['id']}/features/?search={name}")
    feat = next((f for f in rows(feats) if f["name"] == name), None)
    if not feat:
        st, feat = fs.post(f"/api/v1/projects/{proj['id']}/features/", {
            "name": name, "description": description, "default_enabled": True, "initial_value": control,
            "multivariate_options": [{"type": "unicode", "string_value": variant, "key": "v2", "default_percentage_allocation": 0}]})
        if st not in (200, 201):
            raise SystemExit(f"flag {name} failed {st}: {feat}")
    st, mv = fs.get(f"/api/v1/projects/{proj['id']}/features/{feat['id']}/mv-options/")
    opt = next(o for o in rows(mv) if o.get("string_value") == variant)
    if not opt.get("key"):   # whole-object PUT: a partial PATCH of an option is a 500 (Flagsmith #8306)
        fs.put(f"/api/v1/projects/{proj['id']}/features/{feat['id']}/mv-options/{opt['id']}/",
               {"type": "unicode", "string_value": variant, "key": "v2", "feature": feat["id"],
                "default_percentage_allocation": opt["default_percentage_allocation"]})
    return feat, opt


# the broken one: payments' new provider client (its timeout has a units typo)
feat, v2 = ensure_flag("new_payment_flow", "checkout: new payment provider flow. service: payments", "v1", "v2")
# the innocent one: a new label on checkout's pay button, A/B tested at the same time
copy, copy_v2 = ensure_flag("checkout_copy_v2", "checkout: pay button label test. service: checkout",
                            "Pay now", "Complete secure checkout")

metric = ensure(f"/api/v1/environments/{ek}/experiment-metrics/", f"/api/v1/environments/{ek}/experiment-metrics/",
                {"name": "checkout_error", "description": "a checkout request failed", "aggregation": "occurrence",
                 "direction": "down", "definition": {"version": 1, "event": "checkout_error"}}, name="checkout_error")

secret = secrets.token_hex(24)
st, hooks = fs.get(f"/api/v1/environments/{ek}/webhooks/")
for h in rows(hooks):
    if h["url"] == HOOK or "host.docker.internal" in h["url"]:
        fs.delete(f"/api/v1/environments/{ek}/webhooks/{h['id']}/")
st, r = fs.post(f"/api/v1/environments/{ek}/webhooks/", {"url": HOOK, "enabled": True, "secret": secret})
if st not in (200, 201):
    raise SystemExit(f"webhook failed {st}: {r}")

state = {"org": org["id"], "project": proj["id"], "env": env["id"], "env_key": ek, "feature": feat["id"],
         "mv_v2": v2["id"], "metric": metric["id"], "admin_api_key": key,
         "copy_feature": copy["id"], "copy_mv_v2": copy_v2["id"]}
json.dump(state, open(HERE / "state.json.cache", "w"), indent=1)
link = {"FLAGSMITH_URL": "http://flagsmith.internal:8000", "FLAGSMITH_API_KEY": key, "FLAGSMITH_ENVIRONMENT": ek,
        "FLAGSMITH_PROJECT": str(proj["id"]), "FLAGSMITH_TENANT": "kestrel", "FLAGSMITH_WEBHOOK_SECRET": secret,
        "FLAGSMITH_SERVICES": "new_payment_flow=payments,checkout_copy_v2=checkout", "FAULTLINE_PUBLIC_URL": "http://localhost:8090",
        "FLAGSMITH_DASHBOARD_URL": "http://localhost:8000", "FLAGSMITH_MCP_URL": "http://flagsmith-mcp.internal:8000/mcp", "FLAGSMITH_CODE_DIR": "/code"}
(HERE / "link.env").write_text("# written by flagsmith/bootstrap.py (local only)\n" + "".join(f"{k}={v}\n" for k, v in link.items()))
(HERE / "shop.env").write_text("# written by flagsmith/bootstrap.py (local only)\n"
                               f"FLAGSMITH_ENVIRONMENT_KEY={ek}\nFLAGSMITH_API_URL=http://flagsmith.internal:8000/api/v1/\n")
print(f"Flagsmith ready: project {proj['id']}, environment {ek}, flags new_payment_flow and checkout_copy_v2, metric checkout_error, "
      f"webhook -> {HOOK}. Dashboard: http://localhost:8000 ({json.dumps(CRED.name)} has the local login)")

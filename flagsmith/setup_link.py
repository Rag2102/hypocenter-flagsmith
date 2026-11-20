"""Link Hypocenter to the local self-hosted Flagsmith (run after spike_e2e.py has created the project):

  - register Flagsmith's environment webhook to http://hypocenter.internal:8090/api/flagsmith/webhook with a fresh secret
  - remove the day-one test webhooks (host.docker.internal:8091)
  - write flagsmith/link.env for docker-compose.link.yml (gitignored: it holds the local API key and secret)
"""
from __future__ import annotations

import json
import secrets
from pathlib import Path

from fs import login

HERE = Path(__file__).resolve().parent
s = json.load(open(HERE / "state.json.cache"))
fs = login()
ek, org = s["env_key"], s["org"]
HOOK = "http://hypocenter.internal:8090/api/flagsmith/webhook"

secret = secrets.token_hex(24)
for scope, path in (("env", f"/api/v1/environments/{ek}/webhooks/"), ("org", f"/api/v1/organisations/{org}/webhooks/")):
    st, hooks = fs.get(path)
    for h in hooks.get("results", hooks) if isinstance(hooks, dict) else hooks:
        if "host.docker.internal:8091" in h["url"] or h["url"] == HOOK:
            print("remove", scope, h["url"], fs.delete(f"{path}{h['id']}/")[0])
st, r = fs.post(f"/api/v1/environments/{ek}/webhooks/", {"url": HOOK, "enabled": True, "secret": secret})
print("environment webhook ->", HOOK, st)

env = {
    "FLAGSMITH_URL": "http://hypo-flagsmith-flagsmith-1:8000",
    "FLAGSMITH_API_KEY": s["admin_api_key"],
    "FLAGSMITH_ENVIRONMENT": ek,
    "FLAGSMITH_PROJECT": str(s["project"]),
    "FLAGSMITH_TENANT": "kestrel",
    "FLAGSMITH_WEBHOOK_SECRET": secret,
    "FLAGSMITH_SERVICES": "new_payment_flow=payments",
    "FAULTLINE_PUBLIC_URL": "http://localhost:8090",
}
(HERE / "link.env").write_text("# written by flagsmith/setup_link.py (local only)\n" + "".join(f"{k}={v}\n" for k, v in env.items()))
print("wrote flagsmith/link.env")

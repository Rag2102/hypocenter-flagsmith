"""Day-one check 3: the write side.

  a. register an environment webhook pointing at a local listener, so we see exactly what Flagsmith sends on a change
  b. Feature Health: create a Webhook provider, mark new_payment_flow unhealthy with a reason, read the events back
  c. turn the flag off through the admin API (what an approved Hypocenter action will do), read it back
  d. the audit log entries for those changes
"""
from __future__ import annotations

import http.server
import json
import threading
import time
import urllib.request

from fs import FS, login

s = json.load(open("state.json.cache"))
ek, pid, fid = s["env_key"], s["project"], s["feature"]
fs = login()
admin = FS(api_key=s.get("admin_api_key")) if s.get("admin_api_key") else fs

# a. local listener for Flagsmith's change webhooks ------------------------------------------------------
received = []


class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        received.append({"path": self.path, "headers": {k: v for k, v in self.headers.items() if k.lower().startswith("x-")},
                         "body": json.loads(body or b"{}")})
        self.send_response(200); self.end_headers()

    def log_message(self, *a):
        pass


srv = http.server.HTTPServer(("0.0.0.0", 8091), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
hook_url = "http://host.docker.internal:8091/flagsmith-webhook"
st, hooks = fs.get(f"/api/v1/environments/{ek}/webhooks/")
if not any(h["url"] == hook_url for h in (hooks.get("results", hooks) if isinstance(hooks, dict) else hooks)):
    print("env webhook", fs.post(f"/api/v1/environments/{ek}/webhooks/", {"url": hook_url, "enabled": True, "secret": "local-test"})[0])
st, ohooks = fs.get(f"/api/v1/organisations/{s['org']}/webhooks/")
if not any(h["url"] == hook_url + "/audit" for h in (ohooks.get("results", ohooks) if isinstance(ohooks, dict) else ohooks)):
    print("org (audit) webhook", fs.post(f"/api/v1/organisations/{s['org']}/webhooks/", {"url": hook_url + "/audit", "enabled": True, "secret": "local-test"})[0])

# b. Feature Health ---------------------------------------------------------------------------------------
st, provs = fs.get(f"/api/v1/projects/{pid}/feature-health/providers/")
prov = next((p for p in (provs.get("results", provs) if isinstance(provs, dict) else provs) if p["name"] == "Webhook"), None)
if not prov:
    st, prov = fs.post(f"/api/v1/projects/{pid}/feature-health/providers/", {"name": "Webhook"})
    print("health provider", st)
print("health webhook_url:", prov.get("webhook_url"))
wh = prov["webhook_url"]
if wh.startswith("/"):
    wh = "http://localhost:8000" + wh
payload = {"feature": "new_payment_flow", "environment": "Production", "status": "unhealthy",
           "reason": {"text_blocks": [{"title": "Hypocenter verdict: FLAG GUILTY",
                                       "text": "Users on v2 fail checkout 6x more than v1 (37/104 vs 23/496). "
                                               "The alerts climb checkout <- payments along the call graph."}],
                      "url_blocks": [{"title": "Case file INC-304", "url": "http://localhost:8090/app#INC-304"}]}}
req = urllib.request.Request(wh, data=json.dumps(payload).encode(), method="POST", headers={"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(req) as r:
        print("health webhook POST", r.status, r.read()[:200])
except urllib.error.HTTPError as e:
    print("health webhook POST", e.code, e.read()[:300])
time.sleep(3)
st, ev = fs.get(f"/api/v1/projects/{pid}/feature-health/events/")
print("health events", st, json.dumps(ev)[:700])
st, f = fs.get(f"/api/v1/projects/{pid}/features/{fid}/")
print("feature fields mentioning health:", {k: v for k, v in (f or {}).items() if "health" in k.lower()})

# c. turn the flag off ------------------------------------------------------------------------------------
st, fstates = fs.get(f"/api/v1/environments/{ek}/featurestates/?feature={fid}")
rows = fstates.get("results", fstates) if isinstance(fstates, dict) else fstates
env_fs = next(r for r in rows if r.get("identity") is None and r.get("feature_segment") is None)
print("feature state", env_fs["id"], "enabled", env_fs["enabled"], "| using", "admin Api-Key" if admin is not fs else "session")
st, r = admin.patch(f"/api/v1/environments/{ek}/featurestates/{env_fs['id']}/", {"enabled": False})
print("turn off ->", st, {k: r.get(k) for k in ("id", "enabled")} if isinstance(r, dict) else str(r)[:300])
st, back = fs.get(f"/api/v1/environments/{ek}/featurestates/{env_fs['id']}/")
print("read back enabled =", back.get("enabled"))
time.sleep(4)

# d. audit log ---------------------------------------------------------------------------------------------
st, au = fs.get(f"/api/v1/projects/{pid}/audit/")
for a in (au.get("results", au) if isinstance(au, dict) else au)[:6]:
    print("audit:", a.get("created_date"), a.get("related_object_type"), "|", a.get("log"), "|", (a.get("author") or {}).get("email"))

time.sleep(4)
print(f"\nwebhooks received: {len(received)}")
for w in received:
    print(json.dumps(w)[:900])
json.dump(received, open("webhooks.json.cache", "w"), indent=1)
srv.shutdown()

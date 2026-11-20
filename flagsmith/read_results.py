"""Refresh (when Flagsmith allows it) and print the experiment's results payload."""
import json, time
from fs import login
s = json.load(open("state.json.cache")); ek = s["env_key"]; e = s["experiment"]; fs = login()
base = f"/api/v1/environments/{ek}/experiments/{e}"
for _ in range(60):
    a = fs.post(base + "/exposures/refresh/"); b = fs.post(base + "/results/refresh/")
    if a[0] != 429 and b[0] != 429:
        print("refreshed", a[0], b[0]); break
    time.sleep(10)
t = time.time()
while time.time() - t < 120:
    st, res = fs.get(base + "/results/")
    r = res.get("results", {})
    if r.get("as_of") and r["as_of"] >= r.get("refresh_requested_at", ""):
        break
    time.sleep(3)
st2, ex = fs.get(base + "/exposures/")
json.dump({"results": res, "exposures": ex}, open("results.json.cache", "w"), indent=1)
print(json.dumps(res, indent=1)[:4000])
print(json.dumps(ex.get("exposures", {}).get("payload"), indent=1)[:800])

"""Bring-your-own-Flagsmith, checked live: a second project on the self-hosted Flagsmith that Hypocenter has never
seen, with none of the demo's names, connected with `make connect` and run through one incident.

    make northwind              # read-write: the approved fix turns the flag off in Flagsmith
    make northwind READ_ONLY=1  # read-only: Hypocenter writes nothing; the "person" here makes the change

setup  creates organisation "Northwind" (its own: self-hosted Flagsmith allows one project per organisation on the
       free plan) with an organisation API key (northwind.json.cache), project "Northwind Search" (environments
       prod and staging), flags search_v3 (`service: search-api` in
       its description), ranking_boost (tagged `service:ranking`) and dark_mode (no service: left unmapped). Plain
       on/off flags, no experiments: the common case.
run    does what people would do and watches the rest:
         1. a person turns search_v3 on in Flagsmith (the admin API, as the dashboard would);
         2. Hypocenter has no webhook (no public URL), so it must see the change by polling;
         3. the alerts are posted by hand in Alertmanager's format (search-api, then web): there's no Northwind
            workload or Prometheus here. This is the only made-up part;
         4. Hypocenter opens the incident, investigates, and proposes turning search_v3 off; a person approves;
         5. read-write: Hypocenter turns it off in Flagsmith and checks what users are served.
            read-only: Hypocenter writes nothing; the person turns it off, and Hypocenter sees that and checks it;
         6. the alerts resolve; Hypocenter verifies the fix and the incident is closed with a lesson.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import fs as fs_module
from fs import FS, login

HERE = Path(__file__).resolve().parent
HYPO, TENANT = "http://localhost:8090", os.environ.get("TENANT") or "my_northwind_search"
# NORTHWIND_URL=https://api.flagsmith.com with FLAGSMITH_API_KEY (an organisation admin key) runs the same on
# Flagsmith cloud, in the key's own organisation (make northwind-cloud). Otherwise: the local self-hosted Flagsmith.
CLOUD = os.environ.get("NORTHWIND_URL", "").rstrip("/")
if CLOUD:
    fs_module.BASE = CLOUD
    fs = FS(api_key=os.environ["FLAGSMITH_API_KEY"])
else:
    fs = login()
t0 = time.time()


def say(step, text):
    print(f"[{step}] {time.time() - t0:5.0f}s  {text}", flush=True)


def rows(r):
    return r.get("results", r) if isinstance(r, dict) else r


def hypo(method, path, body=None):
    req = urllib.request.Request(HYPO + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def ensure(list_path, create_path, body, **match):
    st, r = fs.get(list_path)
    hit = next((x for x in rows(r) if all(x.get(k) == v for k, v in match.items())), None)
    if hit:
        return hit
    st, hit = fs.post(create_path, body)
    if st not in (200, 201):
        raise SystemExit(f"create {create_path} failed {st}: {hit}")
    return hit


CACHE = HERE / "northwind.json.cache"


def project():
    if CLOUD:   # the key belongs to one organisation: the project goes there
        st, orgs = fs.get("/api/v1/organisations/")
        if st != 200 or not rows(orgs):
            raise SystemExit(f"the API key can't list its organisation ({st}): {orgs}")
        org = rows(orgs)[0]
        return ensure(f"/api/v1/projects/?organisation={org['id']}", "/api/v1/projects/",
                      {"name": "Northwind Search", "organisation": org["id"]}, name="Northwind Search")
    org = ensure("/api/v1/organisations/", "/api/v1/organisations/", {"name": "Northwind"}, name="Northwind")
    return ensure(f"/api/v1/projects/?organisation={org['id']}", "/api/v1/projects/",
                  {"name": "Northwind Search", "organisation": org["id"]}, name="Northwind Search")


def setup():
    p = project()
    old = json.load(open(CACHE)) if CACHE.exists() else {}
    if CLOUD:
        pass        # the cloud key is yours, in ~/.hypocenter-cloud.env: nothing to create or cache
    elif old.get("org") != p["organisation"] or not old.get("admin_api_key"):
        st, k = fs.post(f"/api/v1/organisations/{p['organisation']}/master-api-keys/", {"name": "hypocenter", "is_admin": True})
        if st not in (200, 201):
            raise SystemExit(f"API key failed {st}: {k}")
        json.dump({"org": p["organisation"], "project": p["id"], "admin_api_key": k["key"]}, open(CACHE, "w"))
    for name in ("prod", "staging"):
        ensure(f"/api/v1/environments/?project={p['id']}", "/api/v1/environments/", {"name": name, "project": p["id"]}, name=name)
    tag = ensure(f"/api/v1/projects/{p['id']}/tags/", f"/api/v1/projects/{p['id']}/tags/",
                 {"label": "service:ranking", "color": "#3d4db6"}, label="service:ranking")
    for name, desc, tags in (("search_v3", "New query planner. service: search-api", []),
                             ("ranking_boost", "Boost recent documents", [tag["id"]]),
                             ("dark_mode", "UI theme", [])):
        ensure(f"/api/v1/projects/{p['id']}/features/?search={name}", f"/api/v1/projects/{p['id']}/features/",
               {"name": name, "description": desc, "default_enabled": False, "tags": tags}, name=name)
    print(f"Northwind Search ready: project {p['id']}, environments prod and staging, flags search_v3, ranking_boost, dark_mode")


def flag_state(p, env_key, name):
    st, feats = fs.get(f"/api/v1/projects/{p['id']}/features/?search={name}")
    f = next(x for x in rows(feats) if x["name"] == name)
    st, states = fs.get(f"/api/v1/environments/{env_key}/featurestates/?feature={f['id']}")
    return next(x for x in rows(states) if x.get("identity") is None and x.get("feature_segment") is None)


def set_flag(p, env_key, name, on):
    s = flag_state(p, env_key, name)
    st, e = fs.get(f"/api/v1/environments/{env_key}/")
    if st == 200 and e.get("use_v2_feature_versioning"):   # Flagsmith cloud's default: publish a new version
        v = s.get("feature_state_value")
        st, r = fs.post(f"/api/v1/environments/{e['id']}/features/{s['feature']}/versions/", {
            "publish_immediately": True, "feature_states_to_update": [{
                "feature_segment": None, "enabled": on,
                "feature_state_value": {"type": "unicode", "string_value": None if v is None else str(v)}}]})
        st = 200 if st == 201 else st
    else:
        st, r = fs.patch(f"/api/v1/environments/{env_key}/featurestates/{s['id']}/", {"enabled": on})
    if st != 200:
        raise SystemExit(f"turning {name} {'on' if on else 'off'} failed {st}: {r}")


def next_tick(after):
    """Wait for the watchdog to look at Flagsmith after `after` (it polls the flags every tick)."""
    for _ in range(60):
        w = hypo("GET", f"/api/{TENANT}/flagsmith/watchdog")
        if (w.get("poll") or {}).get("at", 0) > after:
            return w
        time.sleep(1)
    raise SystemExit("the watchdog never looked: is Hypocenter running with connect.env (make connect-up)?")


def alerts(status, at, changed=0):
    """search-api pages first, web 20 s later. The first page never starts before the flag changed (`changed`): on
    Flagsmith cloud a write takes a few seconds, and a failure that began before the change can't be its fault."""
    for svc, start in (("search-api", max(at - 20, changed + 2)), ("web", at)):
        hypo("POST", f"/api/{TENANT}/alerts/alertmanager", {"status": status, "alerts": [{
            "status": status, "labels": {"alertname": "HighErrorRate", "service": svc, "severity": "critical"},
            "annotations": {"summary": f"{svc} 5xx above 5% (posted by hand: no Northwind workload here)"},
            "startsAt": iso(start), "endsAt": iso(time.time()) if status == "resolved" else "0001-01-01T00:00:00Z",
            "fingerprint": f"northwind-{svc}"}]})


def run():
    h = hypo("GET", "/api/health")
    fsh = h.get("flagsmith") or {}
    if fsh.get("tenant") != TENANT or not fsh.get("linked"):
        raise SystemExit(f"Hypocenter isn't connected to Northwind Search ({fsh}): run `make northwind`")
    read_only = bool(fsh.get("read_only"))
    p = project()
    st, envs = fs.get(f"/api/v1/environments/?project={p['id']}")
    ek = next(e["api_key"] for e in rows(envs) if e["name"] == "prod")
    say(0, f"connected: tenant {TENANT}, changes by {fsh.get('changes')}, {'read-only' if read_only else 'read-write'}")
    if flag_state(p, ek, "search_v3")["enabled"]:
        set_flag(p, ek, "search_v3", False)
    next_tick(time.time())

    t_on = time.time()
    set_flag(p, ek, "search_v3", True)
    t_set = time.time()
    say(1, "a person turned search_v3 on in Flagsmith (prod)")
    w = next_tick(t_on)
    say(2, f"Hypocenter looked {w['poll']['at'] - t_on:.0f} s later (polling, no webhook)")

    time.sleep(5)
    t_alert = time.time()
    alerts("firing", t_alert, t_set)
    say(3, "alerts posted by hand: search-api, then web")
    incs = [i for i in hypo("GET", f"/api/{TENANT}/incidents") if i["status"] != "resolved"]
    if not incs:
        raise SystemExit("no incident opened")
    iid = incs[0]["id"]
    gate = hypo("GET", f"/api/{TENANT}/incidents/{iid}/gate")
    lead = next(s for s in gate["sweep"] if s["status"] == "leader")
    passed = sum(c["passed"] for c in gate["checks"])
    g9 = next(c for c in gate["checks"] if c["id"] == "G9")
    say(4, f"{iid}: leader {lead['change']} on {lead['service']} ({lead.get('label') or ''}); {passed} of {len(gate['checks'])} "
           f"checks, verdict {gate['verdict']}. G9: {g9['detail']}")
    inc = hypo("GET", f"/api/{TENANT}/incidents/{iid}")
    act = next((a for a in inc["actions"] if a["kind"] == "disable_flag" and a["status"] == "proposed"), None)
    if not act:
        raise SystemExit(f"no disable_flag proposed: {[ (a['kind'], a['status']) for a in inc['actions']]}")
    say(4, f"proposed {act['id']}: {act['summary']}")
    t_ok = time.time()
    out = hypo("POST", f"/api/{TENANT}/actions/{act['id']}", {"approve": True, "who": "priya"})
    f = out.get("flagsmith") or {}
    say(5, f"approved. Hypocenter: {f.get('how')}" + (f"; users served now: {f.get('served')}" if f.get("served") else "")
        + f"; landed: {out['applied']['state']} ({out['applied']['detail']})")
    state_now = flag_state(p, ek, "search_v3")["enabled"]
    say(5, f"Flagsmith says search_v3 is {'on' if state_now else 'off'}")
    if read_only:
        if not state_now:
            raise SystemExit("read-only, but the flag changed: Hypocenter wrote to Flagsmith")
        set_flag(p, ek, "search_v3", False)
        t_off = time.time()     # after the write: on Flagsmith cloud it takes seconds, and a poll mid-write sees nothing
        say(5, "the person turned search_v3 off in Flagsmith, as Hypocenter said")
        next_tick(t_off)
        a = next(x for x in hypo("GET", f"/api/{TENANT}/incidents/{iid}")["actions"] if x["id"] == act["id"])
        say(5, f"Hypocenter saw it: landed {a['applied']} ({a['applied_detail']})")
    elif state_now:
        raise SystemExit("read-write, but the flag is still on")

    time.sleep(3)
    alerts("resolved", t_alert, t_set)
    a = next(x for x in hypo("GET", f"/api/{TENANT}/incidents/{iid}")["actions"] if x["id"] == act["id"])
    say(6, f"alerts resolved: verified {a['verified']} ({a['verification']})")
    hypo("POST", f"/api/{TENANT}/incidents/{iid}/resolve", {"lesson": "search_v3 broke search-api: turned it off.",
                                                            "change_id": lead["change"], "cause_service": None})
    say(6, f"{iid} resolved. Flag on → approved fix: {t_ok - t_on:.0f} s; whole run {time.time() - t0:.0f} s")


if __name__ == "__main__":
    {"setup": setup, "run": run}[sys.argv[1] if len(sys.argv) > 1 else "run"]()

"""Bring your own Flagsmith: `make connect` on a project that isn't the demo (none of Kestrel's names), changes by
polling, a verdict without any experiment, read-only mode, and what a guilty flag cost."""
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from faultline import connect, flagsmith, tools
from faultline.db import Graph

SERVICES = """
name: Northwind Search
services:
  - {name: web, team: frontend, tier: 1, exposed: true}
  - {name: search-api, team: search, tier: 1}
  - {name: ranking, team: search}
  - {name: index-db, team: search, kind: datastore}
calls:
  - web -> search-api
  - search-api -> ranking
  - [search-api, index-db]
people:
  - {handle: priya, name: Priya Raman, team: search, on_call: true}
flags:
  legacy_cache: index-db
"""
TENANT = "my_northwind_search"


def _iso(t=None):
    return datetime.fromtimestamp(t or time.time(), timezone.utc).isoformat().replace("+00:00", "Z")


class FakeFlagsmith:
    """A small stateful Flagsmith: two projects, two environments, four flags, no experiments."""

    def __init__(self):
        self.calls = []
        self.hooks = []
        self.tags = [{"id": 5, "label": "service:ranking"}]
        self.features = {
            101: {"id": 101, "name": "search_v3", "description": "new query planner. service: search-api", "tags": []},
            102: {"id": 102, "name": "ranking_boost", "description": "", "tags": [5]},
            103: {"id": 103, "name": "dark_mode", "description": "UI theme", "tags": []},
            104: {"id": 104, "name": "legacy_cache", "description": "", "tags": []},
        }
        self.audit = []          # a free plan: the audit log's API answers with no entries
        self.identities = []     # [{"identifier": ..., "traits": {...}}], oldest first, as the admin API lists them
        self.segments = []       # [{"id", "name", "rules"}]
        self.overrides = {}      # feature id -> [{"segment", "priority", "enabled", "value"}]
        self.versioned = False   # v2 feature versioning, as new environments on Flagsmith cloud have
        self.states = {fid: {"id": 900 + fid, "feature": fid, "enabled": False, "feature_state_value": "",
                             "identity": None, "feature_segment": None, "multivariate_feature_state_values": [],
                             "updated_at": _iso(time.time() - 3600)} for fid in self.features}

    def flip(self, name, enabled, at=None):
        fid = next(f for f, x in self.features.items() if x["name"] == name)
        self.states[fid].update(enabled=enabled, updated_at=_iso(at))

    def _matches(self, seg_id, traits):
        seg = next(x for x in self.segments if x["id"] == seg_id)
        conds = [c for r in seg["rules"] for sub in r["rules"] for c in sub["conditions"]]
        return all(str(traits.get(c["property"])) == str(c["value"]) for c in conds)

    def evaluate(self, traits):
        """Each flag for an identity: a matching segment override (lowest priority number first), else the
        environment's state."""
        out = []
        for fid, r in self.states.items():
            hit = next((o for o in sorted(self.overrides.get(fid, []), key=lambda o: o["priority"])
                        if self._matches(o["segment"], traits)), None)
            enabled, value = (hit["enabled"], hit["value"]) if hit else (r["enabled"], r["feature_state_value"])
            out.append({"feature": {"name": self.features[fid]["name"]}, "enabled": enabled, "feature_state_value": value})
        return out

    def __call__(self, method, path, body=None, auth=True, url=None, headers=None):
        u = urlparse(url or path)
        p, q = u.path, parse_qs(u.query)
        self.calls.append((method, p, body))
        if method == "GET" and p == "/api/v1/projects/":
            return 200, [{"id": 7, "name": "Northwind Search"}, {"id": 8, "name": "Sandbox"}]
        if method == "GET" and p == "/api/v1/environments/":
            return 200, {"results": [{"id": 70, "name": "prod", "api_key": "nw-prod"},
                                     {"id": 71, "name": "staging", "api_key": "nw-stg"}]}
        if method == "GET" and p == "/api/v1/projects/7/features/":
            rows = list(self.features.values())
            if q.get("search"):
                rows = [f for f in rows if f["name"] == q["search"][0]]
            return 200, {"count": len(rows), "next": None, "results": rows}
        if method == "GET" and p.startswith("/api/v1/projects/7/features/"):
            fid = int(p.split("/")[6])
            return (200, {"results": []}) if p.endswith("/mv-options/") else (200, self.features[fid])
        if method == "PATCH" and p.startswith("/api/v1/projects/7/tags/"):
            t = next(x for x in self.tags if x["id"] == int(p.rstrip("/").split("/")[-1]))
            t.update(body)
            return 200, t
        if p == "/api/v1/projects/7/tags/":
            if method == "POST":
                self.tags.append({"id": 100 + len(self.tags), **body})
                return 201, self.tags[-1]
            return 200, {"results": self.tags}
        if method == "PATCH" and p.startswith("/api/v1/projects/7/features/"):
            f = self.features[int(p.split("/")[6])]
            f.update(body)
            return 200, f
        if p == "/api/v1/environments/nw-prod/webhooks/":
            if method == "POST":
                self.hooks.append(body)
                return 201, {"id": len(self.hooks), **body}
            return 200, {"results": self.hooks}
        if method == "GET" and p.endswith(("/experiments/", "/experiment-metrics/")):
            return 200, {"results": []}
        if method == "GET" and p == "/api/v1/environments/nw-prod/featurestates/":
            rows = list(self.states.values())
            if q.get("feature"):
                rows = [r for r in rows if r["feature"] == int(q["feature"][0])]
            return 200, {"count": len(rows), "next": None, "results": rows}
        if method == "GET" and p == "/api/v1/environments/nw-prod/":
            return 200, {"id": 70, "api_key": "nw-prod", "use_v2_feature_versioning": self.versioned}
        if self.versioned and (method == "PATCH" and "/featurestates/" in p or p.endswith("/create-segment-override/")):
            return 400, {"detail": "This environment uses v2 feature versioning. Use the environment feature version "
                                   "endpoint instead."}
        if method == "POST" and p.startswith("/api/v1/environments/70/features/") and p.endswith("/versions/"):
            fid = int(p.split("/")[6])
            for u in body.get("feature_states_to_update") or []:
                self.states[fid].update(enabled=u["enabled"], updated_at=_iso())
            for c in body.get("feature_states_to_create") or []:
                self.overrides.setdefault(fid, []).append({
                    "segment": c["feature_segment"]["segment"], "priority": c["feature_segment"]["priority"],
                    "enabled": c["enabled"], "value": (c.get("feature_state_value") or {}).get("string_value", "")})
            return 201, {"uuid": "v-1", "published": body.get("publish_immediately", False)}
        if method == "PATCH" and p.startswith("/api/v1/environments/nw-prod/featurestates/"):
            row = next(r for r in self.states.values() if r["id"] == int(p.rstrip("/").split("/")[-1]))
            row.update(body, updated_at=_iso())
            return 200, row
        if method == "GET" and p == "/api/v1/projects/7/audit/":
            rows = [x for x in self.audit if not q.get("search") or q["search"][0] in x["log"]]
            return 200, {"count": len(rows), "next": None, "results": rows[: int((q.get("page_size") or [50])[0])]}
        if method == "GET" and p == "/api/v1/environments/nw-prod/identities/":
            size, page = int(q.get("page_size", ["100"])[0]), int(q.get("page", ["1"])[0])
            rows = [{"id": i + 1, "identifier": x["identifier"]} for i, x in enumerate(self.identities)]
            return 200, {"count": len(rows), "next": None, "results": rows[(page - 1) * size: page * size]}
        if method == "GET" and p == "/api/v1/identities/":
            who = next((x for x in self.identities if x["identifier"] == (q.get("identifier") or [""])[0]), None)
            traits = (who or {}).get("traits") or {}
            return 200, {"identifier": (q.get("identifier") or [""])[0], "flags": self.evaluate(traits),
                         "traits": [{"trait_key": k, "trait_value": v} for k, v in traits.items()]}
        if method == "POST" and p == "/api/v1/identities/":
            traits = {t["trait_key"]: t["trait_value"] for t in body.get("traits") or []}
            return 200, {"identifier": body["identifier"], "flags": self.evaluate(traits)}
        if p == "/api/v1/projects/7/segments/":
            if method == "POST":
                self.segments.append({"id": 300 + len(self.segments), **body})
                return 201, self.segments[-1]
            return 200, {"results": [x for x in self.segments if not q.get("q") or q["q"][0] in x["name"]]}
        if method == "POST" and p.endswith("/create-segment-override/"):
            fid = int(p.split("/")[6])
            self.overrides.setdefault(fid, []).append({
                "segment": body["feature_segment"]["segment"], "priority": body["feature_segment"]["priority"],
                "enabled": body["enabled"], "value": (body.get("feature_state_value") or {}).get("string_value", "")})
            return 201, {"id": 77, **body}
        return 404, {}

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture()
def fake(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "environ", dict(os.environ))      # connect() sets FLAGSMITH_*: keep it to this test
    for k in [k for k in os.environ if k.startswith("FLAGSMITH_")]:
        del os.environ[k]
    f = FakeFlagsmith()
    monkeypatch.setattr(flagsmith, "_http", f)
    monkeypatch.setattr(flagsmith, "_audit_hidden", {})
    monkeypatch.setattr(flagsmith, "_versioned_envs", {})
    monkeypatch.setattr(flagsmith, "_env_ids", {})
    Graph(TENANT).drop()
    yield f
    Graph(TENANT).drop()


def _connect(tmp_path, **kw):
    return connect.connect("https://flagsmith.example", "org-key", SERVICES, project="Northwind Search",
                           environment="prod", out=tmp_path / "connect.env", **kw)


def test_services_yml_is_read_and_checked():
    spec = connect.load_services(SERVICES)
    assert [s["name"] for s in spec["services"]] == ["web", "search-api", "ranking", "index-db"]
    assert ("search-api", "index-db") in spec["calls"] and spec["flags"] == {"legacy_cache": "index-db"}
    with pytest.raises(ValueError, match="between listed services"):
        connect.load_services("services: [a, b]\ncalls: [a -> c]")
    with pytest.raises(ValueError, match="isn't a listed service"):
        connect.load_services("services: [a]\nflags: {x: nowhere}")
    # nothing marked exposed: the services nothing calls are where users come in (else no incident could open)
    assert [s["exposed"] for s in connect.load_services("services: [a, b]\ncalls: [a -> b]")["services"]] == [True, False]


def test_connect_finds_the_project_maps_every_flag_and_builds_the_tenant(fake, tmp_path):
    r = _connect(tmp_path)
    assert r["project"] == {"id": 7, "name": "Northwind Search"} and r["environment"]["key"] == "nw-prod"
    assert r["flags"] == {"search_v3": {"service": "search-api", "how": "description"},
                          "ranking_boost": {"service": "ranking", "how": "tag"},
                          "legacy_cache": {"service": "index-db", "how": "services.yml"}, "dark_mode": None}
    assert r["tenant"]["tenant"] == TENANT and r["tenant"]["services"] == 4 and r["tenant"]["on_call"] == 1
    assert r["changes"]["mode"] == "poll" and not fake.writes()          # no public URL: polling, nothing written
    env = (tmp_path / "connect.env").read_text()
    assert f"FLAGSMITH_TENANT={TENANT}" in env and "FLAGSMITH_CHANGES=poll" in env
    assert "FLAGSMITH_SERVICES=legacy_cache=index-db,ranking_boost=ranking,search_v3=search-api" in env
    text = connect.render(r)
    assert "4 found, 3 mapped" in text and "dark_mode" in text and "polling the flags every 15 s" in text
    assert "none yet: verdicts use timing and the call path" in text
    # again: the graph is updated, not rebuilt, and an answer given once is remembered
    r2 = connect.connect("https://flagsmith.example", "org-key", SERVICES, project="Northwind Search", environment="prod",
                         out=tmp_path / "connect.env", ask=lambda q: "web" if "dark_mode" in q else "")
    assert r2["tenant"]["created"] is False and r2["flags"]["dark_mode"] == {"service": "web", "how": "your answer"}
    r3 = _connect(tmp_path)
    assert r3["flags"]["dark_mode"] == {"service": "web", "how": "your answer"}


def test_with_a_public_url_flagsmith_gets_a_signed_webhook(fake, tmp_path):
    r = _connect(tmp_path, public_url="https://hypocenter.example")
    assert r["changes"]["mode"] == "webhook" and fake.hooks[0]["url"] == "https://hypocenter.example/api/flagsmith/webhook"
    assert len(fake.hooks[0]["secret"]) == 48 and f"FLAGSMITH_WEBHOOK_SECRET={fake.hooks[0]['secret']}" in (tmp_path / "connect.env").read_text()


def test_more_than_one_environment_without_a_choice_is_a_clear_error(fake, tmp_path):
    with pytest.raises(SystemExit, match="more than one environment: pass --environment with one of: prod"):
        connect.connect("https://flagsmith.example", "k", SERVICES, project="7", out=tmp_path / "c.env")


def test_polling_records_flag_changes_like_a_webhook(fake, tmp_path):
    _connect(tmp_path)
    first = flagsmith.poll_changes()
    assert first["baseline"] and first["flags"] == 4 and not first["changes"]
    fake.flip("search_v3", True)
    fake.flip("dark_mode", True)            # not mapped: reported, not recorded
    out = flagsmith.poll_changes()
    assert [c["change"]["key"] for c in out["changes"]] == ["search_v3"] and out["unmapped"] == ["dark_mode"]
    ch = Graph(TENANT).read("MATCH (c:Change {kind: 'flag'})-[:CHANGED]->(s) RETURN c.summary AS s, c.source AS src, c.via AS via, s.name AS svc")
    assert ch == [{"s": "search_v3: off → on", "src": "flagsmith", "via": "poll", "svc": "search-api"}]
    assert not flagsmith.poll_changes()["changes"]           # nothing new


def test_read_only_never_writes_to_flagsmith(fake, monkeypatch):
    monkeypatch.setitem(os.environ, "FLAGSMITH_READ_ONLY", "1")
    assert flagsmith._call("PATCH", "/api/v1/environments/x/featurestates/1/", {"enabled": False})[0] == 403
    assert flagsmith._call("POST", "/api/v1/environments/x/experiments/3/results/refresh/")[0] == 404   # allowed: reached the fake
    assert flagsmith.report_health("search_v3", False, "x", "t")["reported"] is False
    assert [c[1] for c in fake.writes()] == ["/api/v1/environments/x/experiments/3/results/refresh/"]


def _incident(client, tenant, now=None):
    """A real cascade, as Alertmanager posts it: search-api first, then web, which users hit."""
    now = now or time.time()
    for svc, dt, fp in (("search-api", -40, "sa"), ("web", -20, "w")):
        r = client.post(f"/api/{tenant}/alerts/alertmanager", json={"alerts": [
            {"labels": {"alertname": "Errors", "service": svc, "severity": "critical"},
             "annotations": {"summary": f"{svc} 5xx above 5%"}, "startsAt": _iso(now + dt), "fingerprint": fp}]})
        assert r.status_code == 200, r.text
    return tools.list_incidents(Graph(tenant), None)[0]["id"]


def _approve(client, tenant, iid):
    g = Graph(tenant)
    a = g.read("MATCH (a:Action {kind: 'disable_flag'})-[:FOR]->(:Incident {id: $id}) RETURN a.id AS id", {"id": iid})
    assert a, "the responder proposes turning the flag off"
    r = client.post(f"/api/{tenant}/actions/{a[0]['id']}", json={"approve": True, "who": "priya"})
    assert r.status_code == 200, r.text
    return a[0]["id"], r.json()


def test_on_any_project_a_flag_is_blamed_and_turned_off_without_any_experiment(fake, tmp_path):
    from faultline import api
    _connect(tmp_path)
    flagsmith.poll_changes()                                  # baseline
    fake.flip("search_v3", True, at=time.time() - 90)         # someone turns it on; a minute later errors start
    assert flagsmith.poll_changes()["changes"]
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    gate = tools.evidence_gate(Graph(TENANT), iid)
    lead = next(s for s in gate["sweep"] if s["status"] == "leader")
    assert lead["service"] == "search-api" and lead["change"].startswith("F-")
    g9 = next(c for c in gate["checks"] if c["id"] == "G9")
    assert g9["passed"] and "timing and path evidence only" in g9["detail"]
    aid, out = _approve(client, TENANT, iid)
    assert out["flagsmith"]["how"] == "turned the flag off for everyone" and out["flagsmith"]["applied"] is True
    assert ("PATCH", "/api/v1/environments/nw-prod/featurestates/1001/", {"enabled": False}) in fake.calls
    assert out["applied"]["state"] == "APPLIED" and "Flagsmith reports" in out["applied"]["detail"]


def test_on_flagsmith_clouds_versioned_environments_the_fix_publishes_a_new_version(fake, tmp_path):
    """New environments on Flagsmith cloud use v2 feature versioning: the old PATCH is refused with 400 (found on
    Flagsmith cloud, 26 Nov 2026). The fix publishes a new version of the flag instead, and is checked the same way."""
    from faultline import api
    fake.versioned = True
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    assert flagsmith.poll_changes()["changes"]
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    aid, out = _approve(client, TENANT, iid)
    assert out["flagsmith"]["applied"] is True and out["flagsmith"]["served"] == {"off": 200}
    pub = next(c for c in fake.calls if c[1] == "/api/v1/environments/70/features/101/versions/")
    assert pub[2]["publish_immediately"] and pub[2]["feature_states_to_update"][0]["enabled"] is False
    assert pub[2]["feature_states_to_update"][0]["feature_segment"] is None
    assert not any(m == "PATCH" and "/featurestates/" in p for m, p, _ in fake.calls)
    assert out["applied"]["state"] == "APPLIED"


def test_on_a_versioned_environment_the_fix_for_one_segment_is_a_new_version_too(fake, tmp_path):
    fake.versioned = True
    _connect(tmp_path)
    fake.flip("search_v3", True)
    r = flagsmith.disable_for_segment("search_v3", None, {"trait": "country", "value": "JP", "others": ["JP", "US"]}, "INC-9")
    assert r["applied"] is True and r["served"] == {"off": 100} and r["outside"]["served"] == {"on": 100}
    pub = next(c for c in fake.calls if c[1] == "/api/v1/environments/70/features/101/versions/")
    made = pub[2]["feature_states_to_create"][0]
    assert made["feature_segment"]["priority"] == 0 and made["enabled"] is False
    assert not any(p.endswith("/create-segment-override/") for _, p, _ in fake.calls)


def test_read_only_the_person_makes_the_change_and_hypocenter_checks_it_landed(fake, tmp_path):
    from faultline import api
    _connect(tmp_path, read_only=True)
    assert "read-only" in connect.render(_connect(tmp_path, read_only=True))
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    aid, out = _approve(client, TENANT, iid)
    assert out["flagsmith"]["read_only"] and "in Flagsmith, turn search_v3 off" in out["flagsmith"]["how"]
    assert out["applied"]["state"] == "UNKNOWN" and not fake.writes()
    assert flagsmith.guarded_rollout(TENANT, "search_v3", 5)["reason"].startswith("read-only")
    fake.flip("search_v3", False)                             # the person does it in Flagsmith
    seen = flagsmith.poll_changes()["changes"]
    assert seen[0]["landed"][0]["state"] == "APPLIED"
    assert Graph(TENANT).read("MATCH (a:Action {id: $id}) RETURN a.applied AS s", {"id": aid}) == [{"s": "APPLIED"}]
    assert not fake.writes()


def test_the_cost_of_a_guilty_variant_from_its_own_experiment():
    flags = [{"role": "leader", "key": "search_v3", "change": "F-1", "verdicts": [
        {"verdict": "worse", "arm": "v2", "metric": "search_error", "arm_n": 80, "control_n": 1520, "arm_rate": 0.25,
         "control_rate": 0.01, "source": "flagsmith"}]}]
    k = flagsmith.cost(flags, [{"id": "F-1", "at": 1000}], [{"status": "executed", "at": 1150}])
    assert (k["exposed"], k["users"], k["share"], k["failed"], k["added"]) == (80, 1600, 0.05, 20, 19)
    assert (k["failed_all"], k["if_everyone"], k["rollout_to_fix_s"]) == (35, 400, 150)
    assert flagsmith.cost([{"role": "leader", "key": "x", "change": "F-1", "verdicts": []}], [], []) is None


def test_a_connected_tenant_is_listed_and_served(fake, tmp_path):
    from faultline import api
    _connect(tmp_path)
    c = TestClient(api.app)
    row = next(t for t in c.get("/api/tenants").json() if t["id"] == TENANT)
    assert row["kind"] == "connected" and row["title"] == "Northwind Search" and row["data"].endswith("linked to Flagsmith")
    assert c.get(f"/api/{TENANT}/board").status_code == 200 and c.get("/api/my_nobody/board").status_code == 404


def test_a_flag_turned_on_off_and_on_again_is_judged_by_its_last_change(fake, tmp_path):
    """Seen live on Northwind: the earlier on and off of the same flag survived as rivals and cost G6."""
    from faultline import api
    _connect(tmp_path)
    flagsmith.poll_changes()
    for on, ago in ((True, 600), (False, 400), (True, 90)):
        fake.flip("search_v3", on, at=time.time() - ago)
        flagsmith.poll_changes()
    iid = _incident(TestClient(api.app), TENANT)
    gate = tools.evidence_gate(Graph(TENANT), iid)
    assert gate["verdict"] == "confirmed", gate["headline"]
    gone = [s for s in gate["sweep"] if s["detail"].startswith("superseded")]
    assert len(gone) == 2 and all("search_v3 was changed again by" in s["detail"] for s in gone)


def test_alerts_that_cleared_before_an_incident_are_not_part_of_it(fake, tmp_path):
    """Seen live on Northwind: the last incident's cleared search-api alerts made search-api look like it was failing
    before the flag changed, and "search-api, no change" survived as a rival."""
    from faultline import api
    client = TestClient(api.app)
    _connect(tmp_path)
    flagsmith.poll_changes()
    now = time.time()
    client.post(f"/api/{TENANT}/alerts/alertmanager", json={"status": "resolved", "alerts": [
        {"status": "resolved", "labels": {"alertname": "Errors", "service": "search-api", "severity": "critical"},
         "annotations": {"summary": "earlier"}, "startsAt": _iso(now - 900), "endsAt": _iso(now - 600), "fingerprint": "old"}]})
    fake.flip("search_v3", True, at=now - 90)
    flagsmith.poll_changes()
    iid = _incident(client, TENANT)
    gate = tools.evidence_gate(Graph(TENANT), iid)
    assert gate["verdict"] == "confirmed", gate["headline"]


def test_flagsmiths_mcp_server_is_the_second_reading_of_a_fix(fake, tmp_path, monkeypatch):
    """After the fix, the flag's configuration is read through Flagsmith's MCP server; both readings must agree."""
    from faultline import api, flagsmith_mcp
    _connect(tmp_path)
    os.environ["FLAGSMITH_MCP_URL"] = "http://flagsmith-mcp.invalid/mcp"
    asked = []

    def mcp_call(tool, args):
        asked.append((tool, args))
        f = fake.features[101]
        return {"results": [{**f, "environment_feature_state": {"enabled": fake.states[101]["enabled"]}}]}
    monkeypatch.setattr(flagsmith_mcp, "call", mcp_call)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    _, out = _approve(client, TENANT, iid)
    assert asked[0][0] == "list_project_features" and asked[0][1]["search"] == "search_v3"
    assert out["flagsmith"]["config"] == {"via": "list_project_features", "ok": True, "says": "search_v3 is off in the environment"}
    assert out["flagsmith"]["applied"] is True


def test_when_the_configuration_and_what_users_get_disagree_the_fix_has_not_landed(monkeypatch):
    from faultline import flagsmith_mcp
    monkeypatch.setitem(os.environ, "FLAGSMITH_MCP_URL", "http://x/mcp")
    exp = {"status": "paused", "feature": {"multivariate_options": [{"id": 9, "key": "v2"}]},
           "experiment_rollout": {"enabled": True, "multivariate_feature_state_values": [
               {"multivariate_feature_option": 9, "percentage_allocation": 20}]}}
    monkeypatch.setattr(flagsmith_mcp, "call", lambda tool, args: exp)
    c = flagsmith_mcp.config_check("f", project="1", environment_key="k", environment_id=1, experiment_id=4, arm="v2")
    assert c == {"via": "get_experiment", "ok": False, "says": "experiment 4 (paused): v2 at 20%"}
    monkeypatch.setattr(flagsmith_mcp, "call", lambda tool, args: (_ for _ in ()).throw(OSError("refused")))
    assert flagsmith_mcp.config_check("f", project="1", environment_key="k", environment_id=1, experiment_id=4, arm="v2")["ok"] is None


def test_a_flags_own_experiment_counts_toward_the_judges_confidence(fake, tmp_path):
    """Two flags change in the same minute: on timing the judge can't tell them apart. Their experiments can."""
    from faultline import api
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 95)
    fake.flip("ranking_boost", True, at=time.time() - 90)
    flagsmith.poll_changes()
    iid = _incident(TestClient(api.app), TENANT)
    g = Graph(TENANT)
    plain = tools.rank_suspects(g, iid)
    assert plain["timing_only"] is None                     # no experiment: nothing moved
    for key, svc, verdict, rate in (("search_v3", "search-api", "worse", 0.3), ("ranking_boost", "ranking", "no_difference", 0.02)):
        flagsmith.record_experiment(g, exp_id=key, key=key, service=svc, metric="search_error", as_of=int(time.time()),
                                    arm={"arm": "v2", "verdict": verdict, "chance_to_win": 0.01 if verdict == "worse" else 0.5,
                                         "lift": 14.0, "ci_low": 5.0, "ci_high": 30.0, "control_n": 900, "arm_n": 100,
                                         "control_rate": 0.02, "arm_rate": rate})
    r = tools.rank_suspects(g, iid)
    lead = r["suspects"][0]
    assert lead["change"]["key"] == "search_v3" and lead["factors"]["experiment"] == 1.0
    rival = next(s for s in r["suspects"] if (s["change"] or {}).get("key") == "ranking_boost")
    assert rival["score"] < rival["experiment"]["score_before"]
    assert r["confidence"] == "high" and r["timing_only"]["confidence_p"] < r["confidence_p"]


def _verdict(g, chance, split="v2 for 5%"):
    flagsmith.record_experiment(g, exp_id="31", key="search_v3", service="search-api", metric="search_error",
                                as_of=int(time.time()), split=split,
                                arm={"arm": "v2", "verdict": "worse", "chance_to_win": chance, "lift": 14.0, "ci_low": 5.0,
                                     "ci_high": 30.0, "control_n": 1000, "arm_n": 60, "control_rate": 0.01, "arm_rate": 0.3})


def test_a_standing_approval_stops_a_small_canary_only_on_overwhelming_evidence(fake, tmp_path):
    """Two thresholds (Spotify Confidence): under 5% a person is alerted; under 1%, on a canary of at most 10%,
    a standing approval may stop it without one."""
    from faultline import api, execute, paging
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    iid = _incident(TestClient(api.app), TENANT)
    g = Graph(TENANT)
    aid = next(a["id"] for a in tools.list_actions(g, iid) if a["kind"] == "disable_flag")
    paging.grant_standing(g, "disable_flag", "search-api", "priya", uses=2, days=1)
    _verdict(g, 0.014)
    st = paging.try_standing(g, aid, tools.evidence_gate(g, iid))
    assert not st["fired"] and "1.4%, not under 1%" in st["reasons"][0]
    _verdict(g, 0.003, split="v2 for 20%")
    st = paging.try_standing(g, aid, tools.evidence_gate(g, iid))
    assert not st["fired"] and st["reasons"] == ["v2 serves 20% of users: auto-stop is only for canaries up to 10%"]
    _verdict(g, 0.003)
    st = paging.try_standing(g, aid, tools.evidence_gate(g, iid))
    assert st["fired"] and st["reasons"] == []
    out = execute.after_executed(g, TENANT, aid)
    assert out["flagsmith"]["applied"] and out["applied"]["state"] == "APPLIED"
    assert ("PATCH", "/api/v1/environments/nw-prod/featurestates/1001/", {"enabled": False}) in fake.calls


def test_the_drift_audit_on_any_project(fake, tmp_path, monkeypatch):
    from faultline import drift
    _connect(tmp_path)
    clean = drift.audit(sample=20)
    assert clean["ran"] and clean["flags"] == 4 and clean["findings"] == [] and clean["configuration_via"] == "the admin API"
    real = fake.__call__

    def served_on(method, path, body=None, auth=True, url=None, headers=None):    # dark_mode served on while it's off
        st, r = real(method, path, body, auth, url, headers)
        if path.startswith("/api/v1/identities/"):
            r = {"flags": [f if f["feature"]["name"] != "dark_mode" else {**f, "enabled": True} for f in r["flags"]]}
        return st, r
    monkeypatch.setattr(flagsmith, "_http", served_on)
    [f] = drift.audit(sample=20)["findings"]
    assert f["flag"] == "dark_mode" and f["kind"] == "off_but_served" and f["causes"] == ["no experiment or segment override explains it"]
    assert drift.latest(TENANT)["findings"][0]["flag"] == "dark_mode"
    os.environ["FLAGSMITH_READ_ONLY"] = "1"
    assert drift.audit()["ran"] is False


def test_recovery_seen_before_the_fix_lands_still_tells_flagsmith(fake, tmp_path, monkeypatch):
    """Seen live: the watchdog verified recovery while the approval was still checking the fix (sampling users,
    asking Flagsmith's MCP server); the approval then overwrote the verification and the healthy report never went."""
    from faultline import api, execute
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    g = Graph(TENANT)
    aid = next(a["id"] for a in tools.list_actions(g, iid) if a["kind"] == "disable_flag")
    tools.decide_action(g, aid, True, "priya")
    told = []
    monkeypatch.setattr(flagsmith, "report_health", lambda *a, **k: told.append(a[1]) or {"reported": True})
    real = flagsmith.apply_disable

    def slow(g_, a_):          # monitoring reports recovery while the fix is being checked
        g_.write("MATCH (a:Action {id: $id}) SET a.verified = true, a.verification = 'all alerts cleared'", {"id": a_})
        return real(g_, a_)
    monkeypatch.setattr(flagsmith, "apply_disable", slow)
    out = execute.after_executed(g, TENANT, aid)
    assert out["verification"]["verified"] is True and told == [True]
    assert g.read("MATCH (a:Action {id: $id}) RETURN a.verification AS t", {"id": aid}) == [{"t": "all alerts cleared"}]


def test_a_flag_remembers_its_incident_in_flagsmith(fake, tmp_path):
    """After a verified fix the flag carries the incident (a tag with what happened), and the next rollout reads it."""
    from faultline import api
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    now = time.time()
    iid = _incident(client, TENANT, now)
    _approve(client, TENANT, iid)
    for svc, dt, fp in (("search-api", -40, "sa"), ("web", -20, "w")):      # monitoring reports recovery
        client.post(f"/api/{TENANT}/alerts/alertmanager", json={"status": "resolved", "alerts": [
            {"status": "resolved", "labels": {"alertname": "Errors", "service": svc, "severity": "critical"},
             "annotations": {"summary": f"{svc} 5xx above 5%"}, "startsAt": _iso(now + dt), "endsAt": _iso(now + 5),
             "fingerprint": fp}]})
    [h] = flagsmith.flag_history("search_v3")
    assert h["tag"].startswith(f"{iid} · ") and h["what"].startswith(f"search_v3 caused {iid} on search-api")
    assert "Fixed: turned the flag off for everyone, verified by monitoring." in h["what"]
    assert flagsmith.flag_history("ranking_boost") == []                    # its service:ranking tag isn't an incident
    again = flagsmith.remember_incident(Graph(TENANT), iid, "search_v3", "x")
    assert again["remembered"] and len(flagsmith.flag_history("search_v3")) == 1   # once per incident and flag
    assert flagsmith.flag_history("search_v3")[0]["what"] == "x"                   # with the latest story


def test_a_flag_with_a_past_incident_starts_small(fresh, monkeypatch):
    from tests.test_flagsmith import _fake_flagsmith
    _fake_flagsmith(monkeypatch)
    monkeypatch.setattr(flagsmith, "flag_history", lambda key: [{"tag": "incident INC-501 (22 Nov)", "what": "v2 broke payments"}])
    out = flagsmith.guarded_rollout("kestrel", "new_payment_flow", 20)
    assert not out["started"] and out["reason"].startswith("new_payment_flow has caused 1 incident before (incident INC-501")
    assert "start at 5% or less" in out["reason"]
    assert flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5)["started"]


def test_the_api_key_and_webhook_secret_never_leave(fake, tmp_path, caplog):
    """A whole incident on a connected project, then everything Hypocenter shows or stores is searched for the
    organisation API key and the webhook secret: every graph property, every API response a person or a client reads,
    every MCP tool an agent can call (run_cypher included), and the logs. Only connect.env may hold them."""
    import logging
    from faultline import agent, api, watchdog
    caplog.set_level(logging.DEBUG)
    key = "ser.SENTINEL-KEY-4b1d9c0e7a"
    r = connect.connect("https://flagsmith.example", key, SERVICES, project="Northwind Search", environment="prod",
                        out=tmp_path / "connect.env", public_url="https://hypocenter.example")
    secret = os.environ["FLAGSMITH_WEBHOOK_SECRET"]
    assert secret and key in (tmp_path / "connect.env").read_text()             # connect.env does hold them, locally
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    _approve(client, TENANT, iid)
    watchdog.tick(TENANT)
    seen = [json.dumps(r, default=str)]
    seen += [json.dumps(row, default=str) for row in Graph(TENANT).read("MATCH (n) RETURN labels(n) AS l, properties(n) AS p")]
    seen += [json.dumps(row, default=str) for row in Graph(TENANT).read("MATCH ()-[e]->() RETURN type(e) AS t, properties(e) AS p")]
    for path in ("incidents", f"incidents/{iid}", f"incidents/{iid}/case", f"incidents/{iid}/gate", f"incidents/{iid}/flagsmith",
                 f"incidents/{iid}/timeline", f"incidents/{iid}/obvious", f"incidents/{iid}/postmortem.md", "flagsmith",
                 "flagsmith/watchdog", "flagsmith/drift", "flags", "board", "oncall", "memory"):
        got = client.get(f"/api/{TENANT}/{path}")
        seen.append(f"{path} {got.status_code} {got.text}")
    for tool, args in (("rank_suspects", {"incident_id": iid}), ("evidence_gate", {"incident_id": iid}),
                       ("who_changed_it", {"incident_id": iid}), ("who_got_it", {"incident_id": iid}),
                       ("obvious_fix", {"incident_id": iid}), ("argument", {"incident_id": iid}),
                       ("run_cypher", {"query": "MATCH (n) RETURN properties(n) AS p LIMIT 500"})):
        res, _, err = agent.call_tool(TENANT, tool, args)
        seen.append(f"{tool} {json.dumps(res, default=str)} {err}")
    seen += [rec.getMessage() for rec in caplog.records]
    text = "\n".join(seen)
    assert len(text) > 10_000                                                     # it did look at a lot
    leaks = [chunk[max(0, chunk.find(key[4:]) - 300):chunk.find(key[4:]) + 60] for chunk in seen if key[4:] in chunk]
    assert not leaks, f"the API key leaked: {leaks[:3]}"
    assert secret not in text, "the webhook secret leaked"


def test_connect_warns_about_a_variant_without_a_key(fake, tmp_path):
    """A variant with no key gets no exposures recorded: an experiment on it shows control only (Flagsmith cloud,
    27 Nov 2026). make connect names them."""
    fake.features[103]["multivariate_options"] = [{"id": 31, "string_value": "grid", "key": None}]
    r = _connect(tmp_path)
    assert r["experiments"]["keyless"] == ["dark_mode (grid)"]
    assert "variants with no key" in connect.render(r) and "give each a key" in connect.render(r)



def _fix(client, iid):
    return next(a for a in tools.list_actions(Graph(TENANT), iid) if a["kind"] == "disable_flag")


def test_a_fix_shows_its_exact_change_and_is_refused_if_flagsmith_changed(fake, tmp_path):
    """Like FlagRewind's drift check: the person approves the change they saw, on the state they saw. If the flag
    changed in Flagsmith since the proposal, the approval is refused and the plan is redone on what is there."""
    from faultline import api
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    a = _fix(client, iid)
    assert a["plan"]["change"] == ["turn search_v3 off for everyone (it is on now)"]
    assert a["plan"]["undo"] == ["turn search_v3 back on"] and a["plan"]["on"] == "on, no experiment"
    fake.flip("search_v3", False)                                     # someone already turned it off by hand
    r = client.post(f"/api/{TENANT}/actions/{a['id']}", json={"approve": True, "who": "priya"})
    assert r.status_code == 400 and "changed in Flagsmith since this fix was proposed" in r.json()["detail"]
    assert "it was on, no experiment, now off, no experiment" in r.json()["detail"]
    a = _fix(client, iid)
    assert a["status"] == "proposed" and a["plan"]["change"] == ["turn search_v3 off for everyone (it is off now)"]
    r = client.post(f"/api/{TENANT}/actions/{a['id']}", json={"approve": True, "who": "priya"})
    assert r.status_code == 200                                       # seen now: approving again goes through


def test_an_executed_fix_can_be_undone_after_a_person_says_yes(fake, tmp_path):
    """Like Firebreak's and FlagRewind's rollback: the state before the fix is kept, and an undo puts it back."""
    from faultline import api
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    iid = _incident(client, TENANT)
    aid, _ = _approve(client, TENANT, iid)
    fid = next(f for f, x in fake.features.items() if x["name"] == "search_v3")
    assert fake.states[fid]["enabled"] is False
    r = client.post(f"/api/{TENANT}/actions/{aid}/undo", json={"who": "priya"})
    assert r.status_code == 200, r.text
    u = r.json()
    assert u["kind"] == "restore_flag" and u["status"] == "proposed" and u["plan"]["change"] == ["turn search_v3 back on"]
    assert u["plan"]["cli"]["change"] == ["flagsmith flag enable search_v3 --yes --no-input"]     # and by hand, with the CLI
    assert fake.states[fid]["enabled"] is False                       # nothing changes before a person says yes
    assert client.post(f"/api/{TENANT}/actions/{aid}/undo").status_code == 400     # one undo at a time
    r = client.post(f"/api/{TENANT}/actions/{u['id']}", json={"approve": True, "who": "priya"})
    assert r.status_code == 200 and r.json()["flagsmith"]["how"] == "turned search_v3 back on"
    assert fake.states[fid]["enabled"] is True
    acts = {x["id"]: x for x in tools.list_actions(Graph(TENANT), iid)}
    assert acts[aid]["undone_by"] == u["id"] and acts[u["id"]]["applied"] == "APPLIED"
    assert tools.get_incident(Graph(TENANT), iid)["status"] == "open"   # the fix is taken back: the incident is open again

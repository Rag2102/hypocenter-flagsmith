"""Who got the guilty variant, from Flagsmith's identities, and a fix for only the segment that fails: alerts labelled
country=JP, a Flagsmith segment for it, and an override at priority 0 that serves it the flag off while everyone else
keeps the new version."""
from __future__ import annotations

import csv
import io
import time

from fastapi.testclient import TestClient

from faultline import flagsmith, ingest, tools
from faultline.db import Graph
from tests.test_connect import TENANT, _approve, _connect, _iso, fake  # noqa: F401 - the fixture

COUNTRIES = ["US", "US", "GB", "JP", "IN"]


def _shoppers(fake, n=60):
    fake.identities = [{"identifier": f"user-{i}", "traits": {"country": COUNTRIES[i % 5], "platform": ["web", "ios"][i % 2]}}
                       for i in range(n)]


def _page(client, dims, now=None):
    """search-api pages, then web: the same cascade as tests/test_connect.py, with extra labels on each alert."""
    now = now or time.time()
    for (svc, dt, fp), d in zip((("search-api", -40, "sa"), ("web", -20, "w")), dims):
        r = client.post(f"/api/{TENANT}/alerts/alertmanager", json={"alerts": [
            {"labels": {"alertname": "Errors", "service": svc, "severity": "critical", **d},
             "annotations": {"summary": f"{svc} 5xx above 5%"}, "startsAt": _iso(now + dt), "fingerprint": fp}]})
        assert r.status_code == 200, r.text
    return tools.list_incidents(Graph(TENANT), None)[0]["id"]


def _flag_on(fake, tmp_path):
    _connect(tmp_path)
    flagsmith.poll_changes()
    _shoppers(fake)
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()


def test_alert_labels_beyond_routing_are_dimensions():
    assert ingest.dimensions({"alertname": "x", "service": "a", "severity": "critical", "instance": "h:1", "job": "j",
                              "country": "JP", "platform": "ios", "empty": ""}) == {"country": "JP", "platform": "ios"}


def test_a_failure_in_one_country_is_fixed_for_that_country_only(fake, tmp_path):
    from faultline import api
    _flag_on(fake, tmp_path)
    client = TestClient(api.app)
    iid = _page(client, [{"country": "JP"}, {"country": "JP"}])
    g = Graph(TENANT)

    a = client.get(f"/api/{TENANT}/incidents/{iid}/affected").json()
    assert a["available"] and (a["got"], a["sample"], a["how"]) == (60, 60, "newest") and a["failing"] == {"country": "JP"}
    country = next(t for t in a["traits"] if t["trait"] == "country")
    assert {v["value"]: (v["got"], v["failing"]) for v in country["values"]} == {
        "US": (24, False), "GB": (12, False), "JP": (12, True), "IN": (12, False)}
    assert any(t["trait"] == "platform" for t in a["traits"])

    act = next(x for x in tools.list_actions(g, iid) if x["kind"] == "disable_flag")
    assert act["segment"]["trait"] == "country" and act["segment"]["value"] == "JP" and act["segment"]["outside"] == 48
    assert "for country = JP only" in act["summary"] and act["preview"]["verdict"] == "resolves"

    aid, out = _approve(client, TENANT, iid)
    fs = out["flagsmith"]
    assert fs["applied"] is True and "off for country = JP only" in fs["how"] and fs["served"] == {"off": 100}
    assert fs["outside"]["kept"] == 100                      # everyone else still gets the flag
    assert fake.states[101]["enabled"] is True               # not turned off for everyone
    seg = fake.segments[0]
    assert seg["name"] == f"hypocenter {iid}: country = JP" and fake.overrides[101][0]["priority"] == 0
    assert out["applied"]["state"] == "APPLIED"
    assert flagsmith.segment_fixed(g, "search_v3")["value"] == "JP"    # the guardrail watchdog stands down for it
    assert flagsmith.segment_fixed(g, "search_v3", since=int(time.time()) + 3600) is None   # not for a later experiment

    # after the fix nobody in JP gets it, but the case file still shows who did: it was read before the fix
    assert client.get(f"/api/{TENANT}/incidents/{iid}/affected").json()["got"] == 60
    rows = list(csv.reader(io.StringIO(client.get(f"/api/{TENANT}/incidents/{iid}/affected.csv").text)))
    assert rows[0] == ["identity", "flag", "served", "country", "platform"] and len(rows) == 61


def test_without_a_shared_dimension_the_fix_is_for_everyone(fake, tmp_path):
    from faultline import api
    _flag_on(fake, tmp_path)
    client = TestClient(api.app)
    # search-api pages for Japan and the incident opens on it (so the fix is proposed for Japan); then web pages
    # with no country: all of web fails, and the fix is widened to everyone before anyone approves it
    iid = _page(client, [{"country": "JP"}, {}])
    act = next(x for x in tools.list_actions(Graph(TENANT), iid) if x["kind"] == "disable_flag")
    assert act["segment"] is None and "not every alert is for country = JP" in act["widened"]
    assert client.get(f"/api/{TENANT}/incidents/{iid}/affected").json()["failing"] == {}
    aid, out = _approve(client, TENANT, iid)
    assert out["flagsmith"]["how"] == "turned the flag off for everyone" and not fake.overrides


def test_a_scope_that_stops_holding_is_widened_at_approval(fake, tmp_path):
    from faultline import api
    _flag_on(fake, tmp_path)
    client = TestClient(api.app)
    iid = _page(client, [{"country": "JP"}, {"country": "JP"}])
    g = Graph(TENANT)
    # a late alert lands without the rescope (written straight to the graph): approval checks the scope again
    g.write("""MATCH (s:Service {name: 'search-api'}) CREATE (:Alert {id: 'A-LATE', at: $at, severity: 'page',
               signal: 'search-api 5xx', source: 'alertmanager'})-[:FIRED_ON]->(s)""", {"at": int(time.time()) - 10})
    aid, out = _approve(client, TENANT, iid)
    assert "widened to everyone at approval" in out["flagsmith"]["widened"]
    assert out["flagsmith"]["how"] == "turned the flag off for everyone" and not fake.overrides


def test_a_segment_fix_can_be_widened_to_everyone_before_approval(fake, tmp_path):
    from faultline import api
    _flag_on(fake, tmp_path)
    client = TestClient(api.app)
    iid = _page(client, [{"country": "JP"}, {"country": "JP"}])
    act = next(x for x in tools.list_actions(Graph(TENANT), iid) if x["kind"] == "disable_flag")
    r = client.post(f"/api/{TENANT}/actions/{act['id']}/widen")
    assert r.status_code == 200
    act = next(x for x in tools.list_actions(Graph(TENANT), iid) if x["kind"] == "disable_flag")
    assert act["segment"] is None and "only" not in act["summary"]
    aid, out = _approve(client, TENANT, iid)
    assert out["flagsmith"]["how"] == "turned the flag off for everyone"
    assert client.post(f"/api/{TENANT}/actions/{act['id']}/widen").status_code == 400      # already executed


def test_read_only_says_how_to_fix_the_segment_and_writes_nothing(fake, tmp_path):
    from faultline import api
    _connect(tmp_path, read_only=True)
    flagsmith.poll_changes()
    _shoppers(fake)
    fake.flip("search_v3", True, at=time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    iid = _page(client, [{"country": "JP"}, {"country": "JP"}])
    aid, out = _approve(client, TENANT, iid)
    assert out["flagsmith"]["read_only"] and "create a segment country = JP" in out["flagsmith"]["how"]
    assert not fake.writes()


def test_a_fix_proposed_for_everyone_is_narrowed_when_the_pages_are_for_one_country(fake, tmp_path):
    from faultline import api
    _flag_on(fake, tmp_path)
    client = TestClient(api.app)
    iid = _page(client, [{}, {}])                              # no country yet: for everyone
    g = Graph(TENANT)
    act = next(x for x in tools.list_actions(g, iid) if x["kind"] == "disable_flag")
    assert act["segment"] is None
    # the unlabelled pages clear, and monitoring's per-country pages arrive
    g.write("MATCH (a:Alert) SET a.cleared_at = a.at - 1")
    _page(client, [{"country": "JP"}, {"country": "JP"}], now=time.time() + 5)
    act = next(x for x in tools.list_actions(g, iid) if x["kind"] == "disable_flag")
    assert act["segment"]["value"] == "JP"
    # widened by a person: it stays widened
    client.post(f"/api/{TENANT}/actions/{act['id']}/widen")
    flagsmith.rescope(g, iid)
    assert next(x for x in tools.list_actions(g, iid) if x["kind"] == "disable_flag")["segment"] is None


def test_the_obvious_fix_is_the_same_change_but_wider(fake, tmp_path):
    from faultline import api, proof
    _flag_on(fake, tmp_path)
    client = TestClient(api.app)
    iid = _page(client, [{"country": "JP"}, {"country": "JP"}])
    o = proof.obvious_fix(Graph(TENANT), iid)
    assert o["same"] and o["narrower"]["value"] == "JP"
    assert "Hypocenter's fix is narrower: off for country = JP only" in o["summary"]

"""Alerts from any monitoring tool (POST /api/{tenant}/alerts): the same incident, verdict and fix verification as an
Alertmanager page, from a few fields; a Datadog-style "Recovered" with no start time still clears its alert."""
from fastapi.testclient import TestClient

from faultline import api, seed, tools

T0 = seed.NOW + 7200


def _client():
    return TestClient(api.app)


def _deploy(c):
    return c.post("/api/kestrel/changes", json={"kind": "deploy", "service": "fraud-scoring", "version": "2.8.0",
                                                "author": "ade", "risk": "high", "at": T0,
                                                "summary": "fraud-scoring 2.8.0: model warm-up on first request"}).json()


ALERTS = [
    {"id": "dd-101", "service": "fraud-scoring", "summary": "fraud-scoring p99 4s", "severity": "critical", "at": T0 + 180},
    # Datadog's webhook template: the service as a tag, its transition and priority words, epoch milliseconds
    {"id": "dd-102", "tags": "env:prod,service:payments", "title": "payments p99 6s", "status": "Triggered",
     "severity": "P1", "at": (T0 + 300) * 1000},
    {"id": "dd-103", "labels": {"service": "checkout"}, "message": "checkout errors 9%", "at": T0 + 420},
]


def test_a_simple_json_alert_opens_the_incident_and_the_agents_name_the_deploy(fresh):
    with _client() as c:
        assert _deploy(c)["id"] == "D-6001"
        out = c.post("/api/kestrel/alerts", json={"alerts": ALERTS}).json()
        assert out["opened"] == ["INC-501"] and len(out["created"]) == 3
        assert out["investigations"][0]["root_cause"] == "D-6001"
        inc = tools.get_incident(fresh, "INC-501")
        assert inc["symptom"] == "checkout"
        # the same alerts again change nothing; one alert alone works too
        again = c.post("/api/kestrel/alerts", json={"alerts": ALERTS}).json()
        assert again["created"] == [] and again["opened"] == []
        one = c.post("/api/kestrel/alerts", json={"service": "nope", "summary": "x"}).json()
        assert one["ignored"][0]["service"] == "nope"
        assert c.post("/api/kestrel/alerts", content=b"not json", headers={"content-type": "application/json"}).status_code == 400


def test_a_recovered_alert_without_its_start_time_verifies_the_fix(fresh):
    with _client() as c:
        _deploy(c)
        c.post("/api/kestrel/alerts", json={"alerts": ALERTS})
        act = c.get("/api/kestrel/incidents/INC-501").json()["actions"][0]
        c.post(f"/api/kestrel/actions/{act['id']}", json={"approve": True, "who": "ade"})
        decided = fresh.read("MATCH (a:Action {id: $id}) RETURN a.decided_at AS t", {"id": act["id"]})[0]["t"]
        done = c.post("/api/kestrel/alerts", json={"alerts": [
            {"id": a["id"], "status": "Recovered", "ended_at": decided + 600} for a in ALERTS]}).json()
        assert done["created"] == [] and len(done["updated"]) == 3          # the same alerts, found by their id
        assert done["reverified"][0]["verified"] is True
        assert fresh.read("""MATCH (x:Alert) WHERE x.key STARTS WITH 'generic:dd-' AND x.cleared_at IS NULL
                             RETURN count(x) AS n""")[0]["n"] == 0

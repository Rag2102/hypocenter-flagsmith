"""Who changed the flag: from Flagsmith's webhook (any plan), the webhook for an experiment's rollout segment, or the
audit log for polled changes (paid plans; on a free plan its API answers with none, and the case file says so)."""
from __future__ import annotations

import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

from faultline import flagsmith, ingest
from faultline.db import Graph
from tests.test_connect import TENANT, _connect, _iso, fake  # noqa: F401 - the fixture
from tests.test_flagsmith import STATE, flag_updated


def _segment_state(exp_id, value="v1"):
    s = STATE(True, value, 20.0)
    return {**s, "feature_segment": {"segment": {"id": 40, "name": f"experiment-{exp_id}-rollout", "description": ""},
                                     "priority": 12}}


def test_a_webhook_says_who_changed_the_flag(fresh, monkeypatch):
    from faultline import api
    monkeypatch.setenv("FLAGSMITH_WEBHOOK_SECRET", "s3cret")
    monkeypatch.setenv("FLAGSMITH_TENANT", "kestrel")
    monkeypatch.setenv("FLAGSMITH_SERVICES", "new_payment_flow=payments")
    client = TestClient(api.app)
    body = json.dumps(flag_updated(STATE(True, "v1"), STATE(True, "v1", 25.0), by="maya@kestrel.dev")).encode()
    r = client.post("/api/flagsmith/webhook", content=body,
                    headers={"X-Flagsmith-Signature": hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()})
    w = flagsmith.who_changed(Graph("kestrel"), r.json()["id"])
    assert w["who"] == "maya@kestrel.dev" and w["kind"] == "person" and w["said_by"] == "Flagsmith's webhook"
    assert w["owner"]                                                      # who to page after asking her

    # the experiment's own start: Flagsmith sends it as the experiment-36-rollout segment's state
    seg = json.dumps(flag_updated(STATE(True, "v1"), _segment_state(36), by="dev@kestrel.dev")).encode()
    r = client.post("/api/flagsmith/webhook", content=seg,
                    headers={"X-Flagsmith-Signature": hmac.new(b"s3cret", seg, hashlib.sha256).hexdigest()})
    assert r.json() == {"recorded": False, "reason": "experiment 36's rollout changed by dev@kestrel.dev",
                        "experiment": 36, "author": "dev@kestrel.dev"}


def test_an_experiments_rollout_webhook_says_who_changed_it(fresh):
    g = Graph("kestrel")
    assert flagsmith.experiment_author_from_webhook(flag_updated(STATE(True, "v1"), STATE(True, "v1", 20.0))) is None
    ingest.record_change(g, "flag", "payments", "new_payment_flow: experiment started", int(time.time()), None, None,
                         "new_payment_flow", "on: v1", "on: v1, v2 for 20%", "high", "F-7000036")
    g.write("MATCH (c:Change {id: 'F-7000036'}) SET c.source = 'flagsmith', c.experiment = '36'")
    assert flagsmith.who_changed(g, "F-7000036")["who"] is None
    assert "no webhook when an experiment starts" in flagsmith.who_changed(g, "F-7000036")["why"]
    started = flagsmith.experiment_author_from_webhook(flag_updated(STATE(True, "v1"), _segment_state(36), by="dev@kestrel.dev"))
    flagsmith.note_experiment_author(g, **started)
    # later changes to the same segment (a ramp, Hypocenter's fix) are not who started it
    flagsmith.note_experiment_author(g, 36, "hypocenter", int(time.time()))
    w = flagsmith.who_changed(g, "F-7000036")
    assert (w["who"], w["kind"], w["source"]) == ("dev@kestrel.dev", "person", "rollout_webhook")
    assert w["did"] == "changed its experiment's rollout"           # a webhook can't say who started it: Flagsmith sends none


def test_polled_changes_read_the_audit_log_where_the_plan_shows_it(fake, tmp_path):
    _connect(tmp_path)
    flagsmith.poll_changes()                                   # baseline
    at = time.time()
    fake.flip("search_v3", True, at)
    out = flagsmith.poll_changes()
    w = flagsmith.who_changed(Graph(TENANT), out["changes"][0]["id"])
    assert w["who"] is None and "isn't visible to the API on this plan" in w["why"]     # a free plan: no entries

    flagsmith._audit_hidden.clear()                            # the same project on a plan with the audit log
    fake.audit = [{"id": 9, "created_date": _iso(at + 1), "log": "Flag state updated for feature: search_v3",
                   "author": {"email": "ana@northwind.dev", "first_name": "Ana", "last_name": "Ruiz"},
                   "is_system_event": False},
                  {"id": 8, "created_date": _iso(at - 3600), "log": "Flag state updated for feature: search_v3",
                   "author": {"email": "old@northwind.dev"}, "is_system_event": False}]
    fake.flip("search_v3", False, at + 60)
    fake.audit[0]["created_date"] = _iso(at + 61)
    out = flagsmith.poll_changes()
    w = flagsmith.who_changed(Graph(TENANT), out["changes"][0]["id"])
    assert (w["who"], w["kind"], w["said_by"]) == ("ana@northwind.dev", "person", "Flagsmith's audit log")
    assert w["audit_log"] == "Flag state updated for feature: search_v3"


def test_the_flagsmith_card_says_who_changed_the_guilty_flag(fake, tmp_path):
    from tests.test_connect import _incident
    from faultline import api
    _connect(tmp_path)
    flagsmith.poll_changes()
    fake.audit = [{"id": 1, "created_date": _iso(time.time() - 90), "log": "Flag state updated for feature: search_v3",
                   "author": {"email": "ana@northwind.dev"}, "is_system_event": False}]
    fake.flip("search_v3", True, time.time() - 90)
    flagsmith.poll_changes()
    client = TestClient(api.app)
    inc = _incident(client, TENANT)
    card = client.get(f"/api/{TENANT}/incidents/{inc}/flagsmith").json()
    lead = next(f for f in card["flags"] if f["key"] == "search_v3")
    assert lead["changed_by"]["who"] == "ana@northwind.dev" and lead["changed_by"]["kind"] == "person"


def test_hypocenters_own_fix_is_not_an_experiment_author(fresh):
    g = Graph("kestrel")
    at = int(time.time())
    ingest.record_change(g, "flag", "payments", "new_payment_flow: experiment started", at - 300, None, None,
                         "new_payment_flow", "on: v1", "on: v1, v2 for 20%", "high", "F-7000040")
    g.write("MATCH (c:Change {id: 'F-7000040'}) SET c.source = 'flagsmith', c.experiment = '40'")
    g.write("""MATCH (s:Service {name: 'payments'}), (c:Change {id: 'F-7000040'})
               CREATE (a:Action {id: 'ACT-X', kind: 'disable_flag', status: 'executed', decided_at: $at})-[:REVERTS]->(c),
                      (a)-[:TARGETS]->(s)""", {"at": at - 10})
    out = flagsmith.note_experiment_author(g, 40, "hypocenter", at, "new_payment_flow")
    assert "Hypocenter's own fix" in out["reason"] and flagsmith.who_changed(g, "F-7000040")["who"] is None
    # started by Hypocenter's guarded_rollout: it knows who asked
    flagsmith.note_experiment_author(g, 40, "ade@kestrel.dev", at - 300, "new_payment_flow", "guarded_rollout")
    w = flagsmith.who_changed(g, "F-7000040")
    assert (w["who"], w["did"], w["said_by"]) == ("ade@kestrel.dev", "started its experiment", "Hypocenter's guarded_rollout")

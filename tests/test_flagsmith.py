"""Flagsmith: webhooks in, Flagsmith's experiment verdict as gate check G9, and the fix out.

The payload shapes are the ones a self-hosted Flagsmith (open source, Nov 2026) sent and returned in the day-one
checks (flagsmith/FINDINGS.md); nothing here talks to a network.
"""
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from faultline import flagsmith, tools
from faultline.db import Graph

STATE = lambda enabled, value, split=0.0: {  # noqa: E731
    "enabled": enabled, "environment": {"id": 1, "name": "Production"},
    "feature": {"id": 1, "name": "new_payment_flow", "type": "MULTIVARIATE", "description": "checkout: new payment flow"},
    "feature_segment": None, "feature_state_value": value, "identity": None, "identity_identifier": None,
    "multivariate_feature_state_values": [{"id": 1, "multivariate_feature_option": {"id": 1, "value": "v2"},
                                           "percentage_allocation": split}]}


def flag_updated(old, new, at="2026-10-17T13:50:00Z", by="noor"):
    return {"event_type": "FLAG_UPDATED", "data": {"changed_by": by, "previous_state": old, "new_state": new,
                                                    "timestamp": at}}


# Flagsmith's results for the day-one experiment: checkout_error, control 43/963, v2 39/133.
RESULTS = {"variants": {"v2": {"n": 133, "sum": 39.0, "sum_squares": 39.0}, "control": {"n": 963, "sum": 43.0, "sum_squares": 43.0}},
           "inference": {"v2": {"lift": 5.567057177828291, "ci_low": 2.9767788594967977, "ci_high": 8.157335496159785,
                                "chance_to_win": 1.2634806632716433e-05}},
           "metric_id": 1}


def test_signature_is_hmac_sha256_of_the_raw_body():
    body = json.dumps(flag_updated(STATE(False, None), STATE(True, "v1"))).encode()
    sig = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert flagsmith.verify_signature(body, sig, "s3cret")
    assert not flagsmith.verify_signature(body + b" ", sig, "s3cret")
    assert not flagsmith.verify_signature(body, sig, "")          # no secret configured: refuse, never accept
    assert not flagsmith.verify_signature(body, None, "s3cret")


def test_a_flag_update_becomes_a_change_with_old_and_new_state():
    ch = flagsmith.change_from_webhook(flag_updated(STATE(True, "v1"), STATE(True, "v1", 25.0)),
                                       {"new_payment_flow": "payments"})
    assert ch["kind"] == "flag" and ch["service"] == "payments" and ch["key"] == "new_payment_flow"
    assert ch["old"] == "on: v1" and ch["new"] == "on: v1, v2 for 25%"
    assert ch["author"] == "noor" and ch["risk"] == "high"
    assert ch["summary"] == "new_payment_flow: on: v1 → on: v1, v2 for 25%"


def test_overrides_and_no_ops_are_not_rollouts():
    seg = STATE(True, "v2") | {"feature_segment": {"id": 3}}
    assert flagsmith.change_from_webhook(flag_updated(STATE(True, "v1"), seg), {}) is None
    ident = STATE(True, "v2") | {"identity": 9, "identity_identifier": "user-1"}
    assert flagsmith.change_from_webhook(flag_updated(STATE(True, "v1"), ident), {}) is None
    assert flagsmith.change_from_webhook(flag_updated(STATE(True, "v1"), STATE(True, "v1")), {}) is None
    assert flagsmith.change_from_webhook({"event_type": "AUDIT_LOG_CREATED", "data": {}}, {}) is None


def test_service_comes_from_the_map_or_the_flag_description():
    assert flagsmith.service_of("x", None, {"x": "auth"}) == "auth"
    assert flagsmith.service_of("y", "Rollout of the new path. service: users", {}) == "users"
    assert flagsmith.service_of("z", "no owner here", {}) is None


def test_flagsmiths_results_read_as_its_own_verdict():
    [v2] = flagsmith.interpret(RESULTS)
    assert v2["arm"] == "v2" and v2["verdict"] == "worse"            # chance to beat control 0.001%: losing
    assert round(v2["arm_rate"], 3) == 0.293 and round(v2["control_rate"], 3) == 0.045
    even = {**RESULTS, "inference": {"v2": {**RESULTS["inference"]["v2"], "chance_to_win": 0.48, "ci_low": -0.3, "ci_high": 0.4}}}
    assert flagsmith.interpret(even)[0]["verdict"] == "no_difference"
    small = {**RESULTS, "variants": {"v2": {"n": 30, "sum": 9.0}, "control": {"n": 963, "sum": 43.0}}}
    assert flagsmith.interpret(small)[0]["verdict"] == "not_enough_data"   # Flagsmith shows nothing under 50 per arm


def test_g9_clears_the_decoy_flag_on_inc_302(fresh):
    gt = tools.evidence_gate(fresh, "INC-302")
    assert gt["verdict"] == "confirmed" and gt["leader"].startswith("D-5201")
    g9 = next(c for c in gt["checks"] if c["id"] == "G9")
    assert g9["passed"] and "F-5202" in g9["detail"]
    decoy = next(s for s in gt["sweep"] if s["change"] == "F-5202")
    assert decoy["status"] == "rejected" and "G9" in decoy["failed"] and "no difference" in decoy["detail"]
    assert "Experiment (simulated)" in decoy["detail"]               # seeded data never claims to be Flagsmith's


def test_g9_fails_when_an_experiment_says_a_flag_the_verdict_ignores_hurts_users(fresh):
    flagsmith.record_experiment(fresh, exp_id="seed-profile-v2", key="profile_v2_reads", service="users",
                                metric="login_error", source="seed", as_of=0,
                                arm={"arm": "on", "verdict": "worse", "chance_to_win": 0.001, "lift": 2.1, "ci_low": 1.2,
                                     "ci_high": 3.0, "control_n": 1840, "arm_n": 204, "control_rate": 0.021,
                                     "arm_rate": 0.065})
    gt = tools.evidence_gate(fresh, "INC-302")
    g9 = next(c for c in gt["checks"] if c["id"] == "G9")
    assert not g9["passed"] and "profile_v2_reads" in g9["detail"]
    assert gt["verdict"] == "not_confident"                           # G9 is not a hard check: it says look again


def test_flag_check_on_the_leader():
    c = {"id": "F-1", "key": "new_payment_flow"}
    worse = flagsmith.interpret(RESULTS)[0] | {"metric": "checkout_error", "source": "flagsmith"}
    assert flagsmith_check(c, [worse])["passed"]
    assert "Flagsmith experiment" in flagsmith_check(c, [worse])["detail"]
    even = worse | {"verdict": "no_difference"}
    assert not flagsmith_check(c, [even])["passed"]
    assert tools._flag_check(c, []) is None                           # no experiment: nothing for G9 to read


def flagsmith_check(c, verdicts):
    return tools._flag_check(c, verdicts)


def test_the_webhook_route_records_a_signed_change(fresh, monkeypatch):
    from faultline import api
    monkeypatch.setenv("FLAGSMITH_WEBHOOK_SECRET", "s3cret")
    monkeypatch.setenv("FLAGSMITH_TENANT", "kestrel")
    monkeypatch.setenv("FLAGSMITH_SERVICES", "new_payment_flow=payments")
    client = TestClient(api.app)
    body = json.dumps(flag_updated(STATE(True, "v1"), STATE(True, "v1", 25.0))).encode()
    bad = client.post("/api/flagsmith/webhook", content=body, headers={"X-Flagsmith-Signature": "0" * 64})
    assert bad.status_code == 401
    sig = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    ok = client.post("/api/flagsmith/webhook", content=body, headers={"X-Flagsmith-Signature": sig})
    assert ok.status_code == 200 and ok.json()["recorded"], ok.text
    cid = ok.json()["id"]
    row = Graph("kestrel").read("""MATCH (c:Change {id: $id})-[:CHANGED]->(s:Service)
                                   RETURN c.kind AS kind, c.key AS key, c.old AS old, c.new AS new, c.source AS source,
                                          s.name AS svc""", {"id": cid})[0]
    assert row == {"kind": "flag", "key": "new_payment_flow", "old": "on: v1", "new": "on: v1, v2 for 25%",
                   "source": "flagsmith", "svc": "payments"}


def test_unlinked_tenants_never_call_flagsmith(fresh, monkeypatch):
    monkeypatch.delenv("FLAGSMITH_URL", raising=False)
    assert not flagsmith.linked("kestrel")
    assert flagsmith.sync("kestrel") == {"synced": False, "reason": "tenant not linked to Flagsmith"}
    assert flagsmith.apply_disable(fresh, "ACT-NOPE") is None
    assert flagsmith.after_verdict("kestrel", "INC-302", {"verdict": "confirmed"}) is None


@pytest.mark.parametrize("state, said", [(STATE(False, None), "off"), (STATE(True, "v1"), "on: v1"),
                                         (STATE(True, "v1", 10.0), "on: v1, v2 for 10%")])
def test_describe_state(state, said):
    assert flagsmith.describe_state(state) == said


def test_experiment_feature_may_be_nested_or_an_id():
    assert flagsmith._fid({"id": 4, "name": "new_payment_flow"}) == 4
    assert flagsmith._fid(4) == 4


def test_a_fix_that_never_landed_is_not_called_healthy(fresh, monkeypatch):
    for k, v in {"FLAGSMITH_URL": "http://flagsmith.invalid", "FLAGSMITH_API_KEY": "k", "FLAGSMITH_ENVIRONMENT": "e",
                 "FLAGSMITH_TENANT": "kestrel"}.items():
        monkeypatch.setenv(k, v)
    fresh.write("""MATCH (c:Change {id: 'F-5202'})
                   CREATE (:Action {id: 'ACT-T1', kind: 'disable_flag', status: 'executed', applied: 'NOT_APPLIED'})-[:REVERTS]->(c)""")
    out = flagsmith.after_recovery(fresh, {"action": "ACT-T1", "verified": True})
    assert out == {"reported": False, "reason": "the fix never landed in Flagsmith (NOT_APPLIED): not marking it healthy"}


def test_a_completed_experiment_with_a_variant_still_allocated_is_still_serving():
    roll = lambda pct: {"enabled": True, "rollout_percentage": 100,  # noqa: E731
                        "multivariate_feature_state_values": [{"multivariate_feature_option": 1, "percentage_allocation": pct}]}
    assert flagsmith.still_serving({"status": "running", "experiment_rollout": roll(0)})
    assert flagsmith.still_serving({"status": "completed", "experiment_rollout": roll(20)})   # Flagsmith keeps it live
    assert not flagsmith.still_serving({"status": "completed", "experiment_rollout": roll(0)})
    assert not flagsmith.still_serving({"status": "completed", "experiment_rollout": None})


def test_an_alert_that_fires_again_later_is_a_new_occurrence():
    """Alertmanager's fingerprint hashes the labels: the same alert firing next week has the same one."""
    from faultline import ingest
    first = {"fingerprint": "abc123", "startsAt": "2026-11-21T09:00:00Z", "labels": {"alertname": "CheckoutErrors"}}
    again = {**first, "startsAt": "2026-11-28T09:00:00Z"}
    resolved = {**first, "status": "resolved", "endsAt": "2026-11-21T09:10:00Z"}
    assert ingest._alert_id(first) != ingest._alert_id(again)
    assert ingest._alert_id(first) == ingest._alert_id(resolved)      # the recovery still finds its firing alert


def test_the_watchdog_knows_when_a_variant_is_still_served():
    from faultline import watchdog
    options = {7: {"key": "v2", "string_value": "v2"}}
    exp = lambda status, pct, enabled=True: {"status": status, "experiment_rollout": {  # noqa: E731
        "enabled": enabled, "rollout_percentage": 100,
        "multivariate_feature_state_values": [{"multivariate_feature_option": 7, "percentage_allocation": pct}]}}
    assert watchdog._serving(exp("running", 5), "v2", options)
    assert not watchdog._serving(exp("paused", 0), "v2", options)        # the fix: v2 at 0%, so the alert can clear
    assert not watchdog._serving(exp("running", 5, enabled=False), "v2", options)
    assert watchdog._serving(exp("completed", 20), "v2", options)       # stranded by Flagsmith: still served


def test_the_watchdog_does_nothing_for_an_unlinked_tenant(monkeypatch):
    from faultline import watchdog
    monkeypatch.delenv("FLAGSMITH_URL", raising=False)
    assert watchdog.tick("kestrel") == {"watching": False, "reason": "tenant not linked to Flagsmith"}
    assert watchdog.start() is False


def _fake_flagsmith(monkeypatch, experiments=(), metric_direction="down", keyed=True):
    """Link the tenant to a stub Flagsmith: one flag (new_payment_flow, variant v2), one metric, given experiments."""
    for k, v in {"FLAGSMITH_URL": "http://flagsmith.invalid", "FLAGSMITH_API_KEY": "k", "FLAGSMITH_ENVIRONMENT": "env1",
                 "FLAGSMITH_PROJECT": "2", "FLAGSMITH_TENANT": "kestrel", "FLAGSMITH_SERVICES": "new_payment_flow=payments"}.items():
        monkeypatch.setenv(k, v)
    flagsmith._features.clear()
    calls = []

    def call(method, path, body=None, auth=True, url=None, headers=None):
        calls.append((method, path, body))
        if "/features/?search=" in path:
            return 200, {"results": [{"id": 1, "name": "new_payment_flow", "description": "", "initial_value": "v1"}]}
        if path.endswith("/features/1/"):
            return 200, {"id": 1, "name": "new_payment_flow", "description": ""}
        if path.endswith("/mv-options/"):
            return 200, {"results": [{"id": 9, "key": "v2" if keyed else None, "string_value": "v2"}]}
        if path.endswith("/experiments/") and method == "GET":
            return 200, {"results": [dict(e) for e in experiments]}
        if "/experiments/" in path and method == "GET":
            return 200, next(dict(e) for e in experiments if path.rstrip("/").endswith(str(e["id"])))
        if path.endswith("/experiment-metrics/"):
            return 200, {"results": [{"id": 5, "name": "checkout_error", "direction": metric_direction}]}
        if "/featurestates/" in path:
            return 200, {"results": [{"identity": None, "feature_segment": None, "feature_state_value": "v1"}]}
        if path.endswith("/experiments/") and method == "POST":
            return 201, {"id": 33}
        if path.endswith("/start/"):
            return 200, {"status": "running", "started_at": "2026-11-21T10:00:00Z"}
        return 404, {}
    monkeypatch.setattr(flagsmith, "_call", call)
    return calls


def test_a_guarded_rollout_starts_small_with_a_guardrail(fresh, monkeypatch):
    calls = _fake_flagsmith(monkeypatch)
    out = flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5)
    assert out["started"] and out["experiment"] == 33 and out["service"] == "payments" and out["variant"] == "v2"
    assert out["preflight"]["decision"] in ("ship", "review")
    body = next(b for m, p, b in calls if m == "POST" and p.endswith("/experiments/"))
    assert body["metrics"] == [{"metric": "5", "expected_direction": "not_increase"}]
    assert body["experiment_rollout"]["multivariate_feature_state_values"] == [{"multivariate_feature_option": 9, "percentage_allocation": 5}]
    assert body["experiment_rollout"]["feature_state_value"] == {"type": "string", "value": "v1"}


def test_a_guarded_rollout_refuses_what_would_make_the_guardrail_meaningless(fresh, monkeypatch):
    _fake_flagsmith(monkeypatch)
    assert "at most 50" in flagsmith.guarded_rollout("kestrel", "new_payment_flow", 80)["reason"]
    _fake_flagsmith(monkeypatch, experiments=[{"id": 4, "feature": {"id": 1}, "status": "running"}])
    assert "one experiment per flag" in flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5)["reason"]
    stranded = {"id": 3, "feature": 1, "status": "completed", "experiment_rollout": {
        "enabled": True, "multivariate_feature_state_values": [{"multivariate_feature_option": 9, "percentage_allocation": 20}]}}
    _fake_flagsmith(monkeypatch, experiments=[stranded])
    assert "still serves a variant" in flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5)["reason"]
    _fake_flagsmith(monkeypatch, metric_direction="up")
    assert "can't be a guardrail" in flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5)["reason"]
    flagsmith._features.clear()
    _fake_flagsmith(monkeypatch, keyed=False)       # seen on Flagsmith cloud, 27 Nov 2026: the experiment showed control only
    assert "has no key" in flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5)["reason"]
    flagsmith._features.clear()
    monkeypatch.delenv("FLAGSMITH_URL")
    assert flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5) == {"started": False, "reason": "tenant not linked to Flagsmith"}


def test_the_mcp_server_marks_what_changes_things():
    from faultline import mcp_server
    tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()} if hasattr(mcp_server.server, "_tool_manager") else None
    if tools is None:
        import pytest
        pytest.skip("this MCP SDK keeps its tools elsewhere")
    assert tools["guarded_rollout"].annotations.destructive_hint is True
    assert tools["rollout_status"].annotations.read_only_hint is True and tools["rank_suspects"].annotations.read_only_hint is True


def test_a_live_incident_on_the_service_holds_a_guarded_rollout(fresh, monkeypatch):
    """The built-in demo incidents don't hold a real rollout (they live on the seed's frozen clock); a live one does."""
    from fastapi.testclient import TestClient as TC
    from faultline import api
    _fake_flagsmith(monkeypatch)
    TC(api.app).post("/api/kestrel/alerts/alertmanager", json={"alerts": [
        {"labels": {"alertname": "PaymentsErrors", "service": "payments", "severity": "critical"},
         "annotations": {"summary": "payments failing 9%"}, "startsAt": "2026-11-21T10:00:00Z", "fingerprint": "live-1"}]})
    out = flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5)
    assert not out["started"] and out["reason"].startswith("preflight says hold") and "INC-501" in out["reason"]
    assert flagsmith.guarded_rollout("kestrel", "new_payment_flow", 5, override_hold=True)["started"]


def test_the_case_files_flagsmith_card_on_inc_302(fresh):
    """Kestrel's decoy: the card lists profile_v2_reads as cleared, with its (simulated) experiment's numbers."""
    card = flagsmith.incident_card(fresh, "INC-302")
    f = next(x for x in card["flags"] if x["key"] == "profile_v2_reads")
    assert f["role"] == "rejected" and "G9" in f["failed"]
    v = f["verdicts"][0]
    assert v["verdict"] == "no_difference" and v["source"] == "seed" and (v["arm_n"], v["control_n"]) == (204, 1840)
    assert card["caught"] is None or card["caught"]["by"] == "monitoring"


def test_a_second_look_does_not_mark_a_flag_unhealthy_twice(fresh, monkeypatch):
    _fake_flagsmith(monkeypatch)
    sent = []
    monkeypatch.setattr(flagsmith, "report_health", lambda *a, **k: sent.append(a) or {"reported": True})
    monkeypatch.setattr(flagsmith, "guilty_flag", lambda g, gate: {"key": "new_payment_flow", "arm": "v2", "change": "F-1",
                                                                   "service": "payments", "evidence": "", "headline": ""})
    flagsmith.after_verdict("kestrel", "INC-302", {"verdict": "confirmed"})
    flagsmith.after_verdict("kestrel", "INC-302", {"verdict": "confirmed"})
    assert len(sent) == 1


def test_a_young_experiment_with_no_inference_yet_is_not_enough_data():
    """Seen live: a few seconds into an experiment Flagsmith returns an arm whose inference is null."""
    young = {"variants": {"v2": {"n": 3, "sum": 0.0}, "control": {"n": 4, "sum": 0.0}}, "inference": {"v2": None}}
    [v2] = flagsmith.interpret(young)
    assert v2["verdict"] == "not_enough_data" and v2["chance_to_win"] is None


def test_a_flagsmith_failure_never_stops_an_investigation(fresh, monkeypatch):
    from faultline import agent
    _fake_flagsmith(monkeypatch)
    monkeypatch.setattr(flagsmith, "sync", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("flagsmith down")))
    out = agent.investigate("kestrel", "INC-302")
    assert out["gate"]["verdict"] == "confirmed"
    assert out["flagsmith"]["sync"] == {"synced": False, "reason": "RuntimeError: flagsmith down"}


def test_counts_with_no_inference_from_flagsmith_are_judged_from_the_counts():
    """Seen live: Flagsmith returned 60 of 205 v2 shoppers failing against 3 of 912, and inference null for v2."""
    seen = {"variants": {"v2": {"n": 205, "sum": 60.0, "sum_squares": 60.0}, "control": {"n": 912, "sum": 3.0, "sum_squares": 3.0}},
            "inference": {"v2": None}}
    [v2] = flagsmith.interpret(seen)
    assert v2["verdict"] == "worse" and v2["computed_by"] == "hypocenter" and v2["chance_to_win"] < 0.001
    assert 40 < v2["lift"] < 200 and v2["ci_low"] > 10
    same = {"variants": {"v2": {"n": 205, "sum": 4.0, "sum_squares": 4.0}, "control": {"n": 912, "sum": 18.0, "sum_squares": 18.0}},
            "inference": {"v2": None}}
    assert flagsmith.interpret(same)[0]["verdict"] == "no_difference"
    young = {"variants": {"v2": {"n": 30, "sum": 9.0}, "control": {"n": 40, "sum": 0.0}}, "inference": {"v2": None}}
    assert flagsmith.interpret(young)[0]["verdict"] == "not_enough_data"


def test_a_clean_canary_is_ramped_one_step_at_a_time(fresh, monkeypatch):
    """Guided ramp (Flagger's steps, a person's yes at each): 5% → 20% only on a clean guardrail newer than the start."""
    running = {"id": 4, "feature": {"id": 1}, "status": "running", "started_at": "2026-11-21T10:00:00Z", "name": "c",
               "experiment_rollout": {"enabled": True, "rollout_percentage": 100, "feature_state_value": {"type": "string", "value": "v1"},
                                      "multivariate_feature_state_values": [{"multivariate_feature_option": 9, "percentage_allocation": 5}]}}
    calls = _fake_flagsmith(monkeypatch, experiments=[running])
    inner = flagsmith._call

    def call(method, path, body=None, auth=True, url=None, headers=None):
        if method == "PATCH" and path.endswith("/rollout/"):
            calls.append((method, path, body))
            return 200, {}
        if path.startswith("/api/v1/identities/"):
            return 200, {"flags": [{"feature": {"name": "new_payment_flow"}, "enabled": True, "feature_state_value": "v1"}]}
        return inner(method, path, body, auth, url, headers)
    monkeypatch.setattr(flagsmith, "_call", call)

    def verdict(v, as_of):
        flagsmith.record_experiment(fresh, exp_id="4", key="new_payment_flow", service="payments", metric="checkout_error",
                                    as_of=as_of, split="v2 for 5%", arm={"arm": "v2", "verdict": v, "chance_to_win": 0.5,
                                    "lift": 0.0, "ci_low": -0.2, "ci_high": 0.2, "control_n": 900, "arm_n": 60,
                                    "control_rate": 0.01, "arm_rate": 0.01})
    start = flagsmith._ts("2026-11-21T10:00:00Z")
    assert "too few users" not in str(flagsmith.ramp_status("kestrel", "new_payment_flow")["why"])
    verdict("no_difference", start - 10)                     # older than the start: not fresh evidence
    s = flagsmith.ramp_status("kestrel", "new_payment_flow")
    assert not s["ready"] and "no results newer than the last step" in s["why"][0] and (s["current"], s["next"]) == (5, 20)
    verdict("worse", start + 60)
    assert "fail more: stop, don't ramp" in flagsmith.ramp_status("kestrel", "new_payment_flow")["why"][0]
    verdict("no_difference", start + 120)
    assert "one step at a time" in flagsmith.ramp_rollout("kestrel", "new_payment_flow", 50)["reason"]
    out = flagsmith.ramp_rollout("kestrel", "new_payment_flow")
    assert out["ramped"] and (out["from"], out["to"], out["next"]) == (5, 20, 50)
    body = next(b for m, p, b in calls if m == "PATCH")
    assert body["multivariate_feature_state_values"] == [{"multivariate_feature_option": 9, "percentage_allocation": 20}]
    assert body["feature_state_value"] == {"type": "string", "value": "v1"}     # the whole rollout, or Flagsmith refuses


def test_the_watchdog_spends_its_5_percent_over_the_looks():
    """Read afresh at every look, Flagsmith's 5% paged about 13.8% of harmless canaries in an hour (blame_eval).
    The bar at look k is 5% x 6/(pi^2 k^2): over every look there could ever be, the bars add up to 5%."""
    from faultline import watchdog
    assert sum(watchdog.page_bar(k) for k in range(1, 100_000)) <= flagsmith.LOSING
    assert round(watchdog.page_bar(1), 4) == 0.0304 and round(watchdog.page_bar(2), 4) == 0.0076
    arm = {"verdict": "worse", "chance_to_win": 0.02, "arm_n": 60, "control_n": 1000}
    assert watchdog.clears_bar(arm, 1) and not watchdog.clears_bar(arm, 2)     # 2%: enough at the first look only
    assert not watchdog.clears_bar({**arm, "verdict": "no_difference", "chance_to_win": 0.001}, 1)
    assert watchdog.clears_bar({**arm, "chance_to_win": 0.004}, 1, flagsmith.AUTOSTOP_CHANCE)
    assert not watchdog.clears_bar({**arm, "chance_to_win": 0.004}, 3, flagsmith.AUTOSTOP_CHANCE)


def test_looks_too_early_to_judge_spend_nothing():
    """A look before both arms have 50 identities can't say "worse", so the count starts at the first that could."""
    from faultline import watchdog
    assert [watchdog.look(s) for s in (45, 344, 345, 3600)] == [1, 1, 2, 12]
    young = {"arm_n": 50, "control_n": 950}                      # just judgeable an hour in: its first real look
    assert watchdog.look(3600, young) == 1
    half = {"arm_n": 100, "control_n": 1900}                     # judgeable since about half an hour in
    assert watchdog.look(3600, half) == 7
    assert watchdog.look(3600, {"arm_n": 20, "control_n": 400}) == 12   # too few: counted from the start


def test_the_blame_eval_runs_on_flagsmiths_own_stats():
    from faultline import blame_eval
    if not blame_eval.STATS_PATH.exists():
        pytest.skip("make blame-eval copies Flagsmith's stats.py from the flagsmith/flagsmith image first")
    import numpy as np
    engine = blame_eval.Engine(blame_eval.load_flagsmith_stats())
    assert engine.result(40, 3, 40, 9)["inference"]["v2"] is None          # under Flagsmith's floor of 50
    hit = engine.result(1000, 10, 200, 40)["inference"]["v2"]
    assert hit["chance_to_win"] < 0.01 and round(hit["lift"]) == 19         # lower is better: v2 fails 20x more
    assert engine.verdict(1000, 10, 200, 40) == "worse" and engine.verdict(1000, 10, 200, 2) != "worse"
    rng = np.random.default_rng(1)
    cnt = blame_eval.simulate(rng, 3, 30, 500, 0.2, 0.01, 0.3)
    assert all(blame_eval.watch(engine, cnt, i, 30, "spent")[0] for i in range(3))   # a bad canary is paged


def test_the_sample_ratio_check_is_flagsmiths_test():
    """Flagsmith's srm_p_value, the same chi-squared test: an even split is fine, a 5% arm that lost most users isn't."""
    assert flagsmith.srm_p([500, 500], [0.5, 0.5]) == 1.0
    assert round(flagsmith.srm_p([391, 8188], [0.05, 0.95]), 3) == 0.060          # experiment 43 on 26 Nov: fine
    assert flagsmith.srm_p([40, 1960], [0.05, 0.95]) < flagsmith.SRM_BROKEN       # 40 where 100 were expected
    from faultline import blame_eval
    if blame_eval.STATS_PATH.exists():                                            # and it agrees with Flagsmith's own
        stats = blame_eval.load_flagsmith_stats()
        for obs, sh in (([391, 8188], [0.05, 0.95]), ([40, 1960], [0.05, 0.95]), ([30, 50, 20], [0.3, 0.5, 0.2])):
            assert abs(flagsmith.srm_p(obs, sh) - stats.srm_p_value(obs, sh)) < 1e-12


def test_a_broken_split_neither_blames_nor_clears():
    mr = {"variants": {"control": {"n": 1960, "sum": 20, "sum_squares": 20}, "v2": {"n": 60, "sum": 1, "sum_squares": 1}},
          "inference": {"v2": {"chance_to_win": 0.6, "lift": 1.4, "ci_low": -1, "ci_high": 4}}}
    payload = {"srm_p_value": None, "metrics": [mr]}
    split = flagsmith.split_check(payload, {"v2": 0.05, "control": 0.95})
    assert split["source"] == "hypocenter" and split["p"] < flagsmith.SRM_BROKEN
    [arm] = flagsmith.interpret(mr, split=split)
    assert arm["verdict"] == "broken_split" and arm["srm_p"] == split["p"]
    assert flagsmith.interpret(mr)[0]["verdict"] == "no_difference"               # what it said before: cleared
    assert flagsmith.split_check({**payload, "srm_p_value": 0.4}, None) == {"p": 0.4, "source": "flagsmith"}
    assert flagsmith.split_check(payload, {"v2": 0.5, "other": 0.5}) is None      # the split doesn't name the arms
    small = {"metrics": [{"variants": {"control": {"n": 95}, "v2": {"n": 4}}}]}
    assert flagsmith.split_check(small, {"v2": 0.04, "control": 0.96}) is None    # under 5 expected in v2
    check = tools._flag_check({"key": "new_payment_flow", "id": "F-1"}, [{**arm, "metric": "checkout_error"}])
    assert check["passed"] and "weren't split as the experiment says" in check["detail"]
    assert "timing and path evidence only" in check["detail"] and check["experiment"]["verdict"] == "broken_split"


def test_the_split_is_only_tested_while_it_stands(fresh):
    """Flagsmith's counts are totals since the start: after a ramp or a change, no one split describes them."""
    feature = {"mv": {7: {"key": "v2"}}}
    exp = lambda pct: {"id": 9901, "experiment_rollout": {"multivariate_feature_state_values": [  # noqa: E731
        {"multivariate_feature_option": 7, "percentage_allocation": pct}]}}
    assert flagsmith.steady_shares(fresh, exp(5), feature) == {"v2": 0.05, "control": 0.95}
    assert flagsmith.steady_shares(fresh, exp(5), feature) == {"v2": 0.05, "control": 0.95}
    assert flagsmith.steady_shares(fresh, exp(20), feature) is None               # changed since first seen
    assert flagsmith.steady_shares(fresh, exp(0), feature) is None                # the fix: v2 at 0%
    fresh.write("CREATE (:Ramp {experiment: '9902', flag: 'x', variant: 'v2', from: 5, to: 20, at: 1})")
    assert flagsmith.steady_shares(fresh, {**exp(20), "id": 9902}, feature) is None   # ramped


def test_a_flag_is_guilty_only_once_the_interval_clears_zero():
    """WeMakeDevs' scorecard post: "While that interval still spans zero, the data remains consistent with the
    variation being worse as well as better." Under 5% with the 95% interval spanning zero leans, it doesn't convict."""
    mr = lambda lo: {"variants": {"control": {"n": 900, "sum": 9, "sum_squares": 9}, "v2": {"n": 100, "sum": 3, "sum_squares": 3}},  # noqa: E731
                     "inference": {"v2": {"chance_to_win": 0.04, "lift": 2.0, "ci_low": lo, "ci_high": 4.1}}}
    assert flagsmith.interpret(mr(-0.1))[0]["verdict"] == "leaning_worse"
    assert flagsmith.interpret(mr(0.2))[0]["verdict"] == "worse"
    assert flagsmith.interpret(mr(-0.1), require_interval=False)[0]["verdict"] == "worse"     # the old rule
    [arm] = flagsmith.interpret(mr(-0.1))
    check = tools._flag_check({"key": "new_payment_flow", "id": "F-1"}, [{**arm, "metric": "checkout_error"}])
    assert check["passed"] and "still spans zero" in check["detail"] and "not proven yet" in check["detail"]
    clear = {**arm, "arm": "v3", "verdict": "no_difference", "metric": "checkout_error"}
    both = tools._flag_check({"key": "new_payment_flow", "id": "F-1"}, [clear, {**arm, "metric": "checkout_error"}])
    assert both["passed"] and both["experiment"]["verdict"] == "leaning_worse"   # leaning against it: never cleared
    from faultline import watchdog
    assert not watchdog.clears_bar(arm, 1)                                       # and the watchdog doesn't page on it


def test_an_experiment_fix_and_its_undo_are_spelled_out_exactly():
    snap = {"feature": "new_payment_flow", "feature_id": 1, "fingerprint": "abc123", "flag": None,
            "experiment": {"id": 46, "status": "running", "enabled": True, "rollout_percentage": 100,
                           "feature_state_value": {"type": "string", "value": "v1"},
                           "split": [{"option": 9, "key": "v2", "pct": 20}]}}
    p = flagsmith.plan(snap, "v2")
    assert p["change"] == ["pause experiment 46 (its results stay as evidence)",
                           "set v2 from 20% to 0% in experiment 46's rollout: everyone gets control"]
    assert p["undo"] == ["set v2 back to 20% in experiment 46's rollout", "start experiment 46 again"]
    assert p["on"] == "experiment 46 running, serving v2 for 20%"
    seg = flagsmith.plan(snap, "v2", {"trait": "country", "value": "JP"})
    assert "country = JP" in seg["change"][0] and "by hand" in seg["undo"][0]
    assert flagsmith.plan(None) is None


def test_the_fix_and_its_undo_as_flagsmith_cli_commands(monkeypatch):
    """The same change by hand with the Flagsmith CLI (v2.0.0), no key written out. Each kind was run as generated
    on 27 Nov 2026 and came back where it started: flag disable/enable on Flagsmith cloud, the experiment's
    pause/rollout/start through `flagsmith api` on self-hosted."""
    monkeypatch.setenv("FLAGSMITH_URL", "http://flagsmith.internal:8000")
    snap = {"feature": "new_payment_flow", "feature_id": 1, "fingerprint": "abc123", "flag": None,
            "experiment": {"id": 46, "status": "running", "enabled": True, "rollout_percentage": 100,
                           "feature_state_value": {"type": "string", "value": "it's v1"},
                           "split": [{"option": 9, "key": "v2", "pct": 20}]}}
    c = flagsmith.plan(snap, "v2")["cli"]
    assert c["setup"][1] == ('export FLAGSMITH_API_URL=http://localhost:8000 '
                             'FLAGSMITH_API_KEY_localhost_8000="$FLAGSMITH_API_KEY"; unset FLAGSMITH_API_KEY')
    x = "api/v1/environments/$FLAGSMITH_ENVIRONMENT/experiments/46"
    assert c["change"][0] == f"flagsmith api {x}/pause/ -X POST --no-input"
    assert '"percentage_allocation":0' in c["change"][1] and c["change"][1].endswith(f"{x}/rollout/ -X PATCH --input - --no-input")
    assert '"percentage_allocation":20' in c["undo"][0] and c["undo"][1] == f"flagsmith api {x}/start/ -X POST --no-input"
    assert "it'\"'\"'s v1" in c["change"][1]                       # a quote in a value can't break out of the echo
    monkeypatch.setenv("FLAGSMITH_URL", "https://api.flagsmith.com")
    plain = {**snap, "experiment": None, "flag": {"enabled": True, "value": None}}
    c = flagsmith.plan(plain)["cli"]
    assert len(c["setup"]) == 1                                    # cloud: the CLI's default host, no export needed
    assert c["change"] == ["flagsmith flag disable new_payment_flow --yes --no-input"]
    assert c["undo"] == ["flagsmith flag enable new_payment_flow --yes --no-input"]
    c = flagsmith.plan(snap, "v2", {"trait": "country", "value": "JP"}, "INC-501")["cli"]
    assert c["change"] == [] and c["undo"] == ["flagsmith flag delete new_payment_flow --segment 'hypocenter INC-501: country = JP' --yes --no-input"]
    for v in c["setup"] + c["undo"]:
        assert "ser." not in v and "API_KEY=" not in v.replace('="$FLAGSMITH_API_KEY"', "")

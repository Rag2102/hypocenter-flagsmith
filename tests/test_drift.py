"""The flag drift audit: a flag's configuration against what users actually get."""
from faultline import drift

FEATURE = {"name": "new_payment_flow", "mv": {9: {"id": 9, "key": "v2", "string_value": "v2"}}}
OFF = {"enabled": False, "feature_state_value": "v1", "multivariate_feature_state_values": []}
SPLIT = {"enabled": True, "feature_state_value": "v1",
         "multivariate_feature_state_values": [{"multivariate_feature_option": 9, "percentage_allocation": 20}]}


def _exp(status, pct=20, eid=25):
    return {"id": eid, "status": status, "experiment_rollout": {"enabled": True, "multivariate_feature_state_values": [
        {"multivariate_feature_option": 9, "percentage_allocation": pct}]}}


def test_off_but_an_experiment_still_serves_its_variant():
    """The kill switch that doesn't kill, measured on self-hosted Flagsmith: flag off, users still on v2."""
    f = drift.compare("new_payment_flow", OFF, FEATURE, {"v1": 79, "v2": 21}, 100, [_exp("running")], 1)
    assert f["kind"] == "off_but_served" and f["headline"] == "new_payment_flow is off, but 100 of 100 sampled users still get it"
    assert f["causes"][0].startswith("experiment 25 (running) serves v2 to 20%")
    assert f["fixes"][0].startswith("set v2 to 0% in experiment 25: turning the flag off doesn't stop an experiment")


def test_a_completed_experiment_still_serving_needs_an_admin():
    f = drift.compare("new_payment_flow", SPLIT, FEATURE, {"v1": 55, "v2": 45}, 100, [_exp("completed", 50)], 1)
    assert f["kind"] == "split_mismatch" and "experiment-25-rollout" in f["fixes"][0]


def test_a_split_within_chance_is_not_drift():
    assert drift.compare("new_payment_flow", SPLIT, FEATURE, {"v1": 77, "v2": 23}, 100, [], 0) is None
    assert drift.compare("new_payment_flow", OFF, FEATURE, {"off": 100}, 100, [], 3) is None   # overrides that change nothing


def test_a_segment_override_is_named_when_no_experiment_explains_it():
    f = drift.compare("new_payment_flow", OFF, FEATURE, {"off": 70, "v1": 30}, 100, [], 2)
    assert f["causes"] == ["2 segment overrides decide what some users get"]
    assert drift.expected(SPLIT, FEATURE) == {"v2": 0.2, "v1": 0.8} and drift.expected(OFF, FEATURE) == {"off": 1.0}

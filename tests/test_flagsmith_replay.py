"""Replay: what a real Flagsmith answered, read by Hypocenter's own code, and the fakes the other tests use held
against it. tests/fixtures/flagsmith/selfhosted (2.293.0, after make flagsmith-demo) and cloud (Northwind Search, after
make northwind-cloud-experiment, 27 Nov 2026), recorded with `make record-flagsmith`, keys removed.

A fake that drifts from Flagsmith passes every test and fails live: Flagsmith cloud's feature versioning and the
variant with no key were both found that way. These tests find the next one first."""
import json
from pathlib import Path

import pytest

from faultline import flagsmith

FIX = Path(__file__).parent / "fixtures" / "flagsmith"


def body(name: str, what: str):
    r = json.loads((FIX / name / f"{what}.json").read_text())
    assert r["status"] == 200, (name, what, r["status"])
    return r["body"]


def payload(name: str, eid: int) -> dict:
    return body(name, f"results_{eid}")["results"]["payload"]


def rows(b):
    return b.get("results", b) if isinstance(b, dict) else b


def feature(name: str, flag: str) -> dict:
    f = next(x for x in rows(body(name, f"features_search_{flag}")) if x["name"] == flag)
    return {**f, "mv": {o["id"]: o for o in rows(body(name, f"mv_options_{flag}"))}}


def test_hypocenter_reads_flagsmith_clouds_real_results():
    """The cloud incident's own numbers: search_ranker guilty on Flagsmith's inference, the decoy cleared."""
    p = payload("cloud", 1081)
    [arm] = flagsmith.interpret(p["metrics"][0])
    assert arm["verdict"] == "worse" and arm["ci_low"] > 0 and arm["computed_by"] is None    # Flagsmith's own numbers
    assert (arm["arm_n"], arm["control_n"]) == (176, 649) and round(arm["chance_to_win"], 3) == 0.016
    [decoy] = flagsmith.interpret(payload("cloud", 1082)["metrics"][0])
    assert decoy["verdict"] == "no_difference" and decoy["ci_low"] < 0 < decoy["ci_high"]
    assert p["srm_p_value"] is None                       # Flagsmith #9128: no split check, on cloud too


def test_hypocenter_reads_self_hosted_flagsmiths_real_results():
    exps = {e["id"]: e for e in rows(body("selfhosted", "experiments"))}
    guilty = next(i for i in exps if (exps[i].get("feature") or {}).get("name", exps[i].get("feature")) and
                  (FIX / "selfhosted" / f"results_{i}.json").exists() and
                  flagsmith.interpret(payload("selfhosted", i)["metrics"][0])[0]["verdict"] == "worse")
    [arm] = flagsmith.interpret(payload("selfhosted", guilty)["metrics"][0])
    assert arm["arm_rate"] > 10 * arm["control_rate"] and arm["ci_low"] > 0


def test_a_variant_without_a_key_leaves_flagsmith_with_control_only():
    """Cloud experiment 1055 (27 Nov), its variant created without a key: 226 searchers got v2 and Flagsmith recorded
    none of them. Hypocenter has nothing to judge v2 on, which is why guarded_rollout refuses such a variant and
    make connect names it."""
    p = payload("cloud", 1055)
    assert list(p["metrics"][0]["variants"]) == ["control"]
    assert flagsmith.interpret(p["metrics"][0]) == []
    for flag in ("search_ranker", "results_grid"):        # fixed since: every variant has its key
        assert all(o.get("key") for o in feature("cloud", flag)["mv"].values())


def test_the_split_check_and_the_rollout_on_real_answers():
    exp = body("cloud", "experiment_1082")
    shares = flagsmith.rollout_shares(feature("cloud", "results_grid"), exp["experiment_rollout"])
    assert shares == {"v2": 0.5, "control": 0.5}
    split = flagsmith.split_check(payload("cloud", 1082), shares)
    assert split["source"] == "hypocenter" and split["p"] > flagsmith.SRM_BROKEN    # a healthy 50/50: not broken


@pytest.mark.parametrize("name", ["selfhosted", "cloud"])
def test_what_hypocenter_reads_is_where_it_looks(name):
    """The fields Hypocenter's code reads, present in the real answers."""
    env = body(name, "environment")
    assert {"id", "api_key", "use_v2_feature_versioning"} <= set(env)
    exps = rows(body(name, "experiments"))
    assert exps and {"id", "feature", "status", "started_at"} <= set(exps[0])
    for p in sorted((FIX / name).glob("experiment_[0-9]*.json")):
        detail = body(name, p.stem)
        if detail["experiment_rollout"] is None:
            # newer Flagsmith (cloud): completing with a rollout decision removes the rollout; it serves nobody now
            assert detail["status"] == "completed" and not flagsmith.still_serving(detail)
            continue
        assert {"multivariate_feature_state_values", "rollout_percentage", "feature_state_value", "enabled"} <= set(detail["experiment_rollout"])
    for p in (FIX / name).glob("results_*.json"):
        res = json.loads(p.read_text())["body"]["results"]
        assert {"as_of", "payload"} <= set(res) and {"metrics", "srm_p_value"} <= set(res["payload"])
        for mr in res["payload"]["metrics"]:
            assert {"metric_id", "variants", "inference"} <= set(mr)
            assert all({"n", "sum", "sum_squares"} <= set(v) for v in mr["variants"].values())
    for p in (FIX / name).glob("mv_options_*.json"):
        assert all({"id", "key", "string_value", "default_percentage_allocation"} <= set(o) for o in rows(json.loads(p.read_text())["body"]))
    flags = body(name, "identity_flags")["flags"]
    assert flags and {"enabled", "feature_state_value", "feature"} <= set(flags[0]) and "name" in flags[0]["feature"]
    metrics = rows(body(name, "experiment_metrics"))
    assert metrics and {"id", "name", "direction", "aggregation"} <= set(metrics[0])


def _subset(fake, real, where="") -> list[str]:
    """Where the fake says something Flagsmith doesn't: a key it lacks, or a different type (None matches anything)."""
    if fake is None or real is None:
        return []
    if isinstance(fake, dict) and isinstance(real, dict):
        out = []
        for k, v in fake.items():
            if k not in real:
                out.append(f"{where}.{k}: not in Flagsmith's answer")
            else:
                out += _subset(v, real[k], f"{where}.{k}")
        return out
    if isinstance(fake, list) and isinstance(real, list):
        return _subset(fake[0], real[0], where + "[0]") if fake and real else []
    if isinstance(fake, bool) != isinstance(real, bool) or (type(fake) is not type(real) and not (
            isinstance(fake, (int, float)) and isinstance(real, (int, float)))):
        return [f"{where}: {type(fake).__name__} in the fake, {type(real).__name__} in Flagsmith"]
    return []


@pytest.mark.parametrize("name", ["selfhosted", "cloud"])
def test_the_fake_flagsmith_answers_in_flagsmiths_shape(name, monkeypatch):
    """tests/test_connect.py's FakeFlagsmith, asked the same things, must answer nothing Flagsmith wouldn't."""
    from tests.test_connect import FakeFlagsmith
    fake = FakeFlagsmith()
    fake.flip("search_v3", True)
    asks = {"projects": "/api/v1/projects/", "environments": "/api/v1/environments/?project=7",
            "environment": "/api/v1/environments/nw-prod/", "identity_flags": "/api/v1/identities/?identifier=u-1"}
    flag = "search_v3" if name == "cloud" else "new_payment_flow"
    asks |= {f"featurestates_{flag}": "/api/v1/environments/nw-prod/featurestates/?feature=101",
             f"features_search_{flag}": "/api/v1/projects/7/features/?search=search_v3"}
    gaps = []
    for what, path in asks.items():
        st, got = fake("GET", path, None, what != "identity_flags", None,
                       {"X-Environment-Key": "nw-prod"} if what == "identity_flags" else None)
        assert st == 200, (what, st)
        gaps += [f"{what}{g}" for g in _subset(got, body(name, what))]
    assert not gaps, "the fake drifted from Flagsmith:\n" + "\n".join(gaps)


@pytest.mark.parametrize("name", ["selfhosted", "cloud"])
def test_the_simulated_results_have_flagsmiths_shape(name):
    """blame_eval's simulated results (Engine.result) are read by the same interpret() as real ones: same shape."""
    from faultline import blame_eval

    class Stats:                                           # Flagsmith's VariantStats/compare_to_control, enough for the shape
        class VariantStats:
            def __init__(self, n, s, q):
                self.n, self.sum, self.sum_squares = n, s, q

        @staticmethod
        def compare_to_control(c, t):
            return type("I", (), {"lift": 1.0, "ci_low": 0.5, "ci_high": 1.5, "chance_to_win": 0.99})()

    sim = blame_eval.Engine(Stats).result(1000, 10, 200, 40)
    real = payload(name, next(int(p.stem.split("_")[1]) for p in sorted((FIX / name).glob("results_*.json"))
                              if len(payload(name, int(p.stem.split("_")[1]))["metrics"][0]["variants"]) == 2))["metrics"][0]
    assert not _subset(sim, real)


def test_the_shape_check_catches_a_drifted_fake():
    real = {"id": 1, "results": [{"key": "v2", "n": 3}], "srm_p_value": None}
    assert _subset({"id": 1, "results": [{"key": "v2"}]}, real) == []
    assert _subset({"identifier": "u"}, real) == [".identifier: not in Flagsmith's answer"]
    assert _subset({"results": [{"n": "3"}]}, real) == [".results[0].n: str in the fake, int in Flagsmith"]
    assert _subset({"srm_p_value": 0.4}, real) == []            # None in Flagsmith's answer matches anything

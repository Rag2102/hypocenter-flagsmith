"""Two flags that break only together (interaction.py). The statistics on the four groups of users on their own; the
metric parsing; then on Kestrel: two flags change together, neither has an experiment, and the incident is judged
from live traffic (groups already there: the fix is proposed at once) or by a four-way test a person approves
(Flagsmith and Prometheus stubbed). The single-flag case is left alone."""
import pytest
from fastapi.testclient import TestClient

from faultline import api, execute, flagsmith, interaction, seed, tools

T0 = seed.NOW + 7200
A, B = "new_payment_flow", "checkout_copy_v2"


def cells(base, a_only, b_only, both, n=2000):
    """failure rates per group -> {(a_on, b_on): (errors, requests)}"""
    return {(0, 0): (round(base * n), n), (1, 0): (round(a_only * n), n), (0, 1): (round(b_only * n), n),
            (1, 1): (round(both * n), n)}


def test_the_four_groups_say_together_alone_both_or_neither():
    assert interaction.judge(cells(0.02, 0.02, 0.021, 0.30), A, B)["verdict"] == "together"
    assert interaction.judge(cells(0.02, 0.30, 0.02, 0.31), A, B)["verdict"] == "a"
    assert interaction.judge(cells(0.02, 0.02, 0.30, 0.30), A, B)["verdict"] == "b"
    assert interaction.judge(cells(0.02, 0.20, 0.20, 0.38), A, B)["verdict"] == "both"
    assert interaction.judge(cells(0.02, 0.021, 0.019, 0.02), A, B)["verdict"] == "none"
    few = interaction.judge({**cells(0.02, 0.02, 0.02, 0.3), (1, 1): (3, 10)}, A, B)
    assert few["verdict"] == "too_few" and few["missing"] == ["both on"]
    v = interaction.judge(cells(0.02, 0.02, 0.021, 0.30), A, B)
    assert v["interaction"]["ci_low"] > 0.2                              # "both on" adds ~28 points beyond the two alone
    assert "break only together" in interaction.describe(v) and "Turning off one of them is enough" in interaction.describe(v)


def test_the_counts_come_from_the_apps_labels_and_other_flags_are_summed_over():
    series = [
        {"metric": {"flags": f"{B}=on,{A}=on,other=on", "outcome": "error"}, "value": [0, "30"]},
        {"metric": {"flags": f"{B}=on,{A}=on,other=off", "outcome": "error"}, "value": [0, "20"]},
        {"metric": {"flags": f"{B}=on,{A}=on,other=off", "outcome": "ok"}, "value": [0, "50"]},
        {"metric": {"flags": f"{B}=off,{A}=on", "outcome": "ok"}, "value": [0, "99.6"]},
        {"metric": {"flags": "unrelated=on", "outcome": "ok"}, "value": [0, "500"]},
    ]
    got = interaction.groups_from(series, A, B)
    assert got[(1, 1)] == (50, 100) and got[(1, 0)] == (0, 100) and got[(0, 0)] == (0, 0)
    assert interaction.groups_from([{"metric": {"flags": "x=on"}, "value": [0, "1"]}], A, B) is None
    assert interaction.parse_flags(f"{A}=on, {B}=off") == {A: True, B: False}
    assert interaction.counts("checkout", A, B, 0, 600) is None              # no Prometheus: can't judge, no error
    p = {"a": {"at": 1000}, "b": {"at": 1300}}
    assert interaction.since_both(p, now=1500) == 200                          # only traffic since both had changed
    assert interaction.since_both(p, now=1320) == 60 and interaction.since_both(p, now=99999) == 3600
    assert interaction.since_both({"a": {"at": None}, "b": {"at": None}}, now=5) == 600


@pytest.fixture()
def linked(monkeypatch):
    calls = {"split": [], "removed": []}
    monkeypatch.setattr(flagsmith, "linked", lambda t: t == "kestrel")
    monkeypatch.setattr(flagsmith, "sync", lambda *a, **k: {"synced": True})
    monkeypatch.setattr(flagsmith, "after_verdict", lambda *a, **k: None)
    monkeypatch.setattr(flagsmith, "split_off", lambda key, share, inc: calls["split"].append(key) or {
        "applied": True, "segment": {"id": len(calls["split"]), "name": f"hypocenter: {key}"},
        "how": f"turned {key} off for a random {share}% of users"})
    monkeypatch.setattr(flagsmith, "split_remove", lambda key, seg=None: calls["removed"].append(key) or {"removed": True})
    return calls


def _am(fp, svc, start):
    return {"status": "firing", "fingerprint": fp, "labels": {"alertname": "Errors", "service": svc, "severity": "page"},
            "annotations": {"summary": f"{svc} errors high"}, "startsAt": start}


def _incident():
    """Two flags change seconds apart with no experiment on either; then payments and checkout page."""
    with TestClient(api.app) as c:
        c.post("/api/kestrel/changes", json={"kind": "flag", "service": "payments", "key": A, "at": T0,
                                             "summary": f"{A}: v2 on for everyone", "risk": "high"})
        c.post("/api/kestrel/changes", json={"kind": "flag", "service": "checkout", "key": B, "at": T0 + 5,
                                             "summary": f"{B}: new pay button label for everyone", "risk": "low"})
        out = c.post("/api/kestrel/alerts/alertmanager", json={"alerts": [
            _am("p", "payments", T0 + 120), _am("c", "checkout", T0 + 240)]}).json()
    return out["opened"][0]


def test_two_flags_with_live_groups_are_judged_at_once_and_one_is_turned_off(fresh, linked, monkeypatch):
    monkeypatch.setattr(interaction, "counts", lambda svc, a, b, end, window: {
        k: v for k, v in zip(interaction.GROUPS, [cells(0.02, 0.02, 0.021, 0.31)[g] for g in interaction.GROUPS])}
        if a == A else {(x, y): v for (y, x), v in cells(0.02, 0.02, 0.021, 0.31).items()})
    iid = _incident()
    row = fresh.read("MATCH (x:Interaction)-[:FOR]->(:Incident {id: $i}) RETURN x.verdict AS v, x.a AS a, x.b AS b",
                     {"i": iid})
    assert row and row[0]["v"] == "together" and {row[0]["a"], row[0]["b"]} == {A, B}
    fixes = [a for a in tools.list_actions(fresh, iid) if a["kind"] == "disable_flag" and "break only together" in (a.get("reason") or "")]
    assert len(fixes) == 1 and B in fixes[0]["summary"]                 # the later change is the one turned off
    assert not linked["split"]                                           # judged from live traffic: nothing written
    with TestClient(api.app) as c:                                       # the read-only route and the same answer
        got = c.get(f"/api/kestrel/incidents/{iid}/interaction").json()
    assert got["verdict"] == "together" and got["newer"] == B


def test_without_the_four_groups_a_person_approves_a_four_way_test(fresh, linked, monkeypatch):
    state = {"cells": {**cells(0.0, 0.0, 0.0, 0.3), (1, 0): (0, 0), (0, 0): (0, 0), (0, 1): (0, 0)}}   # everyone has both
    monkeypatch.setattr(interaction, "counts", lambda svc, a, b, end, window:
                        state["cells"] if a == A else {(x, y): v for (y, x), v in state["cells"].items()})
    iid = _incident()
    test = next(a for a in tools.list_actions(fresh, iid) if a["kind"] == "interaction_split")
    assert test["status"] == "proposed" and "random 50%" in test["summary"]
    tools.decide_action(fresh, test["id"], True, "ade")
    started = execute.after_executed(fresh, "kestrel", test["id"])["interaction"]
    assert started["applied"] and sorted(linked["split"]) == sorted([A, B])   # two independent splits
    assert tools.get_incident(fresh, iid)["status"] == "open"                  # a test, not a fix
    fresh.write("MATCH (a:Action {id: $id}) SET a.pair = replace(a.pair, '\"until\": ' + toString($u), '\"until\": 0')",
                {"id": test["id"], "u": started["until"]})
    assert interaction.due(fresh) == [test["id"]]
    state["cells"] = cells(0.02, 0.02, 0.021, 0.30)                            # the four groups, measured
    out = interaction.finish(fresh, test["id"])
    assert out["verdict"] == "together" and out.get("fix")
    assert sorted(linked["removed"]) == sorted([A, B])                         # both splits taken down
    assert interaction.due(fresh) == []


def test_a_pair_that_breaks_together_is_found_even_when_one_flags_experiment_convicts_it(fresh, linked, monkeypatch):
    """Together, each flag's own experiment shows its users failing more (some of them have the other flag too), so
    a convicted flag must not stop the four-group check."""
    flagsmith.record_experiment(fresh, exp_id="exp-a", key=A, service="payments", metric="checkout_error",
                                arm={"arm": "v2", "verdict": "worse", "arm_rate": 0.15, "control_rate": 0.02, "arm_n": 300,
                                     "control_n": 900, "lift": 6.5, "ci_low": 3.0, "ci_high": 12.0, "chance_to_win": 0.001,
                                     "computed_by": "flagsmith"},
                                as_of=int(T0), source="flagsmith", name=f"{A} v2 at 20%", split="v2 20%",
                                status="running", started_at=int(T0))
    monkeypatch.setattr(interaction, "counts", lambda svc, a, b, end, window: cells(0.02, 0.02, 0.021, 0.30)
                        if a == A else {(x, y): v for (y, x), v in cells(0.02, 0.02, 0.021, 0.30).items()})
    iid = _incident()
    row = fresh.read("MATCH (x:Interaction)-[:FOR]->(:Incident {id: $i}) RETURN x.verdict AS v", {"i": iid})
    assert row and row[0]["v"] == "together"
    assert not [a for a in tools.list_actions(fresh, iid) if a["kind"] == "interaction_split"]   # no test needed


def test_a_flag_its_own_experiment_convicts_gets_no_four_way_test(fresh, linked, monkeypatch):
    flagsmith.record_experiment(fresh, exp_id="exp-a", key=A, service="payments", metric="checkout_error",
                                arm={"arm": "v2", "verdict": "worse", "arm_rate": 0.3, "control_rate": 0.004, "arm_n": 200,
                                     "control_n": 900, "lift": 70.0, "ci_low": 20.0, "ci_high": 150.0, "chance_to_win": 0.001,
                                     "computed_by": "flagsmith"},
                                as_of=int(T0), source="flagsmith", name=f"{A} v2 at 20%", split="v2 20%",
                                status="running", started_at=int(T0))
    everyone = {(1, 1): (60, 200), (0, 0): (0, 0), (1, 0): (0, 0), (0, 1): (0, 0)}     # no four groups to compare
    monkeypatch.setattr(interaction, "counts", lambda *a: everyone)
    iid = _incident()
    assert not fresh.read("MATCH (x:Interaction)-[:FOR]->(:Incident {id: $i}) RETURN x", {"i": iid})
    assert not [a for a in tools.list_actions(fresh, iid) if a["kind"] == "interaction_split"]    # nothing written

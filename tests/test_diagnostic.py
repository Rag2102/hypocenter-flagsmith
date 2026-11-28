"""The diagnostic split: a flag no experiment has measured leads a live incident, so Hypocenter offers a test beside the
fix. Approved, it turns the flag off for a random half of users (Flagsmith is stubbed here), measures the symptom's
error rate before and during (Prometheus is stubbed), records the evidence G9 reads, and judges again: convicted keeps
the split until the fix; cleared takes it down. The statistics are checked on their own too."""
import pytest
from fastapi.testclient import TestClient

from faultline import api, diagnostic, execute, flagsmith, seed, tools

T0 = seed.NOW + 7200


def _am(fp, svc, start):
    return {"status": "firing", "fingerprint": fp, "labels": {"alertname": "Errors", "service": svc, "severity": "page"},
            "annotations": {"summary": f"{svc} errors high"}, "startsAt": start}


@pytest.fixture()
def linked(monkeypatch):
    """Kestrel as the tenant linked to Flagsmith, with Flagsmith's writes recorded instead of sent."""
    calls = {"split": [], "removed": []}
    monkeypatch.setattr(flagsmith, "linked", lambda t: t == "kestrel")
    monkeypatch.setattr(flagsmith, "sync", lambda *a, **k: {"synced": True})
    monkeypatch.setattr(flagsmith, "after_verdict", lambda *a, **k: None)
    monkeypatch.setattr(flagsmith, "split_off", lambda key, share, inc: calls["split"].append(key) or {
        "applied": True, "served": {"off": 98, "v2": 102}, "sample": 200, "segment": {"id": 7, "name": f"hypocenter diagnostic: {key}"},
        "how": f"turned {key} off for a random {share}% of users"})
    monkeypatch.setattr(flagsmith, "split_remove", lambda key, seg=None: calls["removed"].append(key) or {"removed": True})
    return calls


def _incident(fresh):
    """new_payment_flow turned on for everyone on payments (no experiment), then payments and checkout page."""
    with TestClient(api.app) as c:
        c.post("/api/kestrel/changes", json={"kind": "flag", "service": "payments", "key": "new_payment_flow", "at": T0,
                                             "summary": "new_payment_flow: v2 on for everyone", "risk": "high"})
        out = c.post("/api/kestrel/alerts/alertmanager", json={"alerts": [
            _am("p", "payments", T0 + 120), _am("c", "checkout", T0 + 240)]}).json()
    return out["opened"][0]


def _approve(fresh, aid):
    tools.decide_action(fresh, aid, True, "ade")
    return execute.after_executed(fresh, "kestrel", aid)


def test_the_statistics_convict_clear_and_refuse_to_guess():
    guilty = diagnostic.judge((520, 10000), (262, 10100))          # errors halve with the flag off for half
    assert guilty["verdict"] == "worse" and guilty["chance_to_win"] < 0.025 and guilty["ci_low"] > 0.2
    innocent = diagnostic.judge((520, 10000), (509, 10100))        # nothing moves
    assert innocent["verdict"] == "no_difference"
    assert diagnostic.judge((5, 40), (2, 60))["verdict"] == "too_few"


def test_a_flag_with_no_experiment_gets_a_test_that_convicts_it(fresh, linked, monkeypatch):
    iid = _incident(fresh)
    acts = tools.list_actions(fresh, iid)
    diag = next(a for a in acts if a["kind"] == "diagnostic_split")
    assert diag["status"] == "proposed" and "random 50%" in diag["summary"]
    assert any(a["kind"] == "disable_flag" for a in acts)                          # the fix is offered beside it
    gate = tools.evidence_gate(fresh, iid)
    assert "no experiment on new_payment_flow" in next(c for c in gate["checks"] if c["id"] == "G9")["detail"]

    out = _approve(fresh, diag["id"])["diagnostic"]
    assert out["applied"] and linked["split"] == ["new_payment_flow"]
    assert tools.get_incident(fresh, iid)["status"] == "open"                      # a test, not a fix

    fresh.write("MATCH (a:Action {id: $id}) SET a.diag = $d", {"id": diag["id"], "d": __import__("json").dumps(
        {**out, "until": out["started"] - 1})})                                   # its window is over
    assert diag["id"] in diagnostic.due(fresh)
    answers = iter([(520, 10000), (262, 10100)])                                   # before, then during
    monkeypatch.setattr(diagnostic, "counts", lambda svc, end, win: next(answers))
    done = diagnostic.finish(fresh, diag["id"], "kestrel")
    assert done["verdict"] == "worse" and done["split_kept"] and linked["removed"] == []
    g9 = next(c for c in tools.evidence_gate(fresh, iid)["checks"] if c["id"] == "G9")
    assert g9["passed"] and "Hypocenter's diagnostic split" in g9["detail"] and "off for a random half" in g9["detail"]
    after = next(a for a in tools.list_actions(fresh, iid) if a["id"] == diag["id"])
    assert after["diag"]["result"]["verdict"] == "worse" and after["verified"] is True
    assert diagnostic.candidate(fresh, tools.evidence_gate(fresh, iid)) is None    # measured: no second test offered


def test_a_test_that_shows_nothing_clears_the_flag_and_takes_the_split_down(fresh, linked, monkeypatch):
    iid = _incident(fresh)
    diag = next(a for a in tools.list_actions(fresh, iid) if a["kind"] == "diagnostic_split")
    out = _approve(fresh, diag["id"])["diagnostic"]
    answers = iter([(520, 10000), (514, 10100)])
    monkeypatch.setattr(diagnostic, "counts", lambda svc, end, win: next(answers))
    done = diagnostic.finish(fresh, diag["id"], "kestrel")
    assert done["verdict"] == "no_difference" and not done["split_kept"] and linked["removed"] == ["new_payment_flow"]
    g9 = next(c for c in tools.evidence_gate(fresh, iid)["checks"] if c["id"] == "G9")
    assert not g9["passed"] and "cleared" in g9["detail"]


def test_no_test_without_flagsmith_or_when_an_experiment_already_measured_it(fresh, monkeypatch):
    iid = _incident(fresh)                                                          # not linked: nothing offered
    assert not any(a["kind"] == "diagnostic_split" for a in tools.list_actions(fresh, iid))

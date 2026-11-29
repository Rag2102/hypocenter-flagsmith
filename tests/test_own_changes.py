"""What Hypocenter does about an incident is never a suspect for it, and is never asked for twice.

Its fix comes back through Flagsmith's webhook as an ordinary flag change (`on -> off`, by the API key). On the same
flag it would inherit the culprit's experiment evidence, tie with it, and drag the verdict's confidence down; and a
judgement after recovery would propose the fix that already ran. Also here: a flag's past incidents are not listed
twice when its Flagsmith tag and the graph both have one, and alert titles don't carry Prometheus's false precision."""
from fastapi.testclient import TestClient

from faultline import api, flagcheck, ingest, seed, tools

T0 = seed.NOW + 7200


def _am(fp, svc, start):
    return {"status": "firing", "fingerprint": fp, "labels": {"alertname": "Errors", "service": svc, "severity": "page"},
            "annotations": {"summary": f"{svc} errors 4.754% (SLO 1%)"}, "startsAt": start}


def _incident():
    with TestClient(api.app) as c:
        c.post("/api/kestrel/changes", json={"kind": "flag", "service": "payments", "key": "new_payment_flow", "at": T0,
                                             "summary": "new_payment_flow: v2 on for everyone", "risk": "high"})
        out = c.post("/api/kestrel/alerts/alertmanager", json={"alerts": [
            _am("p", "payments", T0 + 120), _am("c", "checkout", T0 + 240)]}).json()
    return out["opened"][0]


def test_hypocenters_own_fix_is_not_a_suspect_and_is_not_proposed_again(fresh):
    iid = _incident()
    culprit = tools.rank_suspects(fresh, iid)["suspects"][0]["change"]["id"]
    fix = next(a for a in tools.list_actions(fresh, iid) if a["kind"] == "disable_flag")
    tools.decide_action(fresh, fix["id"], True, "ade")
    fresh.write("MATCH (a:Action {id: $id}) SET a.decided_at = $at", {"id": fix["id"], "at": T0 + 300})
    with TestClient(api.app) as c:          # the fix, as Flagsmith's webhook reports it a second later
        back = c.post("/api/kestrel/changes", json={"kind": "flag", "service": "payments", "key": "new_payment_flow",
                                                    "at": T0 + 301, "summary": "new_payment_flow: on -> off",
                                                    "author": "hypocenter"}).json()
    own = back.get("id") or back.get("change", {}).get("id")
    assert own in tools.own_changes(fresh)
    assert own in {c["id"] for c in tools._changes_near(fresh, ["payments"], T0 + 120)}     # in the window...
    ranked = tools.rank_suspects(fresh, iid)
    assert own not in {(s["change"] or {}).get("id") for s in ranked["suspects"]}           # ...but not a suspect
    assert ranked["suspects"][0]["change"]["id"] == culprit

    again = tools.propose_action(fresh, iid, "disable_flag", "payments", "Turn off new_payment_flow", change_id=culprit)
    assert again["already_executed"] and again["id"] == fix["id"]
    assert not [a for a in tools.list_actions(fresh, iid) if a["kind"] == "disable_flag" and a["status"] == "proposed"]


def test_a_flagsmith_tag_for_an_incident_in_the_graph_is_not_counted_twice():
    started = seed.NOW                                              # the day the incident began, and the day after
    import time
    day = time.strftime("%d %b", time.gmtime(started))
    nxt = time.strftime("%d %b", time.gmtime(started + 86400))
    p = {"incident": "INC-501", "at": started}
    assert flagcheck._same_incident(p, f"INC-501 · {day}") and flagcheck._same_incident(p, f"INC-501 · {nxt}")
    earlier = time.strftime("%d %b", time.gmtime(started - 3 * 86400))
    assert not flagcheck._same_incident(p, f"INC-501 · {earlier}")  # an earlier run that reused the id: its own
    assert not flagcheck._same_incident({"incident": "INC-501", "at": None}, f"INC-501 · {day}")


def test_alert_titles_round_long_percentages(fresh):
    assert ingest._tidy("checkout failures 4.754% (SLO 1%)") == "checkout failures 4.8% (SLO 1%)"
    assert ingest._tidy("errors 16.3% of 12%") == "errors 16.3% of 12%"
    iid = _incident()
    assert "4.8%" in tools.get_incident(fresh, iid)["title"] and "4.754" not in tools.get_incident(fresh, iid)["title"]


def test_the_fix_proof_clears_every_alert_its_own_change_explains(fresh):
    """Two alerts on payments (a page and the watchdog's guardrail): the causal chain reaches one, and the copy used to
    say the fix 'leaves payments, then explained by' the very change the fix turns off."""
    with TestClient(api.app) as c:
        c.post("/api/kestrel/changes", json={"kind": "flag", "service": "payments", "key": "new_payment_flow", "at": T0,
                                             "summary": "new_payment_flow: v2 for 20%", "risk": "high"})
        guard = {**_am("w", "payments", T0 + 50), "labels": {"alertname": "Guardrail", "service": "payments", "severity": "page"}}
        iid = c.post("/api/kestrel/alerts/alertmanager", json={"alerts": [
            _am("p", "payments", T0 + 60), _am("c", "checkout", T0 + 120), guard]}).json()["opened"][0]
    fix = next(a for a in tools.list_actions(fresh, iid) if a["kind"] == "disable_flag")
    mine = fix["preview"]["incidents"][0]
    assert fix["preview"]["verdict"] == "resolves" and mine["leaves"] == [] and mine["then_explained_by"] is None
    assert sum(c["service"] == "payments" for c in mine["clears"]) == 2
    assert len(fix["preview"]["predicted_clear"]) == 3          # verification expects all three to clear


def test_the_obvious_fix_is_the_newest_change_even_seconds_apart(fresh):
    """Two flags 5 s apart both read '0.8 min before': the obvious fix must still be the later one (the decoy)."""
    from faultline import proof
    with TestClient(api.app) as c:
        c.post("/api/kestrel/changes", json={"kind": "flag", "service": "payments", "key": "new_payment_flow", "at": T0,
                                             "summary": "new_payment_flow: v2 for 20%", "risk": "high"})
        decoy = c.post("/api/kestrel/changes", json={"kind": "flag", "service": "checkout", "key": "checkout_copy_v2",
                                                     "at": T0 + 5, "summary": "checkout_copy_v2: label test 50/50"}).json()
        iid = c.post("/api/kestrel/alerts/alertmanager", json={"alerts": [
            _am("p", "payments", T0 + 48), _am("c", "checkout", T0 + 50)]}).json()["opened"][0]
    out = proof.obvious_fix(fresh, iid)
    assert out["obvious"]["key"] == "checkout_copy_v2" and not out["same"], out["summary"]
    assert (decoy.get("id") or decoy.get("change", {}).get("id")) == out["obvious"]["change"]

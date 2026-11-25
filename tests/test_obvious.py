"""What the obvious fix would have done: undo the newest change before the incident, tried on a copy of the graph like
any fix, next to the change the judge blames."""
from fastapi.testclient import TestClient

from faultline import flagsmith, ingest, proof, tools
from faultline.db import list_tenants


def _client():
    return TestClient(__import__("faultline.api", fromlist=["app"]).app)


def test_when_the_newest_change_is_the_cause_it_says_so(fresh):
    o = proof.obvious_fix(fresh, "INC-302")
    assert o["same"] and o["obvious"]["change"] == o["hypocenter"] == "D-5201"
    assert "is the right one this time" in o["summary"] and "verdict" not in o


def test_undoing_the_newest_deploy_fixes_nothing_when_a_host_failed(fresh):
    o = proof.obvious_fix(fresh, "INC-305")
    assert not o["same"] and o["obvious"]["fix"] == "rollback" and o["hypocenter"] == "k8s-node-4 (shared host)"
    assert o["verdict"] == "clears nothing" and o["leaves"]
    assert o["then_explained_by"] == "k8s-node-4 (shared host)"
    assert "clears nothing" in o["summary"] and "keep failing" in o["summary"]


def test_a_newer_harmless_flag_is_the_obvious_fix_and_clears_nothing(fresh):
    """Hypocenter's demo in miniature: a harmless flag lands after the real cause, on the failing path. The obvious
    move turns it off, and on a copy of the graph that leaves checkout failing, still explained by the real cause."""
    start = tools.get_incident(fresh, "INC-301")["started"]
    ingest.record_change(fresh, "flag", "cart", "cart_banner_v2 on for everyone", start - 60, key="cart_banner_v2",
                         new="on", risk="low", change_id="F-9901")
    o = proof.obvious_fix(fresh, "INC-301")
    assert o["obvious"]["change"] == "F-9901" and o["obvious"]["fix"] == "disable_flag"
    assert not o["same"] and o["hypocenter"] == "C-5101"
    assert o["verdict"] == "clears nothing" and "checkout" in {a["service"] for a in o["leaves"]}
    assert o["then_explained_by"].endswith("(C-5101)") and o["then_is_hypocenters"]
    assert o["summary"].startswith("The obvious fix was to turn cart_banner_v2 off")


def test_after_the_real_fix_worked_it_is_judged_as_of_that_decision(fresh):
    """Once the right fix is approved its alerts clear. Asked afterwards, the copy is put back as it stood at the
    decision, so the wrong fix still leaves checkout failing instead of seeming to leave nothing."""
    start = tools.get_incident(fresh, "INC-301")["started"]
    ingest.record_change(fresh, "flag", "cart", "cart_banner_v2 on for everyone", start - 60, key="cart_banner_v2",
                         new="on", risk="low", change_id="F-9901")
    act = tools.propose_action(fresh, "INC-301", "revert_config", "payments-db", "Revert the pool", "C-5101",
                               also_for=["INC-304"])
    with _client() as c:
        assert c.post(f"/api/kestrel/actions/{act['id']}", json={"approve": True, "who": "t"}).json()["verification"]["verified"]
    assert not fresh.read("""MATCH (a:Alert)-[:FIRED_ON]->(:Service {name: 'checkout'}) WHERE a.cleared_at IS NULL
                             RETURN a.id""")                     # really fixed: nothing firing on checkout
    proof._obvious_cache.clear()
    o = proof.obvious_fix(fresh, "INC-301")
    assert o["obvious"]["change"] == "F-9901" and o["verdict"] == "clears nothing"
    assert "checkout" in {a["service"] for a in o["leaves"]} and o["then_explained_by"].endswith("(C-5101)")


def test_the_counterfactual_never_touches_the_real_graph(fresh):
    copies = {t for t in list_tenants() if t.startswith("proof_")}
    firing = fresh.read("MATCH (a:Alert) WHERE a.cleared_at IS NULL RETURN count(a) AS n")[0]["n"]
    proof._obvious_cache.clear()
    proof.obvious_fix(fresh, "INC-305")
    assert fresh.read("MATCH (a:Alert) WHERE a.cleared_at IS NULL RETURN count(a) AS n")[0]["n"] == firing
    assert {t for t in list_tenants() if t.startswith("proof_")} == copies


def test_what_each_minute_of_the_wrong_fix_costs(fresh, monkeypatch):
    """The guilty variant keeps failing users at the rate its own experiment measured: failures above control, over
    the time the experiment had run at its last refresh."""
    card = {"flags": [{"role": "leader", "key": "new_payment_flow", "service": "payments"}],
            "cost": {"flag": "new_payment_flow", "arm": "v2", "metric": "checkout_error", "exposed": 290, "added": 77,
                     "source": "flagsmith"}}
    monkeypatch.setattr(flagsmith, "incident_card", lambda g, i: card)
    flagsmith.record_experiment(fresh, exp_id="35", key="new_payment_flow", service="payments", metric="checkout_error",
                                as_of=1_000_120, started_at=1_000_000, arm={"arm": "v2", "verdict": "worse"})
    k = flagsmith.wrong_fix_cost(fresh, "INC-301")
    assert (k["window_s"], k["exposed_per_min"], k["added_per_min"]) == (120, 145.0, 38.5)
    card["cost"] = None
    assert flagsmith.wrong_fix_cost(fresh, "INC-301") is None


def test_the_case_file_route(fresh):
    with _client() as c:
        o = c.get("/api/kestrel/incidents/INC-305/obvious").json()
        assert o["verdict"] == "clears nothing" and o["cost"] is None    # a host failure has no experiment
        assert c.get("/api/kestrel/incidents/INC-302/obvious").json()["same"]
        assert c.get("/api/kestrel/incidents/INC-999/obvious").status_code == 404

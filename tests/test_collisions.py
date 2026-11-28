"""Rollout collisions: a flag starting while another flag is rolling out on a connected service gets a review reason,
because if something breaks the two land together and timing can't tell them apart. Not for the same flag, not for
an unconnected service, not once the other has settled."""
import time

from faultline import flagcheck, ingest, preflight


def _flag(g, svc, key, ago_s):
    ingest.record_change(g, "flag", svc, f"{key}: on for 20%", int(time.time()) - ago_s, key=key)


def test_a_rollout_next_to_another_flag_rolling_out_gets_a_review(fresh):
    _flag(fresh, "checkout", "checkout_copy_v2", 120)             # checkout calls payments
    out = preflight.preflight(fresh, "payments", "flag", flag="new_payment_flow")
    hit = [r for r in out["reasons"] if "timing can't tell the two apart" in r["text"]]
    assert hit and hit[0]["level"] == "review" and "checkout_copy_v2" in hit[0]["text"]
    assert "it calls payments" in hit[0]["text"]
    assert out["collisions"][0]["key"] == "checkout_copy_v2" and out["decision"] in ("review", "hold")
    # the pull-request check and the Flags page carry the same reason
    c = flagcheck.check_flag(fresh, "new_payment_flow", service="payments")
    assert any("timing can't tell the two apart" in r["text"] for r in c["reasons"])


def test_no_collision_with_itself_an_unconnected_service_or_a_settled_rollout(fresh):
    _flag(fresh, "payments", "new_payment_flow", 60)
    assert preflight.collisions(fresh, "payments", "new_payment_flow") == []          # its own last change
    _flag(fresh, "search", "search_ranker", 60)                                         # search and payments: siblings
    assert all(c["key"] != "search_ranker" for c in preflight.collisions(fresh, "payments", "new_payment_flow"))
    _flag(fresh, "checkout", "checkout_copy_v2", (preflight.COLLIDE_MIN + 5) * 60)     # settled
    assert all(c["key"] != "checkout_copy_v2" for c in preflight.collisions(fresh, "payments", "new_payment_flow"))

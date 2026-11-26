"""The rollout check in CI: the flags a pull request touches, found in its diff, and Hypocenter's verdict on each."""
from __future__ import annotations

import importlib.util
import time
from pathlib import Path

from fastapi.testclient import TestClient

from faultline import flagcheck, flagsmith, ingest, tools
from faultline.db import Graph

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "flag_check.py"
spec = importlib.util.spec_from_file_location("flag_check", SCRIPT)
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)

DIFF = '''diff --git a/flagsmith/shop/app.py b/flagsmith/shop/app.py
--- a/flagsmith/shop/app.py
+++ b/flagsmith/shop/app.py
@@ -120,1 +120,2 @@ def payments(body: dict) -> tuple[int, dict]:
-    flag = flagsmith().get_experiment_flag("new_payment_flow", identifier=body["user"])
+    flag = flagsmith().get_experiment_flag("new_payment_flow", identifier=body["user"], traits=t)
+    beta = flagsmith().is_feature_enabled("one_click_pay")
diff --git a/services.yml b/services.yml
--- a/services.yml
+++ b/services.yml
@@ -9,0 +10 @@ flags:
+  profile_v2_reads: users
'''


def test_the_diff_says_which_flags_are_touched_and_where():
    lines = fc.changed_lines(DIFF)
    assert ("flagsmith/shop/app.py", 121, "+", '    beta = flagsmith().is_feature_enabled("one_click_pay")') in lines
    hits = fc.touched(lines, {"new_payment_flow": "payments", "profile_v2_reads": "users", "dark_mode": "web"})
    assert set(hits) == {"new_payment_flow", "one_click_pay", "profile_v2_reads"}       # one_click_pay: read through the SDK
    assert hits["new_payment_flow"] == ["flagsmith/shop/app.py:120 (removed)", "flagsmith/shop/app.py:120 (added)"]
    assert hits["profile_v2_reads"] == ["services.yml:10 (added)"]


def test_services_yml_flags_section_is_read_without_yaml(tmp_path):
    p = tmp_path / "services.yml"
    p.write_text("name: x\nflags:\n  search_v3: search-api\n  dark_mode: 'web'\ncalls:\n  - web -> search-api\n")
    assert fc.services_yml_flags(str(p)) == {"search_v3": "search-api", "dark_mode": "web"}


def test_a_flag_that_caused_an_incident_is_reviewed_and_starts_small(fresh):
    g = Graph("kestrel")
    at = tools.now() - 3600
    ingest.record_change(g, "flag", "payments", "new_payment_flow: on", at, None, None, "new_payment_flow", "off", "on", "high", "F-9100")
    inc = tools.list_incidents(g, None)[0]["id"]
    tools.resolve_incident(g, inc, "F-9100", "new_payment_flow v2 broke payments")
    c = flagcheck.check_flag(g, "new_payment_flow")
    assert c["service"] == "payments" and c["decision"] in ("review", "hold") and c["first_step"] == flagsmith.HISTORY_MAX_PCT
    assert any(inc in r["text"] for r in c["reasons"]) and c["past"][0]["incident"] == inc


def test_a_flag_whose_experiment_says_its_users_fail_now_is_held(fresh):
    g = Graph("kestrel")
    flagsmith.record_experiment(g, exp_id="77", key="new_payment_flow", service="payments", metric="checkout_error",
                                arm={"arm": "v2", "verdict": "worse", "arm_rate": 0.29, "control_rate": 0.045,
                                     "arm_n": 133, "control_n": 963, "chance_to_win": 0.0001},
                                as_of=int(time.time()), status="running")
    c = flagcheck.check_flag(g, "new_payment_flow", service="payments")
    assert c["decision"] == "hold" and "v2 users fail more right now" in c["headline"]


def test_an_unmapped_flag_is_unknown_not_safe(fresh):
    c = flagcheck.check(Graph("kestrel"), ["one_click_pay"])
    assert c["decision"] == "unknown" and "isn't mapped to a service" in c["checks"][0]["headline"]


def test_the_routes_ci_calls(fresh):
    from faultline import api
    client = TestClient(api.app)
    assert client.get("/api/kestrel/flags").json()["flags"].get("profile_v2_reads") == "users"
    r = client.post("/api/kestrel/flagcheck", json={"flags": ["profile_v2_reads", "nope"], "summary": "PR: read path"})
    assert r.status_code == 200 and [c["flag"] for c in r.json()["checks"]] == ["profile_v2_reads", "nope"]
    md = fc.render(r.json(), {"profile_v2_reads": ["services.yml:10 (added)"]}, "http://hypocenter")
    assert md.startswith(fc.MARK) and "| `profile_v2_reads` | users |" in md and "touched at `services.yml:10 (added)`" in md

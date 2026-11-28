"""What the site's pages read: the engine, the on-call view, the whole graph, and break-it experiments on a copy."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from faultline import site
from faultline.db import list_tenants

ROOT = Path(__file__).resolve().parents[1]


def _client():
    return TestClient(__import__("faultline.api", fromlist=["app"]).app)


# what each experiment does to INC-302 / INC-301 on Kestrel: the leader after, and its confidence
AFTER = {"cut-path": ("C-5101", "medium"), "late-deploy": ("C-5101", "low"), "blind-auth": ("C-5101", "low"),
         "users-first": ("D-5201", "low"), "not-the-cause": ("C-5101", "low"), "low-risk": ("D-5201", "medium"),
         "pool-gone": ("payments-db (no change)", "high")}


@pytest.mark.parametrize("exp", ["cut-path", "late-deploy", "blind-auth", "users-first", "not-the-cause", "low-risk", "pool-gone"])
def test_each_experiment_moves_the_verdict_as_it_says(fresh, exp):
    r = site.break_it(fresh, exp)
    assert r["moved"]
    assert (r["after"]["leader"], r["after"]["confidence"]) == AFTER[exp]
    assert r["before"]["leader"] == ("C-5101" if r["experiment"]["incident"] == "INC-301" else "D-5201")


def test_experiments_run_on_a_copy_and_leave_the_real_graph_alone(fresh):
    copies = {t for t in list_tenants() if t.startswith("break_")}
    calls = fresh.read("MATCH ()-[r:CALLS]->(:Service {name: 'auth'}) RETURN count(r) AS n")[0]["n"]
    site.break_it(fresh, "cut-path")
    site.break_it(fresh, "not-the-cause")
    assert fresh.read("MATCH ()-[r:CALLS]->(:Service {name: 'auth'}) RETURN count(r) AS n")[0]["n"] == calls > 0
    assert fresh.read("MATCH (f:Feedback) RETURN count(f) AS n")[0]["n"] == 0
    assert {t for t in list_tenants() if t.startswith("break_")} == copies     # each copy is dropped


def test_the_shown_write_is_the_one_that_runs():
    assert [e["id"] for e in site.EXPERIMENTS] == list(AFTER)        # every experiment is checked above
    for e in site.EXPERIMENTS:
        shown = "\n".join(site.mutation(e))
        for q in e.get("cypher", []):
            assert "\n".join(line.strip() for line in q.strip().splitlines()) in shown


def test_oncall_pages_the_team_that_owns_the_blamed_service(fresh):
    d = site.oncall(fresh)
    by = {p["incident"]: p for p in d["pages"]}
    # INC-302 is noticed on mobile-bff but blamed on auth's deploy: Identity is paged, not mobile-bff's owners
    assert by["INC-302"]["blamed"] == "D-5201" and by["INC-302"]["team"] == "Identity"
    assert by["INC-302"]["page"]["name"] == "Sam Whitfield"
    assert by["INC-305"]["team"] == "Platform"
    assert all(t["now"] for t in d["teams"]) and len(d["teams"]) == 6
    now = {t["team"]: t["now"] for t in d["teams"]}
    assert now["Identity"]["name"] == "Sam Whitfield" and now["Checkout"]["name"] == "Priya Raman"   # the seed's on-call people
    assert all(x["from"] <= d["now"] < x["to"] for x in now.values())
    assert {t["team"]: t["next"]["name"] for t in d["teams"]}["Identity"] == "Noor Haddad"
    assert d["stats"]["open"] == len(d["pages"]) == 5


def test_explore_returns_the_whole_graph_past_the_tool_row_cap(fresh):
    d = site.explore(fresh)
    n = fresh.read("MATCH (n) RETURN count(n) AS n")[0]["n"]
    assert len(d["nodes"]) == n > 200 and len(d["edges"]) > 200
    keys = {x["key"] for x in d["nodes"]}
    assert all(e["source"] in keys and e["target"] in keys for e in d["edges"])
    only = site.explore(fresh, ["Service"])
    assert {x["label"] for x in only["nodes"]} == {"Service"} and len(only["nodes"]) == 24


def test_a_node_opens_with_its_neighbours(fresh):
    key = fresh.read("MATCH (s:Service {name: 'auth'}) RETURN id(s) AS k")[0]["k"]
    d = site.node(fresh, key)
    assert d["label"] == "Service" and d["props"]["name"] == "auth"
    assert {"CALLS", "CHANGED", "OWNED_BY"} <= {n["type"] for n in d["neighbours"]}
    with pytest.raises(KeyError):
        site.node(fresh, 10 ** 9)


def test_engine_reports_falkordb_and_every_graph(fresh):
    e = site.engine()
    assert e["engine"] == "FalkorDB" and e["version"].count(".") == 2
    kestrel = next(g for g in e["graphs"] if g["tenant"] == "kestrel")
    assert kestrel["nodes"] == fresh.read("MATCH (n) RETURN count(n) AS n")[0]["n"]


def test_the_removed_pages_are_gone(fresh):
    """Break it and Ship it? were taken out of the UI (28 Nov 2026); the pre-deploy check stays an API. On-call's
    page made way for Replay (the recorded run), and its API stays."""
    with _client() as c:
        for path in ("/break", "/preflight", "/oncall"):
            assert c.get(path).status_code == 404, path
        assert c.get("/api/experiments").status_code == 404
        assert c.get("/api/kestrel/preflight", params={"service": "auth"}).status_code == 200
        assert c.get("/api/kestrel/oncall").status_code == 200


def test_the_flags_page_reads_every_flag_from_the_graph(fresh):
    """The Flags page: each flag the tenant knows, with its service and its experiment's latest verdict, from the
    graph alone. Kestrel's seed has one simulated experiment, on profile_v2_reads."""
    with _client() as c:
        assert "/static/js/flags.js" in c.get("/flags").text
        assert c.get("/explore").status_code == 200          # out of the nav, still served
        flags = {f["key"]: f for f in c.get("/api/kestrel/flagsmith/flags").json()["flags"]}
    f = flags["profile_v2_reads"]
    assert f["service"] == "users"
    assert f["verdict"]["verdict"] == "no_difference" and f["verdict"]["source"] == "seed"
    assert f["changes"] and all("summary" in ch for ch in f["changes"])
    assert f["incidents"] == [] and f["health"] is None


def test_the_next_rollout_checks_for_every_flag(fresh):
    """GET /flagsmith/checks: the same per-flag check as POST /flagcheck, for every flag the tenant knows, and the
    open incidents' gates are run once for all of them (the same answer as checking one flag at a time)."""
    from faultline import flagcheck
    with _client() as c:
        got = c.get("/api/kestrel/flagsmith/checks").json()
    keys = sorted(flagcheck.known_flags(fresh))
    assert [x["flag"] for x in got["checks"]] == keys
    one = {k: flagcheck.check_flag(fresh, k)["decision"] for k in keys}
    assert {x["flag"]: x["decision"] for x in got["checks"]} == one
    assert got["decision"] in ("ship", "review", "hold")


def test_the_replay_page_plays_the_recorded_run():
    """Replay reads the recording the judge server and the Pages replay use; it must hold the run's live incident."""
    import json
    rec = json.loads((ROOT / "web" / "recorded" / "kestrel.json").read_text())
    live = [b["id"] for b in rec["responses"]["/api/kestrel/board"]["body"] if b.get("source") == "alertmanager"]
    assert live, "the recording has no live incident to replay"
    for part in ("", "/timeline", "/flagsmith", "/case"):
        assert f"/api/kestrel/incidents/{live[0]}{part}" in rec["responses"], part
    with _client() as c:
        assert "/static/js/replay.js" in c.get("/replay").text
        assert c.get("/static/recorded/kestrel.json").status_code == 200

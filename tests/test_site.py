"""The landing page at /, the incident room at /app, and the landing page's numbers kept equal to the eval output."""
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
LANDING = (ROOT / "web" / "landing.html").read_text()
RESULTS = (ROOT / "docs" / "rcaeval-results.md").read_text()


def _client():
    return TestClient(__import__("faultline.api", fromlist=["app"]).app)


def _table(title_row: str) -> dict:
    """method -> list of cells, from the markdown table whose header starts with `title_row`."""
    lines = RESULTS[RESULTS.index(title_row):].splitlines()
    out = {}
    for ln in lines[2:]:
        if not ln.startswith("|"):
            break
        cells = [c.strip() for c in ln.strip("|").split("|")]
        out[cells[0].strip("*")] = cells[1:]
    return out


ALL = {m: tuple(float(x) for x in re.findall(r"\d\.\d+", c[-1])[:2]) for m, c in _table("| method | RE2-OB").items()}
TT = _table("| method | AC@1 ours")


def _tt(method: str) -> tuple[float, float]:
    ac1_ours, ac1_pub, avg_ours, avg_pub = TT[method]
    return float(ac1_ours if ac1_ours != "–" else ac1_pub), float(avg_ours if avg_ours != "–" else avg_pub)


PAGES = {"/": "landing.js", "/hypocenter": "landing.js", "/app": "main.js", "/replay": "replay.js", "/flags": "flags.js", "/explore": "explore.js",
         "/results": "results.js"}


def test_every_page_is_served_with_its_own_script_and_nothing_missing():
    with _client() as c:
        for path, script in PAGES.items():
            r = c.get(path)
            assert r.status_code == 200, path
            assert f"/static/js/{script}" in r.text, path
            for ref in re.findall(r'(?:href|src)="/static/([^"]+)"', r.text):
                assert (ROOT / "web" / ref).is_file(), (path, ref)
    for js in (ROOT / "web" / "js").glob("*.js"):              # every module a page imports exists
        for ref in re.findall(r'from "\./([^"]+)"|import\("\./([^"]+)"\)', js.read_text()):
            assert (ROOT / "web" / "js" / (ref[0] or ref[1])).is_file(), (js.name, ref)


def test_the_results_teaser_on_the_landing_page_is_the_eval():
    teaser = LANDING[LANDING.index('class="res-cta"'):LANDING.index("</a>", LANDING.index('class="res-cta"'))]
    nums = re.findall(r"<b>([\d.–]+)", teaser)
    assert nums[0] == f"{ALL['Hypocenter (metrics)'][0]:.2f}"
    assert nums[1] == f"{_tt('Hypocenter (metrics)')[0]:.2f}" and f"NSigma {_tt('NSigma')[0]:.2f}" in teaser
    readme = (ROOT / "docs" / "hypocenter.md").read_text()   # the evaluation lives in the full write-up
    seeds = [float(x) for x in re.findall(r"→ ([\d.]+)% \(seed \d+\)", readme)]
    assert nums[2] == f"{min(seeds)}–{max(seeds)}"


def test_the_headline_numbers_match_the_eval():
    ac1 = ALL["Hypocenter (metrics)"][0]
    assert f'data-count="{ac1:.2f}" data-dec="2">{ac1:.2f}</p>' in LANDING
    assert f"NSigma {ALL['NSigma'][0]:.2f}" in LANDING and f"BARO {ALL['BARO'][0]:.2f}" in LANDING
    from faultline.api import PROOF
    hit, n = (int(x) for x in PROOF["real"].split("/"))
    assert n == 360 and round(hit / n, 2) == ac1          # the header badge in the app says the same thing


LINKED = {"FLAGSMITH_URL": "http://flagsmith.internal:8000", "FLAGSMITH_API_KEY": "k", "FLAGSMITH_ENVIRONMENT": "e",
          "FLAGSMITH_TENANT": "kestrel"}


def test_focus_mode_is_off_until_flagsmith_is_linked(monkeypatch):
    for k in (*LINKED, "HYPOCENTER_FOCUS"):
        monkeypatch.delenv(k, raising=False)
    with _client() as c:
        assert c.get("/api/health").json()["focus"] is None
        assert "/static/js/landing.js" in c.get("/", follow_redirects=False).text
        for k, v in LINKED.items():
            monkeypatch.setenv(k, v)
        h = c.get("/api/health").json()
        assert h["focus"] == "flagsmith" and h["flagsmith"] == {"tenant": "kestrel", "linked": True, "dashboard": "", "read_only": False, "changes": "poll",
                                                    "project": None}


def test_in_focus_mode_the_front_door_is_the_incident_room_and_the_full_site_stays_reachable(monkeypatch):
    monkeypatch.setenv("HYPOCENTER_FOCUS", "flagsmith")
    with _client() as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 307 and r.headers["location"] == "/app"
        assert "/static/js/landing.js" in c.get("/?focus=off").text
        r = c.get("/hypocenter", follow_redirects=False)                   # the old landing page, too
        assert r.status_code == 307 and r.headers["location"] == "/app"
        assert "/static/js/landing.js" in c.get("/hypocenter?focus=off").text


def test_focus_mode_can_be_turned_off_even_when_linked(monkeypatch):
    for k, v in LINKED.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HYPOCENTER_FOCUS", "off")
    with _client() as c:
        assert c.get("/api/health").json()["focus"] is None
        assert c.get("/", follow_redirects=False).status_code == 200

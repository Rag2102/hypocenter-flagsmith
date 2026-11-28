"""The static replay for GitHub Pages (scripts/build_replay.py): the incident room with no server at all."""
import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_replay", ROOT / "scripts" / "build_replay.py")
build_replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_replay)


def test_the_static_replay_needs_no_server(tmp_path):
    out = build_replay.build(tmp_path / "replay")
    html = (out / "index.html").read_text()
    assert html.index("replay-shim.js") < html.index("static/js/main.js")      # the shim answers before the app asks
    assert "Recorded run" in html and 'href="/static' not in html and 'src="/static' not in html
    for js in (out / "static" / "js").glob("*.js"):
        text = js.read_text()
        assert not re.search(r"""["'`]/(app|static)/?["'?`]""", text), js.name  # nothing absolute left to 404 on Pages
    rec = json.loads((out / "recorded" / "kestrel.json").read_text())
    assert any(k.endswith("/investigate/stream") for k in rec["responses"])
    shim = (out / "static" / "js" / "replay-shim.js").read_text()
    assert "window.EventSource" in shim and "405" in shim and "recorded/kestrel.json" in shim
    assert build_replay.rewrite_js('location="/app?x=1"; f("/static/a.js"); <a href="/">') == \
        'location="./index.html?x=1"; f("static/a.js"); <a href="./index.html">'


def test_the_blind_comparison_never_shows_the_answer():
    """docs/versus: each case's evidence is what Claude saw. It must not say which flag is guilty or what kind of
    case it is; only data/versus/truth.json (read by the scorer) does."""
    for p in sorted((ROOT / "docs" / "versus" / "cases").glob("c*.json")):
        text = p.read_text()
        case = json.loads(text)
        assert set(case) == {"incident", "now", "call_graph", "flag_changes", "alerts", "experiment_results"}, p.name
        for word in ("truth", "guilty", "decoy", "kind", "timing trap", "hidden", "no key", "thin"):
            assert word not in text, (p.name, word)
    from faultline import versus
    truth = {"a": {"truth": "x"}, "b": {"truth": None}, "c": {"truth": "x"}}
    got = versus.score({"a": {"flag": "x"}, "b": {"flag": "y"}, "c": {"flag": None}}, truth)
    assert (got["right"], got["innocent"], got["held_back"]) == (1, 1, 1)

"""make judge: the incident room on a recorded run, served by scripts/judge.py with Python's standard library alone."""
import importlib.util
import json
import re
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("judge", ROOT / "scripts" / "judge.py")
judge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(judge)

REC = {"tenant": "kestrel", "recorded_at": 1795700000, "commit": "abc1234", "responses": {
    "/api/health": {"status": 200, "type": "application/json", "body": {"ok": True}},
    "/api/kestrel/incidents?status=open": {"status": 200, "type": "application/json", "body": [{"id": "INC-501"}]},
    "/api/kestrel/incidents/INC-501/postmortem.md": {"status": 200, "type": "text/markdown", "body": "# INC-501"},
    "/api/kestrel/incidents/INC-501/investigate/stream": {"status": 200, "type": "text/event-stream", "body":
        'event: step\ndata: {"tool": "get_incident"}\n\nevent: done\ndata: {"ok": true}\n\n'}}}


def _serve():
    judge.PACE_S = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), judge.handler(REC))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _get(url, method="GET"):
    req = urllib.request.Request(url, method=method, data=b"{}" if method != "GET" else None)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.headers.get("content-type"), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("content-type"), e.read().decode()


def test_the_recorded_run_is_served_as_the_app_answered_it():
    srv, base = _serve()
    try:
        assert _get(base + "/api/health")[2] == '{"ok": true}'
        assert json.loads(_get(base + "/api/kestrel/incidents?status=open")[2]) == [{"id": "INC-501"}]
        st, ctype, body = _get(base + "/api/kestrel/incidents/INC-501/postmortem.md")
        assert st == 200 and ctype == "text/markdown" and body == "# INC-501"
        st, _, page = _get(base + "/app")
        assert st == 200 and "Recorded run" in page and "abc1234" in page and "/static/js/main.js" in page
        assert _get(base + "/static/js/util.js")[0] == 200
        assert _get(base + "/static/../faultline/api.py")[0] == 404                 # nothing outside web/
    finally:
        srv.shutdown()


def test_the_agents_play_back_and_nothing_can_change():
    srv, base = _serve()
    try:
        st, ctype, body = _get(base + "/api/kestrel/incidents/INC-501/investigate/stream?pace_ms=220")
        assert st == 200 and ctype == "text/event-stream" and body.index("event: step") < body.index("event: done")
        st, _, body = _get(base + "/api/kestrel/actions/ACT-1", "POST")              # approving a fix
        assert st == 405 and "recorded run" in json.loads(body)["detail"]
        st, _, body = _get(base + "/api/kestrel/never-recorded")
        assert st == 404 and "Not in this recording" in json.loads(body)["detail"]
        assert "isn't in the recording" in _get(base + "/api/kestrel/incidents/INC-9/investigate/stream")[2]
    finally:
        srv.shutdown()


def test_the_committed_recording_is_a_real_run():
    """web/recorded/kestrel.json, as `make record` saved it after `make flagsmith-demo`."""
    rec = json.loads((ROOT / "web" / "recorded" / "kestrel.json").read_text())
    r = rec["responses"]
    assert all(v["status"] == 200 for v in r.values())
    live = [b for b in r["/api/kestrel/board"]["body"] if b.get("source")]
    assert live, "the recording has the run's own incident"
    inc = live[0]["id"]
    for p in ("", "/case", "/gate", "/flagsmith", "/obvious", "/affected", "/timeline"):
        assert f"/api/kestrel/incidents/{inc}{p}" in r
    assert "event: done" in r[f"/api/kestrel/incidents/{inc}/investigate/stream"]["body"]
    text = json.dumps(rec)
    # no key: the CLI commands name the variable ($FLAGSMITH_API_KEY), never its value (the commit guard's pattern)
    assert not re.search(r"FLAGSMITH_API_KEY(_[A-Za-z0-9_]+)?=[A-Za-z0-9._-]{16,}", text)
    assert "ser." not in json.dumps(r["/api/health"])
    link = ROOT / "flagsmith" / "link.env"            # the local demo's real key, where it exists
    if link.exists():
        keys = [ln.split("=", 1)[1].strip() for ln in link.read_text().splitlines() if ln.startswith("FLAGSMITH_API_KEY=")]
        assert all(k and k not in text for k in keys)
    assert not re.search(r"/environment/(?!<environment>)[A-Za-z0-9_-]{12,}", text)     # no environment key in links

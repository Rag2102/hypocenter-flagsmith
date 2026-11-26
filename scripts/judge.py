#!/usr/bin/env python3
"""Hypocenter's incident room on a recorded real run: no Docker, no Flagsmith account, no keys. Python 3 alone.

    make judge                       # or: python3 scripts/judge.py [--port 8099] [--no-open]

The pages are the app's own (web/). Every /api/... request is answered from web/recorded/kestrel.json, which
`make record` saved from the running app straight after a real `make flagsmith-demo`: the case file, the evidence
gate, Flagsmith's experiment numbers, the approval and the verification are what that run produced. Nothing here
computes anything. "Run the four agents" plays back their recorded investigation, step by step. Anything that
would change something (approving a fix, resolving) is refused: `make flagsmith-demo` runs it all live.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PAGES = {"/app": "index.html", "/hypocenter": "landing.html", "/oncall": "oncall.html", "/explore": "explore.html",
         "/break": "break.html", "/preflight": "preflight.html", "/replay": "replay.html", "/results": "results.html"}
PACE_S = 0.22          # the live offline run spaces its steps the same way (pace_ms=220)
LIVE = "This is a recorded run, so nothing can change here. `make flagsmith-demo` runs it live, approvals included."


def load(tenant: str) -> dict:
    path = WEB / "recorded" / f"{tenant}.json"
    if not path.exists():
        sys.exit(f"{path} is missing: run `make flagsmith-demo` and then `make record` to make it")
    return json.loads(path.read_text())


def banner(rec: dict) -> bytes:
    when = datetime.fromtimestamp(rec["recorded_at"], timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    commit = f", commit {rec['commit']}" if rec.get("commit") else ""
    return (
        '<div id="recorded" style="position:sticky;top:0;z-index:9999;padding:6px 16px;font:13px/1.4 system-ui,sans-serif;'
        'background:#1c2c5b;color:#fff;text-align:center">'
        f"<b>Recorded run</b> &middot; {when}{commit} &middot; a real <code>make flagsmith-demo</code> on self-hosted "
        "Flagsmith, saved as the app answered it. The agents play back their recorded run; approving is off here: "
        "<code>make flagsmith-demo</code> runs it live.</div>").encode()


def handler(rec: dict):
    responses = rec["responses"]
    top = banner(rec)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):          # quiet: one line per miss only
            pass

        def _send(self, status: int, body: bytes, ctype: str):
            self.send_response(status)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(body)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj):
            self._send(status, json.dumps(obj).encode(), "application/json")

        def _stream(self, r):
            """The four agents' recorded event stream, one step every PACE_S as the live offline run paces it."""
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-store")
            self.end_headers()
            events = (r or {}).get("body", "").split("\n\n") if r else []
            if not events:
                events = ["event: error\ndata: " + json.dumps({"detail": "This investigation isn't in the recording. " + LIVE})]
            try:
                for ev in events:
                    if not ev.strip():
                        continue
                    self.wfile.write(ev.encode() + b"\n\n")
                    self.wfile.flush()
                    if ev.startswith("event: step"):
                        time.sleep(PACE_S)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):  # noqa: N802
            url = urlsplit(self.path)
            path, full = url.path, url.path + (f"?{url.query}" if url.query else "")
            if path.startswith("/api/"):
                if path.endswith("/investigate/stream"):
                    return self._stream(responses.get(path))
                r = responses.get(full) or responses.get(path)
                if r is None:
                    print(f"  not in this recording: {full}", file=sys.stderr)
                    return self._json(404, {"detail": "Not in this recording. " + LIVE})
                body = r["body"]
                if isinstance(body, str) and "json" not in r["type"]:
                    return self._send(r["status"], body.encode(), r["type"] or "text/plain; charset=utf-8")
                return self._json(r["status"], body)
            if path == "/favicon.ico":                   # the pages carry their icon inline
                self.send_response(204)
                return self.end_headers()
            if path == "/":
                self.send_response(302)
                self.send_header("location", "/app")
                return self.end_headers()
            if path in PAGES:
                html = (WEB / PAGES[path]).read_bytes()
                return self._send(200, html.replace(b"<body>", b"<body>" + top, 1) if b"<body>" in html
                                  else html.replace(b"<body", top + b"<body", 1), "text/html; charset=utf-8")
            if path.startswith("/static/"):
                f = (WEB / path[len("/static/"):]).resolve()
                if WEB.resolve() in f.parents and f.is_file():
                    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                    if f.suffix == ".js":
                        ctype = "text/javascript"
                    return self._send(200, f.read_bytes(), ctype)
            self._send(404, b"not found", "text/plain")

        def do_POST(self):  # noqa: N802
            self._json(405, {"detail": LIVE})

        do_PUT = do_PATCH = do_DELETE = do_POST

    return H


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8099")))
    ap.add_argument("--tenant", default="kestrel")
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    rec = load(a.tenant)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), handler(rec))
    live = next((b["id"] for b in (rec["responses"].get(f"/api/{a.tenant}/board") or {}).get("body") or []
                 if isinstance(b, dict) and b.get("source")), None)    # the recorded run's own incident, not a seeded one
    url = f"http://127.0.0.1:{a.port}/app" + (f"?incident={live}" if live else "")
    print(f"Hypocenter, recorded run ({len(rec['responses'])} responses): {url}   (Ctrl+C to stop)")
    if not a.no_open:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

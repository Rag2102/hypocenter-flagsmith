#!/usr/bin/env python3
"""Record what the incident room reads from the running app, for `make judge`. Python 3 alone.

    make flagsmith-demo && make record        # writes web/recorded/kestrel.json

Every GET the incident room makes for a tenant (the board, each case file, its gate, its Flagsmith card, why each
alert fired, the services, the memory tab, the watchdog and the drift audit), asked of the app at --base over HTTP,
as a browser would, and saved as it answered. First it asks for a fresh drift audit, the one the app runs by itself
every 10 minutes, so the recording doesn't show the one from before the fix. The agents' recorded investigations
(web/recorded/streams.json, from `python -m faultline.record`) are merged in. Nothing is computed here.
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "web" / "recorded"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="http://localhost:8090")
    ap.add_argument("--tenant", default="kestrel")
    ap.add_argument("--commit", default=None)
    a = ap.parse_args()
    got: dict[str, dict] = {}

    def call(path: str, method: str = "GET"):
        req = urllib.request.Request(a.base + path, method=method, headers={"content-type": "application/json"},
                                     data=b"{}" if method == "POST" else None)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, r.headers.get("content-type", ""), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("content-type", ""), e.read()

    def get(path: str):
        if path not in got:
            st, ctype, raw = call(path)
            try:
                body = json.loads(raw)
            except ValueError:
                body = raw.decode("utf-8", "replace")
            got[path] = {"status": st, "type": ctype, "body": body}
        return got[path]["body"]

    T = f"/api/{a.tenant}"
    st, _, _ = call(T + "/flagsmith/drift", "POST")
    print(f"fresh drift audit: HTTP {st}")
    for p in ("/api/health", "/api/engine", "/api/tenants"):
        get(p)
    for p in ("/board", "/graph", "/company", "/memory", "/memory/stats", "/memory/fixes", "/learning",
              "/flagsmith", "/flagsmith/flags", "/flagsmith/checks", "/flagsmith/watchdog", "/flagsmith/drift", "/incidents", "/incidents?status=open",
              "/incidents?status=resolved", "/oncall", "/explore", "/flags", "/depth"):
        get(T + p)
    for inc in get(T + "/incidents") or []:
        i = urllib.parse.quote(inc["id"])
        for p in ("", "/case", "/gate", "/flagsmith", "/obvious", "/affected", "/timeline", "/argument", "/depth",
                  "/spread", "/postmortem.md"):
            get(f"{T}/incidents/{i}{p}")
        full = got[f"{T}/incidents/{i}"]["body"]
        for al in (full.get("alerts") if isinstance(full, dict) else None) or []:
            if al.get("id"):
                get(f"{T}/alerts/{urllib.parse.quote(al['id'])}/why")
    for n in ((get(T + "/graph") or {}).get("nodes") or []):
        name = n.get("name") or n.get("id")
        if name:
            get(f"{T}/services/{urllib.parse.quote(name)}")
    streams = OUT / "streams.json"
    if streams.exists():
        got.update(json.loads(streams.read_text()))
        streams.unlink()
    rec = {"tenant": a.tenant, "recorded_at": int(time.time()), "commit": a.commit,
           "source": "make flagsmith-demo, then make record", "responses": got}
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{a.tenant}.json"
    # the Flagsmith dashboard links carry the environment's client-side key: public by design, but it is the
    # recorder's machine's, and the links can't open anywhere else, so it goes
    text = re.sub(r"(/environment/)[A-Za-z0-9_-]{12,}(?=/|\"|$)", r"\1<environment>", json.dumps(rec, separators=(",", ":")))
    path.write_text(text)
    bad = [p for p, r in got.items() if r["status"] != 200]
    print(f"recorded {len(got)} responses to {path} ({path.stat().st_size // 1024} KB)"
          + (f"; not 200: {', '.join(bad[:8])}" if bad else ""))


if __name__ == "__main__":
    main()

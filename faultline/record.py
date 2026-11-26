"""The four agents' investigations, recorded for `make judge`: one event stream per incident that isn't resolved.

    make record            # this, then scripts/record.py, which reads every page from the running app

Run in-process (the stream is the app's own /investigate/stream, offline playbook, unpaced) with Flagsmith unlinked
for the run, so re-running the agents reads the graph and writes nothing to Flagsmith: no second Feature Health
report, no fresher numbers than the run left. Written to web/recorded/streams.json; scripts/record.py merges it.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from . import api, flagsmith

OUT = Path(__file__).resolve().parents[1] / "web" / "recorded"


def streams(tenant: str = "kestrel") -> dict[str, dict]:
    c, T, got = TestClient(api.app), f"/api/{tenant}", {}
    with mock.patch.object(flagsmith, "linked", lambda tenant: False):
        for inc in c.get(T + "/incidents").json() or []:
            if inc.get("status") == "resolved":
                continue
            path = f"{T}/incidents/{inc['id']}/investigate/stream"
            r = c.get(path + "?pace_ms=0")
            got[path] = {"status": r.status_code, "type": "text/event-stream", "body": r.text}
    return got


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tenant", default="kestrel")
    a = ap.parse_args()
    got = streams(a.tenant)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "streams.json").write_text(json.dumps(got, separators=(",", ":")))
    print(f"recorded {len(got)} investigations: {', '.join(p.split('/')[4] for p in got)}")


if __name__ == "__main__":
    main()

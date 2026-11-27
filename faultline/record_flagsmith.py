"""Record what a real Flagsmith answers, for the replay tests (tests/test_flagsmith_replay.py). Keys removed.

    make record-flagsmith                 # self-hosted (the demo's Flagsmith) and, with KEY_FILE, Flagsmith cloud

Every GET Hypocenter makes, asked through Hypocenter's own client (flagsmith._call: the same paths, the same auth),
for the flags and experiments named: projects, environments, an environment, the flags (with their variants), one
flag, its variants, its states, the experiments, one experiment, its results, the metrics, the warehouse, the audit
log and an identity's flags. Saved as tests/fixtures/flagsmith/<name>/<what>.json, with every environment key,
API key, secret, email and person's name replaced, so the files can be committed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from . import flagsmith

ROOT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "flagsmith"
SECRET_FIELDS = {"api_key", "key_string", "secret", "client_api_key", "server_api_key", "webhook_url", "password", "token"}
PERSON_FIELDS = {"email", "first_name", "last_name", "author", "username"}


def scrub(obj, secrets: set[str]):
    """Every key, secret and person replaced; anything else kept as Flagsmith sent it."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in SECRET_FIELDS and isinstance(v, str) and v:
                out[k] = "<redacted>"
            elif k in PERSON_FIELDS and isinstance(v, str) and v:
                out[k] = "<person>"
            else:
                out[k] = scrub(v, secrets)
        return out
    if isinstance(obj, list):
        return [scrub(x, secrets) for x in obj]
    if isinstance(obj, str):
        for s in secrets:
            obj = obj.replace(s, "<redacted>")
        return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<person>@example.com", obj)
    return obj


def record(name: str, project: str, environment: str, flags: list[str], experiments: list[int]) -> Path:
    out = ROOT / name
    out.mkdir(parents=True, exist_ok=True)
    got: dict[str, dict] = {}

    def get(what, path, **kw):
        st, body = flagsmith._call("GET", path, **kw)
        got[what] = {"status": st, "body": body}
        return body if st == 200 else None

    projects = flagsmith._rows(get("projects", "/api/v1/projects/"))
    proj = next(p for p in projects if p["name"] == project)
    envs = flagsmith._rows(get("environments", f"/api/v1/environments/?project={proj['id']}"))
    env = next(e for e in envs if e["name"] == environment)
    ek = env["api_key"]
    secrets = {ek, os.environ.get("FLAGSMITH_API_KEY", "")} - {""}
    os.environ.update({"FLAGSMITH_ENVIRONMENT": ek, "FLAGSMITH_PROJECT": str(proj["id"])})
    get("environment", f"/api/v1/environments/{ek}/")
    for f in flags:
        rows = flagsmith._rows(get(f"features_search_{f}", f"/api/v1/projects/{proj['id']}/features/?search={f}"))
        feat = next((x for x in rows if x["name"] == f), None)
        if not feat:
            continue
        get(f"feature_{f}", f"/api/v1/projects/{proj['id']}/features/{feat['id']}/")
        get(f"mv_options_{f}", f"/api/v1/projects/{proj['id']}/features/{feat['id']}/mv-options/")
        get(f"featurestates_{f}", f"/api/v1/environments/{ek}/featurestates/?feature={feat['id']}")
    get("experiments", f"/api/v1/environments/{ek}/experiments/")
    for eid in experiments:
        get(f"experiment_{eid}", f"/api/v1/environments/{ek}/experiments/{eid}/")
        get(f"results_{eid}", f"/api/v1/environments/{ek}/experiments/{eid}/results/")
    get("experiment_metrics", f"/api/v1/environments/{ek}/experiment-metrics/")
    get("warehouse_connections", f"/api/v1/environments/{ek}/warehouse-connections/")
    get("audit", f"/api/v1/projects/{proj['id']}/audit/?page_size=3")
    get("identity_flags", "/api/v1/identities/?identifier=hypocenter-replay-0", auth=False, headers={"X-Environment-Key": ek})
    for what, r in got.items():
        (out / f"{what}.json").write_text(json.dumps(scrub(r, secrets), indent=1, sort_keys=True, default=str) + "\n")
    leaked = [p.name for p in out.glob("*.json") if any(s in p.read_text() for s in secrets)]
    if leaked:
        raise SystemExit(f"a key survived scrubbing in {leaked}: nothing is safe to commit")
    print(f"recorded {len(got)} responses from {flagsmith.cfg()['url']} to {out}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--name", required=True, help="the fixture folder, e.g. selfhosted or cloud")
    ap.add_argument("--project", required=True)
    ap.add_argument("--environment", required=True)
    ap.add_argument("--flags", required=True, help="comma-separated flag names")
    ap.add_argument("--experiments", default="", help="comma-separated experiment ids")
    a = ap.parse_args()
    record(a.name, a.project, a.environment, [f for f in a.flags.split(",") if f],
           [int(x) for x in a.experiments.split(",") if x])


if __name__ == "__main__":
    main()

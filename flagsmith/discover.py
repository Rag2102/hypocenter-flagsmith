"""Day-one check 1: ask the running Flagsmith which endpoints it has (its own OpenAPI document), and list the ones
Hypocenter depends on: experiments and results, metrics, feature health, feature versions, audit log, webhooks,
feature states, multivariate options, API keys."""
from __future__ import annotations

import json
import re

from fs import BASE, FS, login

WANT = ("experiment", "metric", "health", "version", "audit", "webhook", "featurestate", "feature-state",
        "multivariate", "api-key", "master-api", "event", "identity", "segment")

fs = login()
paths = None
for p in ("/api/v1/docs/?format=openapi", "/api/v1/swagger.json", "/api/v1/schema/", "/api/v1/docs/?format=json"):
    st, r = fs.get(p)
    if st == 200 and isinstance(r, dict) and r.get("paths"):
        paths = r["paths"]
        print("openapi from", p, "|", len(paths), "paths")
        break
    print("no openapi at", p, st)
if paths is None:
    raise SystemExit("no OpenAPI document found")

json.dump(paths, open("openapi_paths.json.cache", "w"), indent=1)
for path in sorted(paths):
    if any(w in path.lower() for w in WANT):
        print(f"{','.join(m.upper() for m in paths[path] if m in ('get','post','put','patch','delete')):22} {path}")

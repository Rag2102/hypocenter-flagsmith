"""Connect Hypocenter to your own Flagsmith, cloud or self-hosted, and your own services.

    make connect FLAGSMITH_URL=https://api.flagsmith.com FLAGSMITH_API_KEY=... SERVICES=services.yml
    make connect-up

or, inside the app container, `python -m faultline.connect --help`. What it does:

  1. reads services.yml (your services, who calls whom, optionally who's on call and which flag belongs where) and
     builds a tenant graph from it, `my_<name>`. Running it again updates the graph and keeps its incidents;
  2. finds the project and environment (asks when there is more than one, or pass --project / --environment);
  3. maps every flag to a service: services.yml's `flags:`, else `service: <name>` in the flag's description, else a
     tag `service:<name>` (or a tag named after a service), else it asks you once and remembers the answer;
  4. sets up how flag changes reach Hypocenter: a signed webhook when Flagsmith can reach Hypocenter (--public-url),
     otherwise polling every watchdog tick (15 s), which works behind a firewall;
  5. checks Flagsmith's own MCP server (https://mcp.flagsmith.com for the cloud, or --mcp-url for yours): Hypocenter
     reads the flag's configuration through it as the second check that a fix landed;
  6. checks experiments: none is fine. Verdicts then rest on timing and the call path; an experiment adds
     Flagsmith's own numbers (gate check G9), and `guarded_rollout` starts one;
  7. writes connect.env (the settings Hypocenter reads) and prints what it found.

--read-only: Hypocenter never writes to Flagsmith (no webhook, no flag changes, no experiments, no Feature Health). It
reads, judges and proposes; a person makes the change in Flagsmith and Hypocenter checks it landed. Flagsmith's
organisation API keys can write, so the promise is kept by Hypocenter: every write is refused at one choke point
(flagsmith._call).
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

from . import flagsmith, seed
from .db import Graph, list_tenants

PREFIX = "my_"
SERVICE_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}", re.I)
LIMITS = {"services": 500, "calls": 5000, "people": 500, "flags": 2000}


# --- your services -----------------------------------------------------------------------------------------------

def load_services(text: str) -> dict:
    """services.yml, validated. Services are names or objects (team, tier, exposed, kind); calls are "a -> b" or
    [a, b]; people and flags are optional."""
    try:
        spec = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"services.yml isn't valid YAML: {e}")
    if not isinstance(spec, dict):
        raise ValueError("services.yml must be a mapping with name, services and calls")
    name = str(spec.get("name") or "My services").strip()[:80]
    raw = spec.get("services") or []
    if not isinstance(raw, list) or not raw:
        raise ValueError("services: list your services (at least one)")
    for k in LIMITS:
        if len(spec.get(k) or []) > LIMITS[k]:
            raise ValueError(f"too many {k} (limit {LIMITS[k]})")
    services = []
    for s in raw:
        s = {"name": s} if isinstance(s, str) else (s or {})
        n = str(s.get("name") or "").strip()
        if not SERVICE_NAME.fullmatch(n):
            raise ValueError(f"bad service name {n[:40]!r}: letters, digits, _ . - only")
        services.append({"name": n, "team": str(s.get("team") or "unowned").strip()[:80],
                         "kind": s.get("kind") if s.get("kind") in ("service", "datastore", "external") else "service",
                         "tier": int(s.get("tier") or 2), "exposed": bool(s.get("exposed"))})
    names = [s["name"] for s in services]
    if len(set(names)) != len(names):
        raise ValueError("service names must be unique")
    calls = []
    for c in spec.get("calls") or []:
        a, b = ([x.strip() for x in c.split("->")] if isinstance(c, str) and "->" in c else
                list(c) if isinstance(c, (list, tuple)) and len(c) == 2 else (None, None))
        if a not in names or b not in names:
            raise ValueError(f"call {c!r} must be 'caller -> callee' between listed services")
        calls.append((a, b))
    if not any(s["exposed"] for s in services):
        # the opening rule pages on tier-1 or internet-facing services: without either, nothing would ever open
        called = {b for _, b in calls}
        for s in services:
            if s["name"] not in called:
                s["exposed"] = True
    teams = sorted({s["team"] for s in services})
    people = []
    for p in spec.get("people") or []:
        if not isinstance(p, dict) or not p.get("handle") or p.get("team") not in teams:
            raise ValueError(f"person {p!r} needs a handle and one of the services' teams")
        people.append((str(p["handle"])[:80], str(p.get("name") or p["handle"])[:80], p["team"], bool(p.get("on_call"))))
    flags = {}
    for k, v in (spec.get("flags") or {}).items():
        if v not in names:
            raise ValueError(f"flag {k} is mapped to {v}, which isn't a listed service")
        flags[str(k)] = v
    return {"name": name, "services": services, "calls": sorted(set(calls)), "teams": teams, "people": people,
            "flags": flags}


def tenant_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or "services"
    return slug if slug.startswith(PREFIX) else PREFIX + slug


def is_connected(tenant: str) -> bool:
    return tenant.startswith(PREFIX) and tenant in list_tenants()


def connected() -> list[dict]:
    out = []
    for t in list_tenants():
        if t.startswith(PREFIX):
            org = Graph(t).read("MATCH (o:Org) RETURN o.title AS title, o.created AS created")
            if org:
                out.append({"id": t, **org[0]})
    return out


def build_tenant(tenant: str, spec: dict) -> dict:
    """Your services as a tenant graph. Idempotent: running it again adds what's new and keeps incidents, changes
    and memory. A service dropped from services.yml stays (it may be in past incidents) and is listed."""
    g = Graph(tenant)
    fresh = not g.exists() or not g.read("MATCH (o:Org) RETURN o.title AS t")
    if fresh:
        seed._write_indexes(g)
        g.write("CREATE (:Org {title: $t, created: $c, format: 'connected'})", {"t": spec["name"], "c": int(time.time())})
    else:
        g.write("MATCH (o:Org) SET o.title = $t", {"t": spec["name"]})
    g.write("UNWIND $teams AS t MERGE (x:Team {id: t}) ON CREATE SET x.name = t", {"teams": spec["teams"]})
    g.write("""
        UNWIND $svcs AS s
        MERGE (v:Service {name: s.name})
        SET v.kind = s.kind, v.tier = s.tier, v.internet_exposed = s.exposed
        WITH v, s
        OPTIONAL MATCH (v)-[o:OWNED_BY]->(:Team) DELETE o
        WITH v, s MATCH (t:Team {id: s.team}) MERGE (v)-[:OWNED_BY]->(t)""", {"svcs": spec["services"]})
    g.write("""UNWIND $calls AS c MATCH (a:Service {name: c[0]}), (b:Service {name: c[1]}) MERGE (a)-[:CALLS]->(b)""",
            {"calls": [list(c) for c in spec["calls"]]})
    g.write("""
        UNWIND $people AS p
        MERGE (x:Person {handle: p.handle}) SET x.name = p.name, x.on_call = p.on_call
        WITH x, p OPTIONAL MATCH (x)-[m:MEMBER_OF]->(:Team) DELETE m
        WITH x, p MATCH (t:Team {id: p.team}) MERGE (x)-[:MEMBER_OF]->(t)""",
            {"people": [{"handle": h, "name": n, "team": t, "on_call": oc} for h, n, t, oc in spec["people"]]})
    listed = {s["name"] for s in spec["services"]}
    gone = [r["n"] for r in g.read("MATCH (s:Service) RETURN s.name AS n") if r["n"] not in listed]
    return {"tenant": tenant, "created": fresh, "services": len(spec["services"]), "calls": len(spec["calls"]),
            "on_call": sum(1 for p in spec["people"] if p[3]), "not_in_services_yml": sorted(gone)}


# --- your Flagsmith ------------------------------------------------------------------------------------------------

def _pick(rows: list[dict], want: str | None, what: str, label, ask) -> dict:
    """One of `rows`: the one matching `want` (id, key or name), the only one, or the person's choice."""
    if want:
        hit = [r for r in rows if want.lower() in {str(r.get("id")).lower(), str(r.get("api_key", "")).lower(),
                                                    str(r.get("name", "")).lower()}]
        if len(hit) == 1:
            return hit[0]
        raise SystemExit(f"no single {what} matches {want!r}; found: {', '.join(label(r) for r in rows) or 'none'}")
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise SystemExit(f"this API key sees no {what}")
    if ask is None:
        raise SystemExit(f"more than one {what}: pass --{what} with one of: {', '.join(label(r) for r in rows)}")
    for i, r in enumerate(rows, 1):
        print(f"  {i}. {label(r)}")
    while True:
        a = ask(f"Which {what}? [1-{len(rows)}] ").strip()
        if a.isdigit() and 1 <= int(a) <= len(rows):
            return rows[int(a) - 1]


def map_flags(features: list[dict], tags: dict[int, str], spec: dict, remembered: dict, ask) -> dict:
    """flag -> (service, how it was mapped) or None. The order: services.yml, description, tag, remembered, ask."""
    names = {s["name"] for s in spec["services"]}
    out = {}
    for f in features:
        n = f["name"]
        if n in spec["flags"]:
            out[n] = (spec["flags"][n], "services.yml")
            continue
        svc = flagsmith.service_of(n, f.get("description"), {})
        if svc in names:
            out[n] = (svc, "description")
            continue
        labels = [tags.get(t if isinstance(t, int) else (t or {}).get("id"), "") for t in f.get("tags") or []]
        hit = next((m.group(1) for lbl in labels if (m := re.fullmatch(r"service:\s*(\S+)", lbl.strip(), re.I))
                    and m.group(1) in names), None) or next((lbl for lbl in labels if lbl in names), None)
        if hit:
            out[n] = (hit, "tag")
            continue
        if remembered.get(n) in names:
            out[n] = (remembered[n], "your answer")
            continue
        if ask is not None:
            a = ask(f"Which service does flag {n} belong to? [{', '.join(sorted(names))}, or Enter to skip] ").strip()
            if a in names:
                out[n] = (a, "your answer")
                continue
        out[n] = None
    return out


def _health(public_url: str) -> bool:
    try:
        with urllib.request.urlopen(public_url.rstrip("/") + "/api/health", timeout=5) as r:
            return r.status == 200
    except Exception:   # noqa: BLE001
        return False


def _in_docker_url(url: str) -> tuple[str, str | None]:
    """Inside a container, localhost is the container: point at the host instead, and say so."""
    u = urllib.parse.urlparse(url)
    if u.hostname in ("localhost", "127.0.0.1") and Path("/.dockerenv").exists():
        fixed = u._replace(netloc=u.netloc.replace(u.hostname, "host.docker.internal")).geturl()
        return fixed, f"{url} is this container; using {fixed} (your machine)"
    return url, None


def _dashboard(url: str) -> str:
    u = urllib.parse.urlparse(url)
    if u.hostname and u.hostname.endswith("flagsmith.com"):
        return "https://app.flagsmith.com"
    return url.rstrip("/")        # self-hosted: the API and the dashboard share the address


def _read_env(path: Path) -> dict:
    out = {}
    if path.exists():
        for ln in path.read_text().splitlines():
            if "=" in ln and not ln.lstrip().startswith("#"):
                k, v = ln.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def connect(url: str, api_key: str, services_text: str, *, project: str | None = None, environment: str | None = None,
            public_url: str | None = None, read_only: bool = False, tenant: str | None = None,
            out: Path | None = None, ask=None, dashboard: str | None = None, mcp_url: str | None = None,
            slack_webhook: str | None = None) -> dict:
    """Everything `make connect` does. Returns the report it prints; writes `out` (connect.env)."""
    spec = load_services(services_text)
    dashboard = dashboard or _dashboard(url)        # for your browser: the address as you gave it
    if mcp_url is None and (urllib.parse.urlparse(url).hostname or "").endswith("flagsmith.com"):
        mcp_url = "https://mcp.flagsmith.com"     # Flagsmith's hosted MCP server, for the cloud
    url, note = _in_docker_url(url.rstrip("/"))
    mcp_url = _in_docker_url(mcp_url.rstrip("/"))[0] if mcp_url else ""
    flagsmith._features.clear()
    previous = _read_env(out) if out else {}
    remembered = dict(p.split("=", 1) for p in (previous.get("FLAGSMITH_SERVICES") or "").split(",") if "=" in p)
    # talk to Flagsmith through the same client Hypocenter uses (and its read-only guard)
    os.environ.update({"FLAGSMITH_URL": url, "FLAGSMITH_API_KEY": api_key, "FLAGSMITH_READ_ONLY": "1" if read_only else ""})
    st, projects = flagsmith._all("/api/v1/projects/")
    if st == 0:
        raise SystemExit(f"can't reach Flagsmith at {url}: {flagsmith._call('GET', '/api/v1/projects/')[1]}")
    if st != 200:
        raise SystemExit(f"Flagsmith at {url} refused the API key (HTTP {st}): use an organisation API key "
                         "(Organisation settings → API Keys)")
    proj = _pick(projects, project, "project", lambda r: f"{r['name']} (id {r['id']})", ask)
    st, envs = flagsmith._all(f"/api/v1/environments/?project={proj['id']}")
    env = _pick(envs, environment, "environment", lambda r: f"{r['name']} ({r['api_key']})", ask)
    ek = env["api_key"]
    os.environ.update({"FLAGSMITH_ENVIRONMENT": ek, "FLAGSMITH_PROJECT": str(proj["id"])})
    _, features = flagsmith._all(f"/api/v1/projects/{proj['id']}/features/")
    _, tag_rows = flagsmith._all(f"/api/v1/projects/{proj['id']}/tags/")
    tags = {t["id"]: t.get("label") or "" for t in tag_rows}
    mapping = map_flags(features, tags, spec, remembered, ask)

    # how changes reach Hypocenter
    secret, changes, hook = previous.get("FLAGSMITH_WEBHOOK_SECRET", ""), "poll", None
    if public_url and not read_only:
        hook = public_url.rstrip("/") + "/api/flagsmith/webhook"
        secret = secrets.token_hex(24)
        _, hooks = flagsmith._all(f"/api/v1/environments/{ek}/webhooks/")
        for h in hooks:
            if h.get("url") == hook:
                flagsmith._call("DELETE", f"/api/v1/environments/{ek}/webhooks/{h['id']}/")
        st, r = flagsmith._call("POST", f"/api/v1/environments/{ek}/webhooks/", {"url": hook, "enabled": True, "secret": secret})
        if st not in (200, 201):
            raise SystemExit(f"Flagsmith refused the webhook (HTTP {st}): {str(r)[:200]}")
        changes = "webhook"
    # experiments: optional
    st, exps = flagsmith._all(f"/api/v1/environments/{ek}/experiments/")
    exp_ok = st == 200
    _, mets = flagsmith._all(f"/api/v1/environments/{ek}/experiment-metrics/") if exp_ok else (0, [])
    live = [e for e in exps if e.get("status") in ("running", "paused")]
    # a variant without a key gets no exposures recorded: an experiment on it shows control only (seen on Flagsmith
    # cloud and self-hosted, 27 Nov 2026: the key given when the flag is created isn't kept)
    keyless = sorted(f"{f['name']} ({o.get('string_value') or o.get('integer_value') or o['id']})" for f in features
                     for o in f.get("multivariate_options") or [] if not o.get("key"))

    # Flagsmith's MCP server: the second reading of a flag when a fix is checked
    os.environ["FLAGSMITH_MCP_URL"] = mcp_url
    mcp = {"url": mcp_url or None, "tools": None, "error": None}
    if mcp_url:
        from . import flagsmith_mcp
        try:
            mcp["tools"] = len(flagsmith_mcp.tools())
        except Exception as e:      # noqa: BLE001
            mcp["error"] = f"{type(e).__name__}: {e}"[:200]

    tid = tenant_id(tenant or spec["name"])
    built = build_tenant(tid, spec)
    services = ",".join(f"{k}={v[0]}" for k, v in sorted(mapping.items()) if v)
    env_out = {"FLAGSMITH_URL": url, "FLAGSMITH_API_KEY": api_key, "FLAGSMITH_ENVIRONMENT": ek,
               "FLAGSMITH_PROJECT": str(proj["id"]), "FLAGSMITH_TENANT": tid, "FLAGSMITH_SERVICES": services,
               "FLAGSMITH_CHANGES": changes, "FLAGSMITH_WEBHOOK_SECRET": secret if changes == "webhook" else "",
               "FLAGSMITH_READ_ONLY": "1" if read_only else "", "FLAGSMITH_DASHBOARD_URL": dashboard,
               "FLAGSMITH_MCP_URL": mcp_url, "FLAGSMITH_CODE_DIR": "/code", "FAULTLINE_PUBLIC_URL": public_url or "",
               "HYPOCENTER_SLACK_WEBHOOK": slack_webhook or ""}
    if out:
        out.write_text("# written by `make connect` (python -m faultline.connect): your Flagsmith, local only, keep it secret\n"
                       + "".join(f"{k}={v}\n" for k, v in env_out.items()))
    for k, v in env_out.items():
        os.environ[k] = v
    return {"url": url, "note": note, "project": {"id": proj["id"], "name": proj["name"]},
            "environment": {"name": env["name"], "key": ek}, "tenant": built, "title": spec["name"],
            "flags": {k: (None if v is None else {"service": v[0], "how": v[1]}) for k, v in mapping.items()},
            "changes": {"mode": changes, "webhook": hook, "reachable": _health(public_url) if hook else None},
            "experiments": {"available": exp_ok, "status": st, "live": len(live), "total": len(exps), "keyless": keyless,
                            "lower_is_better": [m["name"] for m in mets if m.get("direction") == "down"]},
            "mcp": mcp, "read_only": read_only, "env": {k: _masked(k, v) for k, v in env_out.items()},
            "written": str(out) if out else None}


SECRETS = ("FLAGSMITH_API_KEY", "FLAGSMITH_WEBHOOK_SECRET", "HYPOCENTER_SLACK_WEBHOOK")


def _masked(k: str, v: str) -> str:
    """The report carries no secret: the key and the webhook secret are written to connect.env only."""
    return (f"<hidden: {len(v)} characters, in connect.env>" if v else "") if k in SECRETS else v


def render(r: dict) -> str:
    """The report a person reads after connecting."""
    t, flags = r["tenant"], r["flags"]
    mapped = {k: v for k, v in flags.items() if v}
    width = max([len(k) for k in flags] or [4])
    lines = [f"Connected to Flagsmith at {r['url']}" + (f"  ({r['note']})" if r["note"] else ""),
             f"  project      {r['project']['name']} (id {r['project']['id']}) · environment {r['environment']['name']}",
             f"  services     {t['tenant']}: {t['services']} services, {t['calls']} calls, {t['on_call']} on call"
             + (" (new)" if t["created"] else " (updated; incidents kept)")
             + (f" · not in services.yml any more: {', '.join(t['not_in_services_yml'])}" if t["not_in_services_yml"] else ""),
             f"  flags        {len(flags)} found, {len(mapped)} mapped to services"]
    for k, v in sorted(flags.items()):
        lines.append(f"                 {k.ljust(width)}  " + (f"→ {v['service']}  ({v['how']})" if v else
                     "not mapped: add it under flags: in services.yml, or 'service: <name>' to its description"))
    ch = r["changes"]
    lines.append("  changes      " + (f"webhook → {ch['webhook']}" + ("" if ch["reachable"] else
                 "  (Hypocenter didn't answer at that address yet: start it with `make connect-up`)")
                 if ch["mode"] == "webhook" else "polling the flags every 15 s (no public URL needed)"))
    x = r["experiments"]
    lines.append("  experiments  " + (
        f"{x['live']} live of {x['total']}; lower-is-better metrics: {', '.join(x['lower_is_better']) or 'none yet'}"
        if x["available"] and x["total"] else
        "none yet: verdicts use timing and the call path. An experiment adds Flagsmith's own numbers; "
        "guarded_rollout starts one" if x["available"] else
        f"not available here (HTTP {x['status']}): verdicts use timing and the call path"))
    if x.get("keyless"):
        lines.append("               variants with no key: " + ", ".join(x["keyless"]) + ". Flagsmith records no exposures "
                     "for them, so an experiment on one shows control only: give each a key in Flagsmith")
    m = r["mcp"]
    lines.append("  mcp          " + (f"Flagsmith's MCP server at {m['url']}: {m['tools']} tools (the second check that a fix landed)"
                                      if m["tools"] else f"Flagsmith's MCP server at {m['url']} didn't answer ({m['error']})"
                                      if m["url"] else "none: pass MCP_URL=... (Flagsmith's MCP server) for a second check that a fix landed"))
    lines.append("  mode         " + ("read-only: Hypocenter never writes to Flagsmith; you make the change, it checks it"
                                      if r["read_only"] else "read-write: an approved fix changes the flag in Flagsmith"))
    lines.append(f"  alerts       point Alertmanager or Grafana at <hypocenter>/api/{t['tenant']}/alerts/alertmanager "
                 "(alerts need a `service` label), or post simple JSON from any tool to "
                 f"<hypocenter>/api/{t['tenant']}/alerts")
    if r["written"]:
        lines.append(f"Written: {r['written']}. Start Hypocenter with it: make connect-up "
                     "(or, with no clone: docker compose -f docker-compose.quickstart.yml up -d)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    e = os.environ.get
    ap = argparse.ArgumentParser(prog="python -m faultline.connect", description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default=e("FLAGSMITH_URL") or "https://api.flagsmith.com",
                    help="Flagsmith's API: https://api.flagsmith.com (cloud) or your self-hosted address")
    ap.add_argument("--key", default=e("FLAGSMITH_API_KEY"), help="an organisation API key")
    ap.add_argument("--services", default=e("SERVICES") or "services.yml", help="your services (config/services.example.yml)")
    ap.add_argument("--project", default=e("FLAGSMITH_PROJECT_NAME"))
    ap.add_argument("--environment", default=e("FLAGSMITH_ENVIRONMENT_NAME"))
    ap.add_argument("--public-url", default=e("PUBLIC_URL"), help="where Flagsmith can reach Hypocenter (else polling)")
    ap.add_argument("--mcp-url", default=e("MCP_URL") or None,
                    help="Flagsmith's MCP server (default for the cloud: https://mcp.flagsmith.com)")
    ap.add_argument("--slack-webhook", default=e("SLACK_WEBHOOK") or None,
                    help="a Slack incoming webhook: verdicts and fixes for live incidents, with a link to approve")
    ap.add_argument("--read-only", action="store_true", default=(e("READ_ONLY") or "") in ("1", "true", "yes"))
    ap.add_argument("--tenant", default=e("TENANT"), help="the tenant name (default: from services.yml's name)")
    ap.add_argument("--out", default=e("CONNECT_ENV") or "connect.env")
    ap.add_argument("--no-input", action="store_true", help="never ask; fail or skip instead")
    a = ap.parse_args(argv)
    if not a.key:
        raise SystemExit("pass --key (or FLAGSMITH_API_KEY): an organisation API key from Flagsmith")
    path = Path(a.services)
    if not path.exists():
        raise SystemExit(f"no {path}: copy config/services.example.yml to services.yml and list your services")
    ask = None if a.no_input or not sys.stdin.isatty() else input
    r = connect(a.url, a.key, path.read_text(), project=a.project, environment=a.environment, public_url=a.public_url,
                read_only=a.read_only, tenant=a.tenant, out=Path(a.out), ask=ask, mcp_url=a.mcp_url, slack_webhook=a.slack_webhook)
    print(render(r))


if __name__ == "__main__":
    main()

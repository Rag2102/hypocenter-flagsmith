"""Flagsmith: where the flags live, and the experiment that judges them.

Hypocenter treats Flagsmith as the system of record for flags, in both directions:

  in   FLAG_UPDATED webhooks (signed)            -> (:Change {kind: 'flag'}) with the old and new state
       running experiments                        -> a flag change at the moment the split started
       experiment results on a lower-is-better    -> (:Experiment) with Flagsmith's own verdict: lift, 95% credible
       metric (errors, latency)                      interval and chance to beat control, per variant
  out  a confirmed verdict on a flag              -> a Feature Health `unhealthy` event in Flagsmith with the evidence
       an approved disable_flag action            -> the flag turned off through the admin API, read back, and
                                                     reported as a (:Rollout {source: 'flagsmith'}) for verify_applied

The verdict on a flag is Flagsmith's, not Hypocenter's: a percentage rollout is a randomised experiment, and
Flagsmith's Bayesian engine already says whether the users who got the flag fail more than the ones who didn't.
Gate check G9 reads that verdict (tools.evidence_gate).

Configuration (all optional; without FLAGSMITH_URL nothing here talks to a network):
  FLAGSMITH_URL             e.g. http://flagsmith:8000 (self-hosted) or https://api.flagsmith.com
  FLAGSMITH_API_KEY         organisation API key (admin API), sent as `Authorization: Api-Key ...`
  FLAGSMITH_ENVIRONMENT     environment key the tenant's services read flags from
  FLAGSMITH_PROJECT         project id (Feature Health provider, features)
  FLAGSMITH_TENANT          the Hypocenter tenant linked to that environment (default kestrel)
  FLAGSMITH_WEBHOOK_SECRET  secret of the environment webhook; required to accept FLAG_UPDATED
  FLAGSMITH_HEALTH_WEBHOOK  the Feature Health webhook URL (created by `ensure_health_provider` if unset)
  FLAGSMITH_SERVICES        which service each flag belongs to: "new_payment_flow=payments,profile_v2_reads=users"
  FLAGSMITH_CODE_DIR        your code (mounted read-only): after a verified fix, the cleanup that deletes the bad
                            variant's code is proposed from it (cleanup.py)
  FLAGSMITH_MCP_URL         Flagsmith's own MCP server: the second reading when a fix is checked (flagsmith_mcp.py)
  FLAGSMITH_CHANGES         how flag changes arrive: "webhook" (default with a webhook secret) or "poll" (read the
                            environment's flag states every watchdog tick: works behind a firewall, no public URL)
  FLAGSMITH_READ_ONLY       1: Hypocenter never writes to Flagsmith. It reads, judges and proposes; a person makes the
                            change in Flagsmith, and Hypocenter sees it and checks it (see _call)

`python -m faultline.connect` writes all of these for your own Flagsmith (cloud or self-hosted).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from .db import Graph

# Flagsmith's own decision thresholds ("Chance to beat control": over 95% winning, under 5% losing) and the minimum
# it needs before it shows a result (50 identities per arm).
LOSING, WINNING, MIN_PER_ARM = 0.05, 0.95, 50
# Flagsmith's sample ratio mismatch check (experimentation/stats.py): under SRM_BROKEN the split is broken and the
# results can't be trusted; it isn't computed under SRM_MIN_TOTAL identities.
SRM_BROKEN, SRM_MIN_TOTAL = 0.001, 100
EXPERIMENT_CHANGE_BASE = 7_000_000
# Two thresholds, as Spotify's Confidence does it: under LOSING (5%) a person is alerted; a standing approval may stop
# a flag without a person only on much stronger evidence, and only while it is a small canary.
AUTOSTOP_CHANCE = float(os.environ.get("FLAGSMITH_AUTOSTOP_CHANCE", "0.01"))
AUTOSTOP_MAX_SHARE = float(os.environ.get("FLAGSMITH_AUTOSTOP_MAX_SHARE", "10"))   # % of users on the variant   # change ids for experiment starts: F-7000000 + experiment id (stable, idempotent)


# --- configuration ----------------------------------------------------------------------------------------

def cfg() -> dict:
    e = os.environ.get
    services = {}
    for part in (e("FLAGSMITH_SERVICES") or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            services[k.strip()] = v.strip()
    return {"url": (e("FLAGSMITH_URL") or "").rstrip("/"), "api_key": e("FLAGSMITH_API_KEY") or "",
            "environment": e("FLAGSMITH_ENVIRONMENT") or "", "project": e("FLAGSMITH_PROJECT") or "",
            "tenant": e("FLAGSMITH_TENANT") or "kestrel", "secret": e("FLAGSMITH_WEBHOOK_SECRET") or "",
            "health_webhook": e("FLAGSMITH_HEALTH_WEBHOOK") or "", "services": services,
            "dashboard": (e("FLAGSMITH_DASHBOARD_URL") or "").rstrip("/"), "mcp": (e("FLAGSMITH_MCP_URL") or "").strip(),
            "read_only": (e("FLAGSMITH_READ_ONLY") or "").strip().lower() in ("1", "true", "yes"),
            "changes": (e("FLAGSMITH_CHANGES") or ("webhook" if e("FLAGSMITH_WEBHOOK_SECRET") else "poll")).strip().lower()}


def linked(tenant: str) -> bool:
    """Is this tenant's world really in Flagsmith (so a fix turns a real flag off)?"""
    c = cfg()
    return bool(c["url"] and c["api_key"] and c["environment"] and tenant == c["tenant"])


# Read-only mode still asks Flagsmith to recompute an experiment's results: that changes nothing anyone is served.
READ_ONLY_ALLOWED = ("/results/refresh/", "/exposures/refresh/")


def _call(method: str, path: str, body=None, auth: bool = True, url: str | None = None,
          headers: dict | None = None) -> tuple[int, object]:
    c = cfg()
    if c["read_only"] and method != "GET" and not (path or "").endswith(READ_ONLY_ALLOWED):
        return 403, {"detail": "Hypocenter is read-only on this Flagsmith (FLAGSMITH_READ_ONLY=1): it doesn't write"}
    return _http(method, path, body, auth, url, headers)


def _http(method: str, path: str, body=None, auth: bool = True, url: str | None = None,
          headers: dict | None = None) -> tuple[int, object]:
    c = cfg()
    full = url or f"{c['url']}{path}"
    headers = {"Content-Type": "application/json", "Accept": "application/json", **(headers or {})}
    if auth:
        headers["Authorization"] = f"Api-Key {c['api_key']}"
    req = urllib.request.Request(full, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            txt = r.read().decode()
            return r.status, (json.loads(txt) if txt else None)
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            return e.code, json.loads(txt)
        except ValueError:
            return e.code, txt[:300]
    except (urllib.error.URLError, OSError) as e:      # unreachable, refused, timed out: say so, don't raise
        return 0, f"{type(e).__name__}: {getattr(e, 'reason', e)}"


def _rows(r) -> list:
    return r.get("results", []) if isinstance(r, dict) else (r or [])


def _experiment(eid) -> dict | None:
    """One experiment in full: list responses leave experiment_rollout out."""
    st, e = _call("GET", f"/api/v1/environments/{cfg()['environment']}/experiments/{eid}/")
    return e if st == 200 and isinstance(e, dict) else None


def still_serving(exp: dict) -> bool:
    """Does this experiment still decide what someone is served? Running and paused ones do. A completed one does too
    when it was completed with a variant still allocated: Flagsmith keeps its rollout (a system segment override)
    live, refuses to change it ("Cannot change the rollout of a completed experiment"), and keeps it even after the
    experiment is deleted (checked on self-hosted Flagsmith, 21 Nov 2026)."""
    if exp.get("status") in ("running", "paused"):
        return True
    roll = exp.get("experiment_rollout") or {}
    return exp.get("status") == "completed" and bool(roll.get("enabled")) and any(
        (m.get("percentage_allocation") or 0) > 0 for m in roll.get("multivariate_feature_state_values") or [])


def _fid(x) -> int | None:
    """An experiment's `feature` is a nested object in list responses and an id in others."""
    return x.get("id") if isinstance(x, dict) else x


# --- in: flag changes ----------------------------------------------------------------------------------------

def verify_signature(body: bytes, signature: str | None, secret: str) -> bool:
    """Flagsmith signs every webhook: X-Flagsmith-Signature = hex HMAC-SHA256 of the raw body with the secret."""
    if not secret or not signature:
        return False
    want = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, signature.strip())


def describe_state(st: dict | None) -> str:
    """One flag state as a person would say it: 'off', 'on: v1', 'on: v1, v2 for 20%'."""
    if not st or not st.get("enabled"):
        return "off"
    out = "on" + (f": {st['feature_state_value']}" if st.get("feature_state_value") not in (None, "") else "")
    splits = [f"{m['multivariate_feature_option']['value']} for {m['percentage_allocation']:g}%"
              for m in st.get("multivariate_feature_state_values") or [] if (m.get("percentage_allocation") or 0) > 0]
    return out + (", " + ", ".join(splits) if splits else "")


def _ts(iso: str | None) -> int:
    if not iso:
        return int(time.time())
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def service_of(feature: str, description: str | None = None, services: dict | None = None) -> str | None:
    """Which service a flag belongs to: FLAGSMITH_SERVICES, else 'service: <name>' in the flag's description."""
    services = cfg()["services"] if services is None else services
    if feature in services:
        return services[feature]
    m = re.search(r"\bservice:\s*([a-z0-9][a-z0-9-]*)", description or "", re.I)
    return m.group(1).lower() if m else None


def change_from_webhook(payload: dict, services: dict | None = None) -> dict | None:
    """A FLAG_UPDATED webhook as the change Hypocenter records, or None for anything that isn't an
    environment-wide flag change (identity and segment overrides are not rollouts)."""
    if payload.get("event_type") != "FLAG_UPDATED":
        return None
    d = payload.get("data") or {}
    new, old = d.get("new_state") or {}, d.get("previous_state") or {}
    if new.get("identity") or new.get("identity_identifier") or new.get("feature_segment"):
        return None
    feat = new.get("feature") or old.get("feature") or {}
    name = feat.get("name")
    if not name:
        return None
    before, after = describe_state(old), describe_state(new)
    if before == after:
        return None
    return {"kind": "flag", "service": service_of(name, feat.get("description"), services), "key": name,
            "old": before, "new": after, "at": _ts(d.get("timestamp")), "author": d.get("changed_by"),
            "summary": f"{name}: {before} → {after}"[:300],
            "risk": "high" if not old.get("enabled") or "%" in after else "medium"}


def ingest_webhook(body: bytes, signature: str | None) -> dict:
    """Verify, record the change in the linked tenant's graph, and report a flag turned off as a rollout."""
    from . import ingest
    c = cfg()
    if not verify_signature(body, signature, c["secret"]):
        raise PermissionError("bad or missing X-Flagsmith-Signature")
    payload = json.loads(body or b"{}")
    ch = change_from_webhook(payload, c["services"])
    if ch is None:
        started = experiment_author_from_webhook(payload)
        if started:
            return {"recorded": False, **note_experiment_author(Graph(c["tenant"]), **started)}
        return {"recorded": False, "reason": "not an environment-wide flag change"}
    if not ch["service"]:
        return {"recorded": False, "reason": f"no service mapped for flag {ch['key']} (FLAGSMITH_SERVICES)"}
    return record_flag_change(Graph(c["tenant"]), {**ch, "author_source": "webhook" if ch["author"] else None}, via="webhook")


def record_flag_change(g: Graph, ch: dict, via: str) -> dict:
    """A flag change seen in Flagsmith (webhook or polling): a Change suspects are drawn from, and Flagsmith's report
    of what the flag now is. When a person made the approved fix themselves (read-only mode), this is what lands it."""
    from . import ingest
    rec = ingest.record_change(g, "flag", ch["service"], ch["summary"], ch["at"], ch["author"], None, ch["key"],
                               ch["old"], ch["new"], ch["risk"])
    g.write("""MATCH (c:Change {id: $id}) SET c.source = 'flagsmith', c.via = $via, c.author_source = $src,
                                              c.author_why = $why, c.audit_log = $log""",
            {"id": rec["id"], "via": via, "src": ch.get("author_source"), "why": ch.get("author_why"),
             "log": ch.get("audit_log")})
    report_rollout(g, ch["service"], ch["key"], ch["new"], ch["at"])
    return {"recorded": True, **rec, "change": ch, "landed": reland(g, ch["service"], ch["key"])}


def reland(g: Graph, service: str, key: str) -> list[dict]:
    """Re-check every approved fix on this flag that hasn't landed yet, against Flagsmith's latest report."""
    from . import tools
    return [tools.verify_applied(g, a["id"]) for a in g.read(
        """MATCH (cr:ChangeRequest {service: $svc, key: $key})-[:FOR]->(a:Action {status: 'executed'})
           WHERE coalesce(a.applied, 'UNKNOWN') <> 'APPLIED' RETURN a.id AS id""", {"svc": service, "key": key})]


# --- in: who changed it -------------------------------------------------------------------------------------------
# The first question in any incident about a change: who made it, and when. Flagsmith says it in these places, and
# Hypocenter reads the first one available:
#   - a FLAG_UPDATED webhook's `changed_by`: the user's email, or the API key's name (every plan)
#   - for an experiment: the experiment object doesn't record who started it, and starting one sends no webhook
#     (checked on 2.293.0). Changing its rollout does: Flagsmith runs an experiment as a segment override named
#     experiment-<id>-rollout, and the webhook for that segment's state carries `changed_by`. So a webhook can say who
#     changed an experiment's rollout, and Hypocenter says exactly that. Who started it is known when Hypocenter started
#     it (guarded_rollout records who asked), or from the audit log
#   - the project's audit log, for polled changes and experiment starts. Its API shows entries only on plans that
#     include the audit log (Scale-Up, Enterprise, a self-hosted licence): on a free plan it answers 200 with none

EXPERIMENT_SEGMENT = re.compile(r"^experiment-(\d+)-rollout$")


def experiment_author_from_webhook(payload: dict) -> dict | None:
    """Who started an experiment: the webhook for its rollout segment's state carries it."""
    if payload.get("event_type") != "FLAG_UPDATED":
        return None
    d = payload.get("data") or {}
    seg = (((d.get("new_state") or {}).get("feature_segment") or {}).get("segment")) or {}
    m = EXPERIMENT_SEGMENT.match(str(seg.get("name") or ""))
    if not m or not d.get("changed_by"):
        return None
    key = (((d.get("new_state") or {}).get("feature")) or {}).get("name")
    return {"experiment": int(m.group(1)), "author": str(d["changed_by"])[:120], "at": _ts(d.get("timestamp")), "key": key}


def note_experiment_author(g: Graph, experiment: int, author: str, at: int, key: str | None = None,
                           source: str = "rollout_webhook") -> dict:
    """Who started an experiment (guarded_rollout, the audit log) or first changed its rollout (a webhook), put on the
    experiment's change whether it exists yet or not. The first one seen is kept; Hypocenter's own fix, which changes
    the rollout too, is not an author."""
    if source == "rollout_webhook" and key and g.read(
            """MATCH (a:Action {kind: 'disable_flag', status: 'executed'})-[:REVERTS]->(:Change {key: $key})
               WHERE a.decided_at >= $at - 120 RETURN a.id AS id LIMIT 1""", {"key": key, "at": at}):
        return {"reason": f"experiment {experiment}'s rollout changed by Hypocenter's own fix", "experiment": experiment}
    g.write("MERGE (x:ExperimentAuthor {experiment: $e}) ON CREATE SET x.author = $who, x.at = $at, x.source = $src",
            {"e": experiment, "who": author, "at": at, "src": source})
    g.write("""MATCH (c:Change {id: $id}), (x:ExperimentAuthor {experiment: $e}) WHERE c.author IS NULL
               SET c.author = x.author, c.author_source = x.source, c.author_at = x.at""",
            {"id": f"F-{EXPERIMENT_CHANGE_BASE + experiment}", "e": experiment})
    return {"reason": f"experiment {experiment}'s rollout changed by {author}", "experiment": experiment, "author": author}


_audit_hidden: dict[str, bool] = {}


def audit_author(feature: str, at: int, window_s: int = 180) -> dict:
    """Who made a change, from Flagsmith's audit log: the entry mentioning `feature` (a flag's name, or an experiment's)
    nearest the change. An empty audit log is said as 'not visible on this plan', not as 'nobody'."""
    c = cfg()
    if _audit_hidden.get(c["project"]):
        return {"author": None, "why": "Flagsmith's audit log isn't visible to the API on this plan (it is on Scale-Up, "
                                       "Enterprise or a self-hosted licence); a webhook says who instead (PUBLIC_URL)"}
    env_id = _env_id()
    q = urllib.parse.urlencode({"search": feature, "page_size": 50, **({"environments": env_id} if env_id else {})})
    st, r = _call("GET", f"/api/v1/projects/{c['project']}/audit/?{q}")
    if st != 200:
        return {"author": None, "why": f"Flagsmith's audit log answered HTTP {st}"}
    rows = _rows(r)
    if not rows:
        st, any_ = _call("GET", f"/api/v1/projects/{c['project']}/audit/?page_size=1")
        if st == 200 and not _rows(any_):
            _audit_hidden[c["project"]] = True
            return audit_author(feature, at, window_s)
        return {"author": None, "why": f"no audit log entry about {feature}"}
    near = [x for x in rows if feature in (x.get("log") or "") and not x.get("is_system_event")
            and abs(_ts(x.get("created_date")) - at) <= window_s]
    if not near:
        return {"author": None, "why": f"no audit log entry about {feature} within {window_s // 60} min of the change"}
    x = min(near, key=lambda x: abs(_ts(x.get("created_date")) - at))
    a = x.get("author") or {}
    who = a.get("email") or " ".join(p for p in (a.get("first_name"), a.get("last_name")) if p) or "an API key"
    return {"author": who[:120], "log": (x.get("log") or "")[:300], "audit_id": x.get("id"), "why": None}


def who_changed(g: Graph, change_id: str) -> dict | None:
    """Who made a change, where Hypocenter learned it, and who to ask first. None for a change that isn't there."""
    from . import tools
    rows = g.read("""
        MATCH (c:Change {id: $id})-[:CHANGED]->(s:Service)
        OPTIONAL MATCH (p:Person)-[:MADE]->(c)
        RETURN c.author AS author, p.handle AS handle, p.name AS name, c.author_source AS src, c.author_why AS why,
               c.audit_log AS log, c.via AS via, c.source AS source, c.at AS at, c.key AS key, s.name AS service,
               c.experiment AS experiment, c.author_at AS author_at""", {"id": change_id})
    if not rows:
        return None
    r = rows[0]
    try:
        owner = tools.who_owns(g, r["service"]).get("team")
    except KeyError:
        owner = None
    who = r["handle"] or r["author"]
    if not who:
        why = r["why"] or ("polling sees what a flag is, not who changed it; a webhook says who (PUBLIC_URL)" if r["via"] == "poll"
                           else "Flagsmith sends no webhook when an experiment starts (only when its rollout changes), "
                                "and its audit log isn't read yet" if r["experiment"] else "nobody is recorded for it")
        return {"change": change_id, "who": None, "why": why, "owner": owner, "at": r["at"]}
    # Hypocenter's own fix comes back through the webhook under the API key's name: say what it was
    fix = g.read("""MATCH (a:Action {kind: 'disable_flag', status: 'executed'})-[:REVERTS]->(:Change {key: $key})
                    WHERE a.decided_at >= $at - 120 AND a.decided_at <= $at + 5 RETURN a.id AS id LIMIT 1""",
                 {"key": r["key"], "at": r["at"]}) if r["key"] and r["source"] == "flagsmith" else []
    kind = "hypocenter" if fix else "person" if r["handle"] or "@" in who else "api_key"
    source = r["src"] or ("graph" if r["handle"] else "ci")
    said = {"webhook": "Flagsmith's webhook", "audit_log": "Flagsmith's audit log", "graph": "the change record",
            "ci": "the change record", "rollout_webhook": "Flagsmith's webhook when its rollout changed",
            "guarded_rollout": "Hypocenter's guarded_rollout"}.get(source, source)
    did = ("changed its experiment's rollout" if source == "rollout_webhook" else
           "started its experiment" if r["experiment"] else "changed it")
    return {"change": change_id, "who": who, "name": r["name"], "kind": kind, "source": source, "said_by": said,
            "did": did, "audit_log": r["log"], "at": r["author_at"] or r["at"], "owner": owner,
            "fix": fix[0]["id"] if fix else None, "experiment": r["experiment"]}


_project_info: dict = {"at": 0.0, "info": None}
PROJECT_INFO_S = 300


def project_info() -> dict | None:
    """The linked project's name and each flag's id in Flagsmith, for the UI's labels and links into Flagsmith's
    dashboard. Two reads, kept for PROJECT_INFO_S (a failed read is retried after a minute)."""
    c = cfg()
    if not (c["url"] and c["project"]):
        return None
    now = time.time()
    if now - _project_info["at"] < (PROJECT_INFO_S if _project_info["info"] else 60):
        return _project_info["info"]
    _project_info["at"] = now
    st, proj = _call("GET", f"/api/v1/projects/{c['project']}/")
    if st != 200 or not isinstance(proj, dict):
        _project_info["info"] = None
        return None
    st, feats = _all(f"/api/v1/projects/{c['project']}/features/")
    _project_info["info"] = {"name": proj.get("name"), "features": {f["name"]: f["id"] for f in feats if f.get("name")} if st == 200 else {}}
    return _project_info["info"]


def feature_link(key: str) -> str | None:
    """Where this flag opens in Flagsmith's dashboard, or None when it can't be built."""
    c, info = cfg(), project_info()
    if not (c["dashboard"] and c["project"] and c["environment"]):
        return None
    base = f"{c['dashboard']}/project/{c['project']}/environment/{c['environment']}/features"
    fid = ((info or {}).get("features") or {}).get(key)
    return f"{base}?feature={fid}" if fid else base


# --- in: polling, when Flagsmith can't reach Hypocenter ----------------------------------------------------------

def _all(path: str) -> tuple[int, list]:
    """Every row of a list endpoint, following `next` (paginated or not)."""
    st, r = _call("GET", path)
    if st != 200:
        return st, []
    out = list(_rows(r))
    pages = 0
    while isinstance(r, dict) and r.get("next") and pages < 50:
        st, r = _call("GET", "", url=r["next"])
        if st != 200:
            break
        out += _rows(r)
        pages += 1
    return 200, out


def describe_row(row: dict, feature: dict | None) -> str:
    """An environment flag state from the admin API, said the way describe_state says a webhook's."""
    if not row.get("enabled"):
        return "off"
    v = row.get("feature_state_value")
    out = "on" + (f": {v}" if v not in (None, "") else "")
    opts = (feature or {}).get("mv") or {}
    splits = []
    for m in row.get("multivariate_feature_state_values") or []:
        if (m.get("percentage_allocation") or 0) > 0:
            o = opts.get(m.get("multivariate_feature_option")) or {}
            splits.append(f"{o.get('string_value') or o.get('key') or m.get('multivariate_feature_option')} for {m['percentage_allocation']:g}%")
    return out + (", " + ", ".join(splits) if splits else "")


def poll_changes(tenant: str | None = None) -> dict:
    """Read every environment-wide flag state and record what changed since the last look, as a webhook would.
    The first look only takes a baseline. Who made a change isn't in the flag state, so polled changes have no author."""
    c = cfg()
    tenant = tenant or c["tenant"]
    if not linked(tenant):
        return {"polled": False, "reason": "tenant not linked to Flagsmith"}
    st, states = _all(f"/api/v1/environments/{c['environment']}/featurestates/")
    if st != 200:
        return {"polled": False, "reason": f"featurestates: HTTP {st}"}
    g = Graph(tenant)
    prev = {r["fid"]: r["state"] for r in g.read("MATCH (s:FlagState {env: $env}) RETURN s.feature AS fid, s.state AS state",
                                                  {"env": c["environment"]})}
    baseline = not prev
    out = {"polled": True, "flags": 0, "baseline": baseline, "changes": [], "unmapped": []}
    for row in states:
        if row.get("identity") is not None or row.get("feature_segment") is not None or row.get("feature") is None:
            continue
        fid = _fid(row["feature"])
        feature = _feature(fid)
        if not feature:
            continue
        out["flags"] += 1
        now = describe_row(row, feature)
        before = prev.get(fid)
        if before is not None and before != now:
            svc = service_of(feature["name"], feature.get("description"), c["services"])
            if not svc:
                out["unmapped"].append(feature["name"])
            else:
                at = _ts(row.get("updated_at"))
                who = audit_author(feature["name"], at)
                ch = {"kind": "flag", "service": svc, "key": feature["name"], "old": before, "new": now,
                      "at": at, "author": who["author"], "author_source": "audit_log" if who["author"] else None,
                      "author_why": who.get("why"), "audit_log": who.get("log"),
                      "summary": f"{feature['name']}: {before} → {now}"[:300],
                      "risk": "high" if before == "off" or "%" in now else "medium"}
                out["changes"].append(record_flag_change(g, ch, via="poll"))
        if before != now:
            g.write("""MERGE (s:FlagState {env: $env, feature: $fid}) SET s.key = $key, s.state = $state, s.seen = $t""",
                    {"env": c["environment"], "fid": fid, "key": feature["name"], "state": now, "t": int(time.time())})
    return out


def report_rollout(g: Graph, service: str, key: str, state: str, at: int) -> None:
    """What the flag now is, as Flagsmith reports it: the second channel verify_applied reads (on/off as true/false,
    to match the change request a disable_flag action writes)."""
    g.write("CREATE (:Rollout {service: $svc, key: $key, value: $value, state: $state, at: $at, source: 'flagsmith'})",
            {"svc": service, "key": key, "value": "false" if state.startswith("off") else "true", "state": state, "at": at})


# --- in: experiments -------------------------------------------------------------------------------------------

def srm_p(observed: list[int], shares: list[float]) -> float | None:
    """Flagsmith's sample ratio mismatch test (experimentation/stats.py srm_p_value): the chance that random assignment
    alone drifts from the configured split at least this much. A chi-squared test, its survival function exact for
    integer degrees of freedom by the same recurrence Flagsmith uses."""
    total = sum(observed)
    if len(observed) < 2 or total == 0 or any(x <= 0 for x in shares):
        return None
    stat = sum((o - total * x) ** 2 / (total * x) for o, x in zip(observed, shares))
    if stat <= 0:
        return 1.0
    y, df = stat / 2.0, len(observed) - 1
    a, p = (0.5, math.erfc(math.sqrt(y))) if df % 2 else (1.0, math.exp(-y))
    while a + 1.0 <= df / 2.0:
        p += math.exp(a * math.log(y) - y - math.lgamma(a + 1.0))
        a += 1.0
    return p


def split_check(payload: dict | None, shares: dict[str, float] | None) -> dict | None:
    """Were users split as the experiment says? Flagsmith's own srm_p_value when it computed one. It often doesn't: its
    check reads the split from the environment's default allocation (a TODO in its code says so), and an experiment
    that sets its split on the experiment's own rollout, as Hypocenter's do, gets none (seen on every experiment on
    26 Nov 2026; Flagsmith issue #9128, fix parked in #8798). Then the same test here, on the identities per variant
    and the experiment's own split."""
    if not payload:
        return None
    if payload.get("srm_p_value") is not None:
        return {"p": payload["srm_p_value"], "source": "flagsmith"}
    variants = ((payload.get("metrics") or [{}])[0] or {}).get("variants") or {}
    if not shares or set(shares) - set(variants):
        return None
    observed = [int((variants[k] or {}).get("n") or 0) for k in shares]
    if sum(observed) < SRM_MIN_TOTAL or min(sum(observed) * x for x in shares.values()) < 5:
        return None     # Flagsmith's minimum, and the chi-squared test's own: at least 5 expected in every variant
    p = srm_p(observed, list(shares.values()))
    return {"p": p, "source": "hypocenter", "observed": dict(zip(shares, observed)), "expected": shares} if p is not None else None


def rollout_shares(feature: dict, roll: dict | None) -> dict[str, float] | None:
    """The split an experiment's rollout sets: each variant's allocation, control the rest. None when it can't be read."""
    mv = (roll or {}).get("multivariate_feature_state_values") or []
    if not mv:
        return None
    shares = {_option_value(feature, m["multivariate_feature_option"]): m["percentage_allocation"] / 100 for m in mv}
    rest = 1 - sum(shares.values())
    if rest < 0 or "control" in shares:
        return None
    return {**{k: v for k, v in shares.items() if v > 0}, "control": rest} if rest > 0 else None


def steady_shares(g: Graph, e: dict, feature: dict) -> dict[str, float] | None:
    """The experiment's split, when it has stayed as it was when Hypocenter first saw it: no ramp, no change. Flagsmith's
    counts are totals since the start, so after a ramp (5% to 20%) or a fix (v2 to 0%) no single split describes them,
    and testing them against today's would call a healthy experiment broken. None then: the split test is skipped."""
    shares = rollout_shares(feature, e.get("experiment_rollout"))
    if not shares:
        return None
    now = json.dumps(sorted(shares.items()))
    g.write("MERGE (s:ExperimentSplit {experiment: $e}) ON CREATE SET s.split = $now, s.at = $t",
            {"e": str(e["id"]), "now": now, "t": int(time.time())})
    first = g.read("MATCH (s:ExperimentSplit {experiment: $e}) RETURN s.split AS split", {"e": str(e["id"])})
    ramped = g.read("MATCH (r:Ramp {experiment: $e}) RETURN r.at AS at LIMIT 1", {"e": str(e["id"])})
    return shares if first and first[0]["split"] == now and not ramped else None


def interpret(metric_result: dict, control: str = "control", split: dict | None = None,
              require_interval: bool = True) -> list[dict]:
    """Flagsmith's verdict for one metric, per treatment arm, on a lower-is-better metric (errors, latency).

    worse         chance to beat control under 5% (Flagsmith's "losing") and the 95% credible interval on the lift
                  clear of zero: the arm's users fail more
    leaning_worse under 5%, but the interval still spans zero: the data still fits the arm being no worse, so it
                  isn't called (not proven yet: it needs more traffic). `require_interval=False` is the old rule
    better        over 95%
    no_difference enough users in both arms (50 each) and neither threshold reached
    not_enough_data otherwise
    broken_split  `split` (split_check) says users weren't split as configured: the numbers can't blame or clear
    """
    variants = metric_result.get("variants") or {}
    inference = metric_result.get("inference") or {}
    base = variants.get(control) or {}
    out = []
    for arm in inference or {a: None for a in variants if a != control}:
        inf = inference.get(arm) or {}      # a young experiment can have an arm with no inference yet (null)
        v = variants.get(arm) or {}
        n_c, n_t = base.get("n") or 0, v.get("n") or 0
        computed = None
        if inf.get("chance_to_win") is None and n_c >= MIN_PER_ARM and n_t >= MIN_PER_ARM:
            # Seen live (22 Nov 2026): Flagsmith returned the counts (60 of 205 failing against 3 of 912) and no
            # inference for the arm, even after a fresh refresh. With counts like that, compute it from them.
            inf, computed = (_beta_binomial(v, base) or inf), "hypocenter"
            if inf.get("chance_to_win") is None:
                computed = None
        p = inf.get("chance_to_win")
        if n_c < MIN_PER_ARM or n_t < MIN_PER_ARM or p is None:
            verdict = "not_enough_data"
        elif p < LOSING:
            spans = inf.get("ci_low") is not None and inf["ci_low"] <= 0
            verdict = "leaning_worse" if require_interval and spans else "worse"
        elif p > WINNING:
            verdict = "better"
        else:
            verdict = "no_difference"
        rate = lambda x: (x.get("sum") or 0) / x["n"] if x.get("n") else None  # noqa: E731
        if split and split.get("p") is not None and split["p"] < SRM_BROKEN:
            verdict = "broken_split"
        out.append({"arm": arm, "verdict": verdict, "chance_to_win": p, "lift": inf.get("lift"),
                    "ci_low": inf.get("ci_low"), "ci_high": inf.get("ci_high"), "control_n": n_c, "arm_n": n_t,
                    "control_rate": rate(base), "arm_rate": rate(v), "computed_by": computed,
                    "srm_p": (split or {}).get("p"), "srm_source": (split or {}).get("source")})
    return out


def _beta_binomial(arm: dict, control: dict, draws: int = 40000) -> dict | None:
    """Chance the arm beats control on a lower-is-better 0/1 metric (each identity failed or didn't), from the counts:
    Beta(1 + failures, 1 + successes) for each, sampled with a fixed seed so the same counts give the same answer.
    Also the lift (arm rate / control rate - 1) with a 95% interval. None unless the metric is 0/1 counts."""
    import numpy as np
    n_a, s_a, n_c, s_c = arm.get("n") or 0, arm.get("sum"), control.get("n") or 0, control.get("sum")
    if s_a is None or s_c is None or not (0 <= s_a <= n_a and 0 <= s_c <= n_c):
        return None
    if arm.get("sum_squares") not in (None, s_a) or control.get("sum_squares") not in (None, s_c):
        return None             # not a 0/1 metric: leave it to Flagsmith
    rng = np.random.default_rng(7)
    a = rng.beta(1 + s_a, 1 + n_a - s_a, draws)
    c = rng.beta(1 + s_c, 1 + n_c - s_c, draws)
    lift = a / c - 1
    return {"chance_to_win": float((a < c).mean()), "lift": float(np.median(lift)),
            "ci_low": float(np.quantile(lift, 0.025)), "ci_high": float(np.quantile(lift, 0.975))}


def record_experiment(g: Graph, *, exp_id: str, key: str, service: str, metric: str, arm: dict, as_of: int,
                      source: str = "flagsmith", name: str = "", hypothesis: str = "", split: str = "",
                      status: str = "", started_at: int | None = None) -> None:
    """Keep the latest verdict for (experiment, metric, arm). G9 reads these; the case file's Flagsmith card shows them."""
    g.write("""
        MERGE (e:Experiment {id: $id, metric: $metric, arm: $arm})
        SET e.key = $key, e.service = $svc, e.name = $name, e.hypothesis = $hyp, e.source = $source, e.as_of = $as_of,
            e.split = $split, e.status = $status, e.started_at = $started,
            e.verdict = $v.verdict, e.chance_to_win = $v.chance_to_win, e.lift = $v.lift, e.ci_low = $v.ci_low,
            e.ci_high = $v.ci_high, e.control_n = $v.control_n, e.arm_n = $v.arm_n, e.control_rate = $v.control_rate,
            e.arm_rate = $v.arm_rate, e.computed_by = $v.computed_by, e.srm_p = $v.srm_p, e.srm_source = $v.srm_source""",
            {"id": exp_id, "metric": metric, "arm": arm["arm"], "key": key, "svc": service, "name": name,
             "hyp": hypothesis, "source": source, "as_of": as_of,
             "v": {"computed_by": None, "srm_p": None, "srm_source": None, **arm}, "split": split, "status": status,
             "started": started_at})


def autostop_reasons(g: Graph, service: str, key: str) -> list[str]:
    """Why a standing approval may not stop this flag on its own (empty: it may). Only for a flag with an experiment:
    its users must fail more with Flagsmith's chance to beat control under AUTOSTOP_CHANCE, and the variant must
    serve at most AUTOSTOP_MAX_SHARE% of users. A flag with no experiment keeps the standing approval's usual terms."""
    vs = experiment_verdicts(g, service, key)
    if not vs:
        return []
    worse = [v for v in vs if v["verdict"] == "worse"]
    if not worse:
        return [f"Flagsmith's experiment on {key} doesn't say its users fail more"]
    v = worse[0]
    out = []
    p = v.get("chance_to_win")
    if p is None or p >= AUTOSTOP_CHANCE:
        out.append(f"Flagsmith's chance that {key} {v['arm']} beats control is "
                   f"{'unknown' if p is None else f'{p:.1%}'}, not under {AUTOSTOP_CHANCE:.0%}: enough to alert a person, "
                   f"not to stop it without one")
    share = _share(g, service, key, v)
    if share is None or share > AUTOSTOP_MAX_SHARE:
        out.append(f"{v['arm']} serves {'an unknown share' if share is None else f'{share:g}%'} of users: auto-stop is "
                   f"only for canaries up to {AUTOSTOP_MAX_SHARE:g}%")
    return out


def _share(g: Graph, service: str, key: str, v: dict) -> float | None:
    """The % of users the arm is set to get (the experiment's split), else what Flagsmith counted."""
    row = g.read("""MATCH (e:Experiment {key: $key, service: $svc, arm: $arm}) RETURN e.split AS split
                    ORDER BY e.as_of DESC LIMIT 1""", {"key": key, "svc": service, "arm": v["arm"]})
    m = re.search(rf"(?:^|, ){re.escape(str(v['arm']))} for ([\d.]+)%", (row[0]["split"] or "") if row else "")
    if m:
        return float(m.group(1))
    n = (v.get("arm_n") or 0) + (v.get("control_n") or 0)
    return round(100 * (v.get("arm_n") or 0) / n, 1) if n else None


def experiment_verdicts(g: Graph, service: str, key: str | None = None) -> list[dict]:
    """Every recorded experiment verdict on flags of this service (or one flag)."""
    return g.read("""
        MATCH (e:Experiment {service: $svc}) WHERE $key IS NULL OR e.key = $key
        RETURN e.id AS id, e.key AS key, e.name AS name, e.metric AS metric, e.arm AS arm, e.verdict AS verdict,
               e.chance_to_win AS chance_to_win, e.lift AS lift, e.ci_low AS ci_low, e.ci_high AS ci_high,
               e.control_n AS control_n, e.arm_n AS arm_n, e.control_rate AS control_rate, e.arm_rate AS arm_rate,
               e.source AS source, e.as_of AS as_of, e.computed_by AS computed_by, e.srm_p AS srm_p,
               e.srm_source AS srm_source
        ORDER BY e.as_of DESC""", {"svc": service, "key": key})


def _fresh_results(base: str, wait_s: float) -> tuple[int, object]:
    """Ask Flagsmith to recompute an experiment's results and wait (up to wait_s) for the new ones. Flagsmith allows
    one refresh per experiment every 5 minutes; when it refuses (429), the latest results it has are used."""
    _call("POST", base + "/exposures/refresh/")
    st, _ = _call("POST", base + "/results/refresh/")
    deadline = time.time() + (wait_s if st in (200, 202) else 0)
    while True:
        st, res = _call("GET", base + "/results/")
        r = (res or {}).get("results") or {} if st == 200 else {}
        done = r.get("as_of") and r.get("as_of") >= (r.get("refresh_requested_at") or "")
        if done or r.get("last_error_at") and r["last_error_at"] >= (r.get("refresh_requested_at") or "") or time.time() >= deadline:
            return st, res
        time.sleep(1.5)


def sync(tenant: str | None = None, refresh: bool = False, wait_s: float = 30) -> dict:
    """Read every experiment in the linked environment: record when its split started (a flag change: the moment
    some users began getting the new version) and Flagsmith's current results on lower-is-better metrics."""
    from . import ingest
    c = cfg()
    tenant = tenant or c["tenant"]
    if not linked(tenant):
        return {"synced": False, "reason": "tenant not linked to Flagsmith"}
    g = Graph(tenant)
    env = c["environment"]
    st, exps = _call("GET", f"/api/v1/environments/{env}/experiments/")
    if st != 200:
        return {"synced": False, "reason": f"experiments: HTTP {st}"}
    st, mets = _call("GET", f"/api/v1/environments/{env}/experiment-metrics/")
    metrics = {m["id"]: m for m in _rows(mets)} if st == 200 else {}
    out = {"synced": True, "experiments": [], "changes": [], "verdicts": 0, "errors": []}
    for listed in _rows(exps):
        try:
            _sync_one(g, listed, metrics, refresh, wait_s, out)
        except Exception as e:          # noqa: BLE001 - one odd experiment must not hide the others
            out["errors"].append(f"experiment {listed.get('id')}: {type(e).__name__}: {e}"[:200])
    return out


def _sync_one(g: Graph, listed: dict, metrics: dict, refresh: bool, wait_s: float, out: dict) -> None:
    from . import ingest
    c = cfg()
    env = c["environment"]
    if listed.get("status") not in ("running", "paused", "completed"):
        return
    e = _experiment(listed["id"]) or listed
    if not still_serving(e):
        return          # nobody is served anything by it any more
    feature = _feature(_fid(e["feature"]))
    svc = service_of(feature["name"], feature.get("description"), c["services"]) if feature else None
    if not feature or not svc:
        return
    roll = e.get("experiment_rollout") or {}
    split_now = ", ".join(f"{_option_value(feature, m['multivariate_feature_option'])} for {m['percentage_allocation']:g}%"
                          for m in roll.get("multivariate_feature_state_values") or [])
    if e.get("started_at"):
        split = ", ".join(f"{_option_value(feature, m['multivariate_feature_option'])} for {m['percentage_allocation']:g}%"
                          for m in roll.get("multivariate_feature_state_values") or [])
        cid = f"F-{EXPERIMENT_CHANGE_BASE + int(e['id'])}"
        rec = ingest.record_change(g, "flag", svc, f"{feature['name']}: experiment '{e['name']}' started, {split}"[:300],
                                   _ts(e["started_at"]), None, None, feature["name"],
                                   f"on: {(roll.get('feature_state_value') or {}).get('value', '')} for everyone",
                                   f"on: {split}" if split else "on", "high", cid)
        g.write("MATCH (c:Change {id: $id}) SET c.source = 'flagsmith', c.experiment = $e", {"id": cid, "e": str(e["id"])})
        # who started it or changed its rollout, if that arrived first (note_experiment_author); else the audit log
        g.write("""MATCH (c:Change {id: $id}), (x:ExperimentAuthor {experiment: $e}) WHERE c.author IS NULL
                   SET c.author = x.author, c.author_source = x.source, c.author_at = x.at""", {"id": cid, "e": int(e["id"])})
        if not g.read("MATCH (c:Change {id: $id}) WHERE c.author IS NOT NULL OR c.author_why IS NOT NULL RETURN c.id AS id", {"id": cid}):
            who = audit_author(str(e.get("name") or ""), _ts(e["started_at"]))
            if who["author"]:
                note_experiment_author(g, int(e["id"]), who["author"], _ts(e["started_at"]), feature["name"], "audit_log")
            else:
                hidden = "isn't visible" in (who.get("why") or "")
                g.write("MATCH (c:Change {id: $id}) SET c.author_why = $why", {"id": cid, "why": (
                    "Flagsmith sends no webhook when an experiment starts (only when its rollout changes), and its audit "
                    + ("log isn't visible to the API on this plan (it is on Scale-Up, Enterprise or a self-hosted licence)"
                       if hidden else "log has no entry for it"))})
        out["changes"].append(rec["id"])
    base = f"/api/v1/environments/{env}/experiments/{e['id']}"
    st, res = _fresh_results(base, wait_s) if refresh else _call("GET", base + "/results/")
    payload = ((res or {}).get("results") or {}).get("payload") if st == 200 else None
    as_of = _ts(((res or {}).get("results") or {}).get("as_of")) if payload else None
    srm = split_check(payload, steady_shares(g, e, feature))
    for mr in (payload or {}).get("metrics") or []:
        m = metrics.get(mr.get("metric_id")) or {}
        if m.get("direction") != "down":
            return          # only lower-is-better metrics can say "the flag's users fail more"
        for arm in interpret(mr, split=srm):
            record_experiment(g, exp_id=str(e["id"]), key=feature["name"], service=svc, metric=m.get("name", "?"),
                              arm=arm, as_of=as_of, name=e.get("name", ""), hypothesis=e.get("hypothesis", ""),
                              split=split_now, status=e.get("status") or "",
                              started_at=_ts(e["started_at"]) if e.get("started_at") else None)
            out["verdicts"] += 1
    out["experiments"].append({"id": e["id"], "feature": feature["name"], "service": svc, "status": e.get("status"),
                               "results": bool(payload)})


_features: dict[int, dict] = {}


def _feature(fid: int) -> dict | None:
    if fid not in _features:
        c = cfg()
        st, f = _call("GET", f"/api/v1/projects/{c['project']}/features/{fid}/")
        if st != 200:
            return None
        st, mv = _call("GET", f"/api/v1/projects/{c['project']}/features/{fid}/mv-options/")
        f["mv"] = {o["id"]: o for o in _rows(mv)} if st == 200 else {}
        _features[fid] = f
    return _features[fid]


def _option_value(feature: dict, option_id: int) -> str:
    o = (feature.get("mv") or {}).get(option_id) or {}
    return str(o.get("key") or o.get("string_value") or o.get("integer_value") or option_id)


# --- out: Feature Health and the fix ----------------------------------------------------------------------------

def ensure_health_provider() -> str | None:
    """The Feature Health webhook URL for the project (creates the Webhook provider once)."""
    c = cfg()
    if c["health_webhook"]:
        return c["health_webhook"]
    st, provs = _call("GET", f"/api/v1/projects/{c['project']}/feature-health/providers/")
    prov = next((p for p in _rows(provs) if p.get("name") == "Webhook"), None) if st == 200 else None
    if not prov:
        st, prov = _call("POST", f"/api/v1/projects/{c['project']}/feature-health/providers/", {"name": "Webhook"})
        if st not in (200, 201):
            return None
    url = prov.get("webhook_url") or ""
    return c["url"] + url if url.startswith("/") else url


def environment_name() -> str | None:
    c = cfg()
    st, env = _call("GET", f"/api/v1/environments/{c['environment']}/")
    return env.get("name") if st == 200 and isinstance(env, dict) else None


def _note_health(g: Graph, key: str, health: str, title: str, reported: bool, incident_id: str | None) -> None:
    """What Hypocenter told Flagsmith's Feature Health, kept with the incident for the case file."""
    g.write("""CREATE (h:HealthReport {key: $key, health: $health, title: $title, reported: $reported, at: $at,
                                      incident: $inc})""",
            {"key": key, "health": health, "title": title, "reported": bool(reported), "at": int(time.time()),
             "inc": incident_id})


def report_health(feature: str, healthy: bool, text: str, title: str, link: str | None = None) -> dict:
    """Mark a flag healthy or unhealthy in Flagsmith (Feature Health), with Hypocenter's evidence as the reason."""
    if cfg()["read_only"]:
        return {"reported": False, "reason": "read-only: Hypocenter doesn't write to Flagsmith"}
    url = ensure_health_provider()
    if not url:
        return {"reported": False, "reason": "no Feature Health provider"}
    body = {"feature": feature, "status": "healthy" if healthy else "unhealthy",
            "reason": {"text_blocks": [{"title": title, "text": text[:2000]}],
                       "url_blocks": [{"title": "Hypocenter case file", "url": link}] if link else []}}
    env = environment_name()
    if env:
        body["environment"] = env
    st, r = _call("POST", "", body, auth=False, url=url)
    return {"reported": st in (200, 201, 202), "status": st, "feature": feature, "health": body["status"]}


def _experiment_on(feature_id: int) -> dict | None:
    st, exps = _call("GET", f"/api/v1/environments/{cfg()['environment']}/experiments/")
    mine = [_experiment(e["id"]) or e for e in _rows(exps) if _fid(e.get("feature")) == feature_id
            and e.get("status") in ("running", "paused", "completed")] if st == 200 else []
    live = [e for e in mine if still_serving(e)]
    live.sort(key=lambda e: e.get("status") == "completed")      # a running or paused one first
    return live[0] if live else None


SERVED_WORKERS = int(os.environ.get("HYPOCENTER_SERVED_WORKERS", "16"))


def served(feature: str, sample: int = 200, prefix: str = "hypocenter-verify", traits: dict | None = None) -> dict:
    """What users are actually served now: evaluate the flag for a sample of identities through the same flags API
    the services use. The strongest check that a fix landed: not a setting read back, the value people get. With
    traits, the sample identities carry them (country=JP), so a segment's override is what they are evaluated by."""
    env = cfg()["environment"]
    if cfg()["read_only"]:
        return {"ok": False, "status": 403, "reason": "read-only: evaluating identities would create them in Flagsmith"}
    def one(i: int) -> tuple[int, str | None]:
        if traits:
            st, r = _call("POST", "/api/v1/identities/", {"identifier": f"{prefix}-{i}", "traits": [
                {"trait_key": k, "trait_value": v} for k, v in traits.items()]}, auth=False, headers={"X-Environment-Key": env})
        else:
            st, r = _call("GET", f"/api/v1/identities/?identifier={prefix}-{i}", auth=False, headers={"X-Environment-Key": env})
        if st != 200:
            return st, None
        flag = next((f for f in (r or {}).get("flags", []) if (f.get("feature") or {}).get("name") == feature), None)
        if not flag or not flag.get("enabled"):
            return st, "off"
        v = flag.get("feature_state_value")
        return st, "on" if v in (None, "") else str(v)     # a plain on/off flag has no value

    # in parallel: one at a time, 200 users over the internet to Flagsmith cloud took about a minute (26 Nov 2026)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=SERVED_WORKERS) as pool:
        got = list(pool.map(one, range(sample)))
    bad = next((st for st, _ in got if st != 200), None)
    if bad is not None:
        return {"ok": False, "status": bad}
    counts: dict[str, int] = {}
    for _, k in got:
        counts[k] = counts.get(k, 0) + 1
    return {"ok": True, "sample": sample, "served": counts}


def disable_flag(feature: str, arm: str | None = None) -> dict:
    """The approved fix: stop the flag's users getting what broke them, then check what users are served.

    With an experiment running on the flag, the experiment's rollout decides what users get (turning the flag off
    in the environment, or pausing the experiment, changes nothing they are served; checked on Flagsmith 2026-11).
    So the fix pauses the experiment, which keeps its results as evidence, and sets the guilty arm to 0%. Without an
    experiment it turns the flag off for everyone."""
    c = cfg()
    env = c["environment"]
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={feature}")
    f = next((x for x in _rows(feats) if x.get("name") == feature), None) if st == 200 else None
    if not f:
        return {"applied": False, "reason": f"no flag {feature} in Flagsmith"}
    exp = _experiment_on(f["id"])
    if exp and exp.get("status") == "completed":
        now = served(feature)
        return {"applied": False, "status": 409, "feature": feature, "served": now.get("served"), "sample": now.get("sample"),
                "how": f"nothing: experiment {exp['id']} is completed with a variant still allocated, and Flagsmith "
                       f"refuses to change a completed experiment's rollout or its override. Escalate to the Flagsmith admin",
                "still_bad": {k: n for k, n in (now.get("served") or {}).items()
                              if k != str((exp.get("experiment_rollout") or {}).get("feature_state_value", {}).get("value"))}}
    if exp:
        base = f"/api/v1/environments/{env}/experiments/{exp['id']}"
        if exp.get("status") == "running":
            _call("POST", base + "/pause/")
        roll = exp.get("experiment_rollout") or {}
        options = (_feature(f["id"]) or {}).get("mv") or {}
        mvs = []
        for m in roll.get("multivariate_feature_state_values") or []:
            o = options.get(m["multivariate_feature_option"]) or {}
            guilty = arm is None or arm in (o.get("key"), o.get("string_value"))
            mvs.append({"multivariate_feature_option": m["multivariate_feature_option"],
                        "percentage_allocation": 0 if guilty else m["percentage_allocation"]})
        # PATCH .../rollout/ needs the whole rollout: partial bodies are refused (400).
        st, _ = _call("PATCH", base + "/rollout/", {"enabled": roll.get("enabled", True),
                                                   "rollout_percentage": roll.get("rollout_percentage", 100),
                                                   "feature_state_value": roll.get("feature_state_value"),
                                                   "multivariate_feature_state_values": mvs})
        how = f"paused experiment {exp['id']} and set {arm or 'every variant'} to 0%"
        control = str((roll.get("feature_state_value") or {}).get("value"))
    else:
        st, states = _call("GET", f"/api/v1/environments/{env}/featurestates/?feature={f['id']}")
        row = next((x for x in _rows(states) if x.get("identity") is None and x.get("feature_segment") is None), None)
        if not row:
            return {"applied": False, "reason": "no environment-wide state for the flag"}
        if _versioned():    # v2 feature versioning: a change is a new published version of the flag
            st, _ = _publish_version(f["id"], update=[_off(row)])
        else:
            st, _ = _call("PATCH", f"/api/v1/environments/{env}/featurestates/{row['id']}/", {"enabled": False})
        how, control = "turned the flag off for everyone", "off"
    now = served(feature)
    bad = {k: n for k, n in (now.get("served") or {}).items() if k != control}
    # the second, independent reading: the flag's configuration, through Flagsmith's own MCP server
    from . import flagsmith_mcp
    conf = flagsmith_mcp.config_check(feature, project=c["project"], environment_key=env, environment_id=_env_id(),
                                      experiment_id=exp["id"] if exp else None, arm=arm)
    return {"applied": now.get("ok", False) and not bad and conf["ok"] is not False, "status": st, "feature": feature,
            "how": how, "served": now.get("served"), "sample": now.get("sample"), "still_bad": bad, "config": conf,
            "state": "off" if control == "off" else f"everyone on {control}"}


_env_ids: dict[str, int] = {}
_versioned_envs: dict[str, bool] = {}


def _versioned() -> bool:
    """Whether the environment uses Flagsmith's v2 feature versioning (new environments on Flagsmith cloud do). There a
    flag changes only by publishing a new version of it: PATCH .../featurestates/ and create-segment-override are
    refused with 400."""
    env = cfg()["environment"]
    if env not in _versioned_envs:
        st, e = _call("GET", f"/api/v1/environments/{env}/")
        if st != 200 or not isinstance(e, dict):
            return False
        _versioned_envs[env], _env_ids[env] = bool(e.get("use_v2_feature_versioning")), e["id"]
    return _versioned_envs[env]


def _publish_version(fid: int, update: list | None = None, create: list | None = None) -> tuple[int, object]:
    """One change to a flag in a versioned environment, published at once: `update` the environment-wide state (or an
    existing segment override), `create` new segment overrides."""
    return _call("POST", f"/api/v1/environments/{_env_id()}/features/{fid}/versions/",
                 {"publish_immediately": True, "feature_states_to_update": update or [], "feature_states_to_create": create or []})


def _value(v) -> dict:
    """A flag value in the shape Flagsmith's write serializers take."""
    if isinstance(v, bool):
        return {"type": "bool", "boolean_value": v}
    if isinstance(v, int):
        return {"type": "int", "integer_value": v}
    return {"type": "unicode", "string_value": None if v is None else str(v)}


def _off(row: dict) -> dict:
    """The environment-wide state `row`, turned off, with its value and variant split kept as they are."""
    return {"feature_segment": None, "enabled": False, "feature_state_value": _value(row.get("feature_state_value")),
            "multivariate_feature_state_values": [
                {"multivariate_feature_option": m["multivariate_feature_option"],
                 "percentage_allocation": m["percentage_allocation"]}
                for m in row.get("multivariate_feature_state_values") or []]}


def _env_id() -> int | None:
    """The environment's numeric id (the admin API's `environment` filter takes it, not the key)."""
    env = cfg()["environment"]
    if env not in _env_ids:
        st, e = _call("GET", f"/api/v1/environments/{env}/")
        if st != 200 or not isinstance(e, dict):
            return None
        _env_ids[env] = e["id"]
    return _env_ids[env]


def manual_fix(feature: str, arm: str | None = None, seg: dict | None = None) -> dict:
    """Read-only mode: what the person should change in Flagsmith, said exactly. Hypocenter sees the change (webhook or
    polling) and checks it landed; with an experiment, the watchdog sees the variant stop being served."""
    c = cfg()
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={feature}")
    f = next((x for x in _rows(feats) if x.get("name") == feature), None) if st == 200 else None
    exp = _experiment_on(f["id"]) if f else None
    where = f" ({c['dashboard']}/project/{c['project']}/environment/{c['environment']}/features)" if c["dashboard"] else ""
    if seg:
        how = (f"read-only: in Flagsmith, create a segment {seg['trait']} = {seg['value']} and give {feature} an override "
               f"for it at priority 0 that serves {'the control value' if exp else 'the flag off'}{where}. Everyone else keeps "
               f"{arm or 'the flag'}. Hypocenter sees the alerts clear")
    elif exp:
        how = (f"read-only: in Flagsmith, set {arm or 'the variant'} to 0% in experiment {exp['id']} on {feature}{where}. "
               f"Turning the flag off doesn't stop an experiment's variant. Hypocenter checks it when the variant stops being served")
    else:
        how = f"read-only: in Flagsmith, turn {feature} off{where}. Hypocenter sees the change and checks it landed"
    return {"applied": False, "read_only": True, "feature": feature, "how": how,
            "experiment": exp["id"] if exp else None}


# --- who was affected, and a fix for only them ---------------------------------------------------------------------
# Flagsmith knows who is served what: every identity with its traits (country, platform, plan), and what each one
# gets. Read when the verdict lands, before the fix, because afterwards nobody gets the variant any more:
#   - who got the guilty variant, by trait, from a sample of identities (the newest Flagsmith has);
#   - with monitoring's dimensions (alerts labelled country=JP), whether the failure is confined to one segment;
#   - if it is, the fix is a segment override at priority 0 for that segment only. It is evaluated before every other
#     override, an experiment's included (Flagsmith runs an experiment as the segment experiment-<id>-rollout:
#     checked on 2.293.0, a priority-0 override serves its value to the segment while the experiment goes on for
#     everyone else). Everyone else keeps the new version; the person approving can still widen it to everyone.

AFFECTED_SAMPLE = int(os.environ.get("HYPOCENTER_AFFECTED_SAMPLE", "400"))
AFFECTED_TRAIT_VALUES = 12      # a trait with more distinct values than this is an id, not a segment


def _newest_identities(n: int) -> tuple[list[str], str]:
    """Up to n identifiers, newest first (the admin API lists identities oldest first, with a count). Flagsmith cloud
    keeps identities at the edge, listed in no particular order: there it's a sample, and said so."""
    env = cfg()["environment"]
    size = 100
    st, r = _call("GET", f"/api/v1/environments/{env}/identities/?page_size=1")
    out: list[str] = []
    if st == 200 and isinstance(r, dict) and r.get("count"):
        page = -(-r["count"] // size)
        while page >= 1 and len(out) < n:
            st, r = _call("GET", f"/api/v1/environments/{env}/identities/?page_size={size}&page={page}")
            if st != 200:
                break
            out += [x["identifier"] for x in reversed(_rows(r)) if not str(x.get("identifier", "")).startswith("hypocenter-")]
            page -= 1
        return out[:n], "newest"
    st, r = _call("GET", f"/api/v1/environments/{env}/edge-identities/?page_size={size}")
    while st == 200 and len(out) < n:
        out += [x.get("identifier") for x in _rows(r) if x.get("identifier") and not x["identifier"].startswith("hypocenter-")]
        key = (r or {}).get("last_evaluated_key") if isinstance(r, dict) else None
        if not key:
            break
        st, r = _call("GET", f"/api/v1/environments/{env}/edge-identities/?page_size={size}&last_evaluated_key={urllib.parse.quote(str(key))}")
    return out[:n], "sample"


def _served_to(identifier: str, feature: str) -> dict | None:
    """What one identity is served, with its traits (a read: the identity exists already)."""
    q = urllib.parse.urlencode({"identifier": identifier})
    st, r = _call("GET", f"/api/v1/identities/?{q}", auth=False, headers={"X-Environment-Key": cfg()["environment"]})
    if st != 200 or not isinstance(r, dict):
        return None
    flag = next((f for f in r.get("flags") or [] if (f.get("feature") or {}).get("name") == feature), None)
    return {"identity": identifier, "served": "off" if not flag or not flag.get("enabled") else str(flag.get("feature_state_value")),
            "traits": {t.get("trait_key"): t.get("trait_value") for t in r.get("traits") or [] if t.get("trait_key")}}


def _guilty_values(lead: dict) -> tuple[str | None, set[str] | None]:
    """The arm a flag's experiment blames and the values that mean someone gets it. A plain flag turned on: anything
    but off (None)."""
    v = next((v for v in lead.get("verdicts") or [] if v.get("verdict") == "worse"), None)
    if v:
        values = {v["arm"]}
        st, feats = _call("GET", f"/api/v1/projects/{cfg()['project']}/features/?search={urllib.parse.quote(lead['key'])}")
        f = next((x for x in _rows(feats) if x.get("name") == lead["key"]), None) if st == 200 else None
        for o in ((_feature(f["id"]) or {}).get("mv") or {}).values() if f else []:
            if v["arm"] in (o.get("key"), o.get("string_value")):
                values |= {str(x) for x in (o.get("key"), o.get("string_value"), o.get("integer_value")) if x is not None}
        return v["arm"], values
    split = re.findall(r"([^,:]+?) for \d", lead.get("summary") or "")
    return (split[0].strip(), {x.strip() for x in split}) if split else (None, None)


def incident_dimensions(g: Graph, incident_id: str) -> dict:
    """The labels every alert of the incident shares beyond routing (ingest.dimensions): {'country': 'JP'} when every
    page is for Japan. Empty when any alert has none: then monitoring sees the whole path failing. The alerts firing
    now decide it (what a fix is for is what's failing); once none are, all of the incident's alerts."""
    rows = g.read("""
        MATCH (i:Incident {id: $id})-[:SYMPTOM_ON]->(sym:Service)
        MATCH (a:Alert)-[:FIRED_ON]->(s:Service) WHERE a.at >= i.started - 600 AND a.at <= i.started + 3600
              AND (s = sym OR (sym)-[:CALLS*1..5]->(s)) AND (a.cleared_at IS NULL OR a.cleared_at >= i.started)
              AND NOT coalesce(a.signal, '') STARTS WITH 'Flagsmith guardrail'
        RETURN DISTINCT a.id AS id, a.dims AS dims, a.cleared_at IS NULL AS firing""", {"id": incident_id})
    # the guardrail watchdog's alert is the experiment across all its users: it says nothing about any one segment
    rows = [r for r in rows if r["firing"]] or rows
    dims = [json.loads(r["dims"]) if r["dims"] else {} for r in rows]
    if not dims:
        return {}
    return {k: v for k, v in dims[0].items() if all(d.get(k) == v for d in dims[1:])}


def affected(g: Graph, incident_id: str, refresh: bool = False) -> dict | None:
    """Who got the guilty flag's variant: a sample of identities from Flagsmith, each with what it is served and its
    traits, counted by trait. Kept with the incident (the fix stops the variant, so it can only be read before)."""
    if not linked(g.tenant):
        return None
    snap = g.read("MATCH (x:Affected {incident: $id}) RETURN x.data AS d", {"id": incident_id})
    if snap and not refresh:
        return _with_failing(g, incident_id, json.loads(snap[0]["d"]))
    card = incident_card(g, incident_id)
    lead = next((f for f in card["flags"] if f["role"] == "leader"), None)
    if not lead:
        return None
    if any(x["status"] == "executed" for x in card["fixes"]):
        return _with_failing(g, incident_id, json.loads(snap[0]["d"])) if snap else {
            "available": False, "flag": lead["key"],
            "why": "the fix already stopped the variant: who got it is read when the verdict lands, before the fix"}
    arm, guilty = _guilty_values(lead)
    ids, how = _newest_identities(AFFECTED_SAMPLE)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as ex:
        rows = [r for r in ex.map(lambda i: _served_to(i, lead["key"]), ids) if r]
    hit = (lambda v: v in guilty) if guilty else (lambda v: v != "off")
    got = [r for r in rows if hit(r["served"])]
    failing = incident_dimensions(g, incident_id)
    traits = []
    for k in sorted({k for r in rows for k in r["traits"]}):
        vals: dict[str, dict] = {}
        for r in rows:
            if r["traits"].get(k) is None:
                continue
            d = vals.setdefault(str(r["traits"][k]), {"value": str(r["traits"][k]), "users": 0, "got": 0})
            d["users"] += 1
            d["got"] += hit(r["served"])
        if 1 < len(vals) <= AFFECTED_TRAIT_VALUES and sum(d["users"] for d in vals.values()) >= len(rows) / 2:
            for d in vals.values():
                d["failing"] = failing.get(k) == d["value"]
            traits.append({"trait": k, "values": sorted(vals.values(), key=lambda d: (-d["got"], d["value"]))})
    exposed = (card.get("cost") or {}).get("exposed")
    data = {"available": True, "flag": lead["key"], "service": lead["service"], "arm": arm or "on", "sample": len(rows),
            "how": how, "got": len(got), "share": round(len(got) / len(rows), 3) if rows else None,
            "exposed": exposed, "failing": failing, "traits": traits, "at": int(time.time()),
            "identities": [{"identity": r["identity"], "traits": r["traits"]} for r in got]}
    g.write("MERGE (x:Affected {incident: $id}) SET x.data = $d, x.at = $at",
            {"id": incident_id, "d": json.dumps(data), "at": data["at"]})
    return data


def _with_failing(g: Graph, incident_id: str, data: dict) -> dict:
    """Which segment monitoring says is failing, now: alerts keep arriving after who-got-it was read."""
    if not data.get("available"):
        return data
    failing = incident_dimensions(g, incident_id)
    for t in data.get("traits") or []:
        for v in t["values"]:
            v["failing"] = failing.get(t["trait"]) == v["value"]
    return {**data, "failing": failing}


def segment_scope(g: Graph, incident_id: str) -> dict | None:
    """Is the failure confined to one segment? Every alert carries the same dimension (country=JP), the flag's
    identities have that trait, and the variant also goes to users outside it, for whom nothing pages. Then a fix for
    that segment only stops the failures and keeps the new version for everyone else."""
    dims = incident_dimensions(g, incident_id)
    if not dims:
        return None
    aff = affected(g, incident_id)
    if not aff or not aff.get("available"):
        return None
    for k, v in dims.items():
        t = next((t for t in aff["traits"] if t["trait"] == k), None)
        if not t:
            continue
        inside = sum(x["got"] for x in t["values"] if x["value"] == v)
        outside = sum(x["got"] for x in t["values"] if x["value"] != v)
        if inside and outside:
            arm = aff["arm"]
            return {"trait": k, "value": v, "inside": inside, "outside": outside, "got": aff["got"], "sample": aff["sample"],
                    "arm": arm, "flag": aff["flag"], "others": [x["value"] for x in t["values"] if x["value"] != v and x["got"]],
                    "why": f"Every alert in {incident_id} is for {k} = {v}. Of the {aff['got']} users in Flagsmith's sample "
                           f"who get {arm}, {outside} are outside {k} = {v} and nothing pages for them: they keep {arm}."}
    return None


def scope_action(g: Graph, action_id: str) -> dict | None:
    """A proposed disable_flag narrowed to the failing segment, when segment_scope finds one. The person approving
    sees the scope and can widen it to everyone (widen_action)."""
    if not linked(g.tenant):
        return None
    a = g.read("""MATCH (a:Action {id: $id, kind: 'disable_flag', status: 'proposed'})-[:FOR]->(i:Incident),
                        (a)-[:REVERTS]->(c:Change {kind: 'flag'})
                  RETURN i.id AS inc, c.key AS key, a.summary AS summary, a.segment AS seg LIMIT 1""", {"id": action_id})
    if not a or not a[0]["key"] or a[0]["seg"]:
        return None
    affected(g, a[0]["inc"])            # who gets the variant, read now: after the fix nobody does
    sc = segment_scope(g, a[0]["inc"])
    if not sc:
        return None
    summary = (f"Turn off {sc['flag']}{' ' + sc['arm'] if sc['arm'] != 'on' else ''} for {sc['trait']} = {sc['value']} "
               f"only (a Flagsmith segment override); everyone else keeps it")
    g.write("MATCH (a:Action {id: $id}) SET a.segment = $seg, a.full_summary = a.summary, a.summary = $s",
            {"id": action_id, "seg": json.dumps(sc), "s": summary})
    return sc


def rescope(g: Graph, incident_id: str) -> list[dict]:
    """A new alert joined the incident. A fix proposed for one segment still stands only if every alert is still for
    that segment: if not, it is widened to everyone, and the action says why. A fix proposed for everyone (the incident
    opened on the guardrail watchdog, then monitoring paged for one country) is narrowed, unless a person widened it."""
    out = []
    for a in g.read("""MATCH (a:Action {kind: 'disable_flag', status: 'proposed'})-[:FOR]->(:Incident {id: $id})
                       RETURN a.id AS id, a.segment AS seg, a.widened AS widened""", {"id": incident_id}):
        if not a["seg"]:
            sc = None if a["widened"] else scope_action(g, a["id"])
            if sc:
                out.append({"action": a["id"], "narrowed": f"{sc['trait']} = {sc['value']}"})
            continue
        seg = json.loads(a["seg"])
        if incident_dimensions(g, incident_id).get(seg["trait"]) != seg["value"]:
            why = f"widened to everyone: not every alert is for {seg['trait']} = {seg['value']} any more"
            g.write("""MATCH (a:Action {id: $id}) SET a.segment = NULL, a.summary = coalesce(a.full_summary, a.summary),
                                                    a.widened = $why""", {"id": a["id"], "why": why})
            out.append({"action": a["id"], "widened": why})
    return out


def segment_fixed(g: Graph, key: str, since: int = 0) -> dict | None:
    """A fix for one segment on this flag that landed since `since` (the experiment's start): the guardrail watchdog
    stands down for that experiment's variant. Flagsmith's experiment numbers are cumulative, so they still hold the
    failures from before the fix and can't show it worked; monitoring's per-segment pages, which scoped the fix, watch
    everyone else. A later experiment on the same flag is watched as usual."""
    r = g.read("""MATCH (a:Action {kind: 'disable_flag', status: 'executed', applied: 'APPLIED'})-[:REVERTS]->(:Change {key: $key})
                  WHERE a.segment IS NOT NULL AND a.decided_at >= $since
                  RETURN a.id AS id, a.segment AS seg ORDER BY a.decided_at DESC LIMIT 1""",
               {"key": key, "since": since})
    return {"action": r[0]["id"], **json.loads(r[0]["seg"])} if r else None


def widen_action(g: Graph, action_id: str) -> dict:
    """Turn a segment-only fix back into the fix for everyone, before it is approved."""
    a = g.read("MATCH (a:Action {id: $id}) RETURN a.status AS st, a.segment AS seg, a.full_summary AS full", {"id": action_id})
    if not a:
        raise KeyError(f"no action {action_id}")
    if a[0]["st"] != "proposed":
        raise ValueError(f"{action_id} is already {a[0]['st']}")
    if a[0]["seg"]:
        g.write("""MATCH (a:Action {id: $id}) SET a.segment = NULL, a.summary = coalesce(a.full_summary, a.summary),
                                                a.widened = 'widened to everyone by a person'""", {"id": action_id})
    return {"id": action_id, "segment": None, "summary": a[0]["full"]}


def _segment_named(name: str, trait: str, value: str) -> tuple[int, dict | None]:
    """The project segment `name` (trait = value), created if it isn't there."""
    c = cfg()
    st, segs = _call("GET", f"/api/v1/projects/{c['project']}/segments/?{urllib.parse.urlencode({'q': name})}")
    seg = next((x for x in _rows(segs) if x.get("name") == name), None) if st == 200 else None
    if seg:
        return 200, seg
    return _call("POST", f"/api/v1/projects/{c['project']}/segments/", {
        "name": name, "project": int(c["project"]) if str(c["project"]).isdigit() else c["project"],
        "description": f"Created by Hypocenter: the users a fix is for ({trait} = {value})",
        "rules": [{"type": "ALL", "conditions": [], "rules": [
            {"type": "ANY", "rules": [], "conditions": [{"property": trait, "operator": "EQUAL", "value": value}]}]}]})


def disable_for_segment(feature: str, arm: str | None, seg: dict, incident_id: str) -> dict:
    """The surgical fix: a segment for the failing users and an override at priority 0 that serves them what they had
    before (the experiment's control value, or the flag off). Then two samples through the flags API: users in the
    segment must get none of the variant, and users outside it still get it."""
    c = cfg()
    env, k, v = c["environment"], seg["trait"], seg["value"]
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={urllib.parse.quote(feature)}")
    f = next((x for x in _rows(feats) if x.get("name") == feature), None) if st == 200 else None
    if not f:
        return {"applied": False, "reason": f"no flag {feature} in Flagsmith"}
    exp = _experiment_on(f["id"])
    if exp:
        control = (exp.get("experiment_rollout") or {}).get("feature_state_value") or {}
        control = control.get("value") if isinstance(control, dict) else control
    else:
        control = f.get("initial_value") if f.get("type") == "MULTIVARIATE" else None
    name = f"hypocenter {incident_id}: {k} = {v}"[:200]
    st, sg = _segment_named(name, k, v)
    if st not in (200, 201) or not isinstance(sg, dict):
        return {"applied": False, "status": st, "feature": feature, "reason": f"couldn't create segment '{name}': HTTP {st}"}
    body = {"enabled": control is not None, "feature_segment": {"segment": sg["id"], "priority": 0}}
    if control is not None:
        body["feature_state_value"] = {"type": "unicode", "string_value": str(control)}
    if _versioned():
        body.setdefault("feature_state_value", _value(None))
        st, ov = _publish_version(f["id"], create=[body])
    else:
        st, ov = _call("POST", f"/api/v1/environments/{env}/features/{f['id']}/create-segment-override/", body)
    if st not in (200, 201) and "already" not in json.dumps(ov).lower():
        return {"applied": False, "status": st, "feature": feature, "reason": f"segment override refused: HTTP {st} {str(ov)[:200]}"}
    then = "off" if control is None else str(control)
    inside = served(feature, 100, prefix=f"hypocenter-verify-{k}-{v}", traits={k: v})
    others = [x for x in seg.get("others") or [] if x != v]
    outside = served(feature, 100, prefix=f"hypocenter-verify-not-{k}-{v}", traits={k: others[0]}) if others else None
    bad = {val: n for val, n in (inside.get("served") or {}).items() if val != then}
    kept = sum(n for val, n in ((outside or {}).get("served") or {}).items() if val != then) if outside else None
    over = (f", above {exp.get('name') or 'its experiment'}" if exp else "")
    how = (f"turned {arm or feature} off for {k} = {v} only: segment '{name}' with an override at priority 0 serving "
           f"{then}{over}. Everyone else keeps {arm or 'the flag'}")
    return {"applied": inside.get("ok", False) and not bad, "status": st, "feature": feature, "how": how,
            "served": inside.get("served"), "sample": inside.get("sample"), "still_bad": bad,
            "outside": {"traits": {k: others[0]}, "served": outside.get("served"), "kept": kept} if outside else None,
            "segment": {"id": sg["id"], "name": name, "trait": k, "value": v},
            "config": {"ok": True, "says": f"segment override '{name}' at priority 0{over}"},
            "state": f"off for {k} = {v}"}


# --- the diagnostic split (diagnostic.py): a flag off for a random share of users, to test it -------------------

def _diag_name(feature: str) -> str:
    return f"hypocenter diagnostic: {feature}"[:200]


def split_off(feature: str, share: int, incident_id: str) -> dict:
    """Turn `feature` off for a random `share`% of users: a segment matching that share (Flagsmith's percentage split,
    by identity) and an override at priority 0 serving it off. Then a sample of what users are served: about `share`%
    must get it off, and the rest must still get it (the test needs both halves)."""
    c = cfg()
    if c["read_only"]:
        return {"applied": False, "reason": "read-only: Hypocenter doesn't change flags (FLAGSMITH_READ_ONLY=1)"}
    env = c["environment"]
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={urllib.parse.quote(feature)}")
    f = next((x for x in _rows(feats) if x.get("name") == feature), None) if st == 200 else None
    if not f:
        return {"applied": False, "reason": f"no flag {feature} in Flagsmith"}
    name = _diag_name(feature)
    st, segs = _call("GET", f"/api/v1/projects/{c['project']}/segments/?{urllib.parse.urlencode({'q': name})}")
    sg = next((x for x in _rows(segs) if x.get("name") == name), None) if st == 200 else None
    if not sg:
        st, sg = _call("POST", f"/api/v1/projects/{c['project']}/segments/", {
            "name": name, "project": int(c["project"]) if str(c["project"]).isdigit() else c["project"],
            "description": f"Created by Hypocenter for {incident_id}: a random {share}% of users get {feature} off, to test "
                           f"whether it causes the failures. Removed when the test clears it or the fix lands.",
            "rules": [{"type": "ALL", "conditions": [], "rules": [
                {"type": "ANY", "rules": [], "conditions": [{"property": None, "operator": "PERCENTAGE_SPLIT", "value": str(share)}]}]}]})
        if st not in (200, 201) or not isinstance(sg, dict):
            return {"applied": False, "status": st, "reason": f"couldn't create segment '{name}': HTTP {st} {str(sg)[:200]}"}
    body = {"enabled": False, "feature_segment": {"segment": sg["id"], "priority": 0}, "feature_state_value": _value(None)}
    if _versioned():
        st, ov = _publish_version(f["id"], create=[body])
    else:
        st, ov = _call("POST", f"/api/v1/environments/{env}/features/{f['id']}/create-segment-override/", body)
    if st not in (200, 201) and "already" not in json.dumps(ov).lower():
        return {"applied": False, "status": st, "reason": f"segment override refused: HTTP {st} {str(ov)[:200]}"}
    got = served(feature, 200, prefix=f"hypocenter-diagnostic-{feature}")
    n = got.get("served") or {}
    off = n.get("off", 0)
    total = sum(n.values()) or 1
    ok = bool(got.get("ok")) and 0.25 <= off / total <= 0.75          # both halves there: the test can tell
    return {"applied": ok, "served": n, "sample": got.get("sample"), "segment": {"id": sg["id"], "name": name},
            "how": f"turned {feature} off for a random {share}% of users (segment '{name}', percentage split, override at "
                   f"priority 0): {off} of {total} sampled users now get it off",
            "reason": None if ok else f"{off} of {total} sampled users get it off: the split didn't land as {share}%"}


def split_remove(feature: str, segment: dict | None = None) -> dict:
    """Take the diagnostic split down: delete its segment, and its override with it."""
    c = cfg()
    if c["read_only"]:
        return {"removed": False, "reason": "read-only"}
    sid = (segment or {}).get("id")
    if not sid:
        name = _diag_name(feature)
        st, segs = _call("GET", f"/api/v1/projects/{c['project']}/segments/?{urllib.parse.urlencode({'q': name})}")
        sg = next((x for x in _rows(segs) if x.get("name") == name), None) if st == 200 else None
        sid = sg and sg["id"]
    if not sid:
        return {"removed": False, "reason": "no diagnostic segment"}
    st, _ = _call("DELETE", f"/api/v1/projects/{c['project']}/segments/{sid}/")
    return {"removed": st in (200, 204), "status": st}


# --- the incident loop: verdict, fix, recovery ---------------------------------------------------------------

def guilty_flag(g: Graph, gate: dict) -> dict | None:
    """The flag a confirmed verdict blames, with the experiment arm Flagsmith says hurts its users."""
    if gate.get("verdict") != "confirmed":
        return None
    lead = next((s for s in gate.get("sweep") or [] if s["status"] == "leader"), None)
    g9 = next((c for c in gate.get("checks") or [] if c["id"] == "G9"), None)
    if not lead or not lead.get("change") or not g9 or not g9["passed"]:
        return None
    row = g.read("MATCH (c:Change {id: $id, kind: 'flag'}) RETURN c.key AS key", {"id": lead["change"]})
    if not row or not row[0]["key"]:
        return None
    worse = [v for v in experiment_verdicts(g, lead["service"], row[0]["key"]) if v["verdict"] == "worse"]
    if not worse:
        return None
    return {"change": lead["change"], "service": lead["service"], "key": row[0]["key"], "arm": worse[0]["arm"],
            "evidence": g9["detail"], "headline": gate.get("headline", "")}


def after_verdict(tenant: str, incident_id: str, gate: dict, link_base: str = "") -> dict | None:
    """A confirmed verdict that blames a flag with Flagsmith's experiment behind it is reported where the flag
    lives: Feature Health marks it unhealthy, with the evidence and a link to the case file."""
    if not linked(tenant):
        return None
    g = Graph(tenant)
    hit = guilty_flag(g, gate)
    if not hit:
        return None
    link = f"{link_base.rstrip('/')}/app#{incident_id}" if link_base else None
    title = f"Hypocenter: {hit['key']} ({hit['arm']}) caused {incident_id}"
    last = g.read("""MATCH (h:HealthReport {incident: $id, key: $key}) RETURN h.health AS health ORDER BY h.at DESC LIMIT 1""",
                  {"id": incident_id, "key": hit["key"]})
    if last and last[0]["health"] == "unhealthy":    # a second look at the same incident: Flagsmith already knows
        return {**hit, "reported": False, "reason": "already marked unhealthy for this incident"}
    out = report_health(hit["key"], False, f"{incident_id}: {hit['headline']} {hit['evidence']}", title, link)
    _note_health(g, hit["key"], "unhealthy", title, out.get("reported", False), incident_id)
    return {**hit, **out}


def apply_disable(g: Graph, action_id: str) -> dict | None:
    """An approved disable_flag on a tenant linked to Flagsmith: stop the guilty arm in Flagsmith, check what users
    are served, and report it as the rollout verify_applied reads. None when the flag isn't in Flagsmith (the
    simulated world handles it, as before)."""
    if not linked(g.tenant):
        return None
    a = g.read("""
        MATCH (a:Action {id: $id, kind: 'disable_flag'})-[:TARGETS]->(s)
        OPTIONAL MATCH (a)-[:REVERTS]->(c:Change)
        OPTIONAL MATCH (a)-[:FOR]->(i:Incident)
        RETURN s.name AS service, c.key AS key, a.decided_at AS at, a.segment AS seg, collect(i.id)[0] AS inc""",
               {"id": action_id})
    if not a or not a[0]["key"]:
        return None
    svc, key = a[0]["service"], a[0]["key"]
    seg = json.loads(a[0]["seg"]) if a[0]["seg"] else None
    widened = None
    if seg and incident_dimensions(g, a[0]["inc"]).get(seg["trait"]) != seg["value"]:
        # approved after more alerts came in: the segment-only fix no longer covers the incident
        widened = f"widened to everyone at approval: not every alert is for {seg['trait']} = {seg['value']} any more"
        g.write("MATCH (a:Action {id: $id}) SET a.segment = NULL, a.widened = $w", {"id": action_id, "w": widened})
        seg = None
    worse = [v for v in experiment_verdicts(g, svc, key) if v["verdict"] == "worse"]
    before = snapshot(key)       # the way back: an undo puts exactly this back
    if before:
        g.write("MATCH (a:Action {id: $id}) SET a.before = $b", {"id": action_id, "b": json.dumps(before, default=str)})
    if cfg()["read_only"]:
        res = manual_fix(key, worse[0]["arm"] if worse else None, seg)
        p = plan(before, worse[0]["arm"] if worse else None, seg, a[0]["inc"])
        if p and p.get("cli"):
            res["cli"] = p["cli"]
        g.write("MATCH (a:Action {id: $id}) SET a.flagsmith = $r, a.verification = $how",
                {"id": action_id, "r": json.dumps(res, default=str), "how": res["how"]})
        return res
    if seg:
        res = disable_for_segment(key, worse[0]["arm"] if worse else None, seg, a[0]["inc"] or action_id)
    else:
        res = disable_flag(key, worse[0]["arm"] if worse else None)
    if widened:
        res["widened"] = widened
    if res.get("reason", "").startswith("no flag"):
        return None
    if res.get("applied"):
        report_rollout(g, svc, key, res.get("state") if seg else "off", a[0]["at"] or int(time.time()))
        try:                    # a diagnostic split kept in place until the fix: the fix covers everyone now
            res["diagnostic_removed"] = split_remove(key).get("removed")
        except Exception:       # noqa: BLE001
            pass
    g.write("MATCH (a:Action {id: $id}) SET a.flagsmith = $r", {"id": action_id, "r": json.dumps(res, default=str)})
    return res



# --- before a fix: what it will change, the state it was proposed on, and the way back ---------------------------

def snapshot(feature: str) -> dict | None:
    """The flag's state in Flagsmith that a fix changes: the experiment serving it (its status and whole rollout) or,
    with none, the flag's own environment-wide setting. Its fingerprint is what an approval is checked against: a
    person approves the change they saw, on the state they saw."""
    c = cfg()
    if not (c["url"] and c["environment"]):
        return None
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={feature}")
    f = next((x for x in _rows(feats) if x.get("name") == feature), None) if st == 200 else None
    if not f:
        return None
    out = {"feature": feature, "feature_id": f["id"], "experiment": None, "flag": None}
    exp = _experiment_on(f["id"])
    if exp:
        roll = exp.get("experiment_rollout") or {}
        options = (_feature(f["id"]) or {}).get("mv") or {}
        out["experiment"] = {
            "id": exp["id"], "status": exp.get("status"), "enabled": roll.get("enabled", True),
            "rollout_percentage": roll.get("rollout_percentage", 100), "feature_state_value": roll.get("feature_state_value"),
            "split": [{"option": m["multivariate_feature_option"], "pct": m["percentage_allocation"],
                       "key": str((options.get(m["multivariate_feature_option"]) or {}).get("key")
                                  or (options.get(m["multivariate_feature_option"]) or {}).get("string_value")
                                  or m["multivariate_feature_option"])}
                      for m in roll.get("multivariate_feature_state_values") or []]}
    else:
        st, states = _call("GET", f"/api/v1/environments/{c['environment']}/featurestates/?feature={f['id']}")
        row = next((x for x in _rows(states) if x.get("identity") is None and x.get("feature_segment") is None), None) \
            if st == 200 else None
        if row:
            v = row.get("feature_state_value")
            out["flag"] = {"enabled": bool(row.get("enabled")), "value": v.get("value") if isinstance(v, dict) else v}
    out["fingerprint"] = hashlib.sha1(json.dumps({k: out[k] for k in ("experiment", "flag")}, sort_keys=True,
                                                 default=str).encode()).hexdigest()[:12]
    out["taken_at"] = int(time.time())
    return out


def _split_text(split: list[dict]) -> str:
    return ", ".join(f"{s['key']} for {s['pct']:g}%" for s in split) or "no variant"


def describe(snap: dict | None) -> str:
    if not snap:
        return "not in Flagsmith"
    e, f = snap.get("experiment"), snap.get("flag")
    if e:
        return f"experiment {e['id']} {e['status']}, serving {_split_text(e['split'])}"
    if f:
        return f"{'on' if f['enabled'] else 'off'}" + (f" ({f['value']})" if f.get("value") not in (None, "") else "") + ", no experiment"
    return "no environment-wide setting"


def plan(snap: dict | None, arm: str | None = None, seg: dict | None = None, incident: str | None = None) -> dict | None:
    """The exact change the fix makes in Flagsmith, and the exact undo, from the state it was proposed on."""
    if not snap:
        return None
    key, e, f = snap["feature"], snap.get("experiment"), snap.get("flag")
    if seg:
        change = [f"add a segment override on {key} for {seg['trait']} = {seg['value']}: those users get "
                  + (f"control instead of {arm}" if arm else "the flag off")]
        undo = [f"remove that segment override (by hand in Flagsmith for now: Hypocenter doesn't undo segment fixes yet)"]
    elif e:
        guilty = [s for s in e["split"] if arm is None or arm == s["key"]]
        change = ([f"pause experiment {e['id']} (its results stay as evidence)"] if e["status"] == "running" else []) + \
            [f"set {s['key']} from {s['pct']:g}% to 0% in experiment {e['id']}'s rollout: everyone gets control" for s in guilty]
        undo = [f"set {s['key']} back to {s['pct']:g}% in experiment {e['id']}'s rollout" for s in guilty] + \
            ([f"start experiment {e['id']} again"] if e["status"] == "running" else [])
    elif f:
        change = [f"turn {key} off for everyone (it is {'on' if f['enabled'] else 'off'} now)"]
        undo = [f"turn {key} back on" if f["enabled"] else f"leave {key} off (it was already off)"]
    else:
        return None
    return {"change": change, "undo": undo, "on": describe(snap), "fingerprint": snap["fingerprint"],
            "cli": cli(snap, arm, seg, incident)}



# --- the same change with the Flagsmith CLI (v2) ----------------------------------------------------------------------
# Checked with flagsmith 2.0.0 on 27 Nov 2026: `flag disable` and `flag enable` on Flagsmith cloud's versioned
# environment, and the experiment's pause, rollout and start through `flagsmith api` on self-hosted 2.293.0 (the CLI
# has no experiment command), each round-tripped back to where it started.

def _host_url(url: str) -> str:
    """Hypocenter's Flagsmith URL as a person's shell reaches it (inside Docker it may be flagsmith.internal)."""
    return re.sub(r"//(flagsmith\.internal|host\.docker\.internal)(?=[:/]|$)", "//localhost", url or "")


def cli_setup() -> list[str]:
    """Point the CLI at this Flagsmith with no key written out: connect.env (the demo: flagsmith/link.env) holds the
    key, project and environment, which the CLI reads as FLAGSMITH_API_KEY, FLAGSMITH_PROJECT and FLAGSMITH_ENVIRONMENT.
    Away from api.flagsmith.com it ignores FLAGSMITH_API_KEY and wants FLAGSMITH_API_KEY_<host>_<port>."""
    lines = ["set -a; . ./connect.env; set +a    # your key, project and environment (the demo: flagsmith/link.env)"]
    url = _host_url(cfg()["url"])
    host = urllib.parse.urlparse(url).netloc
    if host and host != "api.flagsmith.com":
        var = "FLAGSMITH_API_KEY_" + re.sub(r"[^A-Za-z0-9]", "_", host)
        lines.append(f'export FLAGSMITH_API_URL={url} {var}="$FLAGSMITH_API_KEY"; unset FLAGSMITH_API_KEY')
    return lines


def cli(snap: dict | None, arm: str | None = None, seg: dict | None = None, incident: str | None = None) -> dict | None:
    """The fix and its undo as Flagsmith CLI commands, from the same snapshot as the plan."""
    if not snap:
        return None
    import shlex
    key, e, f = snap["feature"], snap.get("experiment"), snap.get("flag")
    if seg:
        name = f"hypocenter {incident or '<incident>'}: {seg['trait']} = {seg['value']}"[:200]
        change = []                      # the segment and its override are made through the API
        undo = [f"flagsmith flag delete {key} --segment {shlex.quote(name)} --yes --no-input"]
    elif e:
        x = f"api/v1/environments/$FLAGSMITH_ENVIRONMENT/experiments/{e['id']}"
        guilty = {s["option"] for s in e["split"] if arm is None or arm == s["key"]}

        def rollout(back: bool) -> str:
            body = {"enabled": e["enabled"], "rollout_percentage": e["rollout_percentage"],
                    "feature_state_value": e["feature_state_value"],
                    "multivariate_feature_state_values": [{"multivariate_feature_option": s["option"],
                                                           "percentage_allocation": s["pct"] if back or s["option"] not in guilty else 0}
                                                          for s in e["split"]]}
            return f"echo {shlex.quote(json.dumps(body, separators=(',', ':')))} | flagsmith api {x}/rollout/ -X PATCH --input - --no-input"

        change = ([f"flagsmith api {x}/pause/ -X POST --no-input"] if e["status"] == "running" else []) + [rollout(False)]
        undo = [rollout(True)] + ([f"flagsmith api {x}/start/ -X POST --no-input"] if e["status"] == "running" else [])
    elif f:
        change = [f"flagsmith flag disable {key} --yes --no-input"]
        undo = [f"flagsmith flag enable {key} --yes --no-input"] if f["enabled"] else []
    else:
        return None
    return {"setup": cli_setup(), "change": change, "undo": undo}


def _fix_target(g: Graph, action_id: str) -> dict | None:
    rows = g.read("""MATCH (a:Action {id: $id})-[:TARGETS]->(s) OPTIONAL MATCH (a)-[:REVERTS]->(c:Change)
                     OPTIONAL MATCH (a)-[:FOR]->(i:Incident)
                     RETURN a.kind AS kind, s.name AS service, c.key AS key, a.segment AS seg, a.snapshot AS snap,
                            a.before AS before, a.status AS status, a.restores AS restores, collect(i.id)[0] AS incident""",
                  {"id": action_id})
    return rows[0] if rows else None


def prepare_fix(g: Graph, action_id: str) -> dict | None:
    """When a flag fix is proposed on a linked tenant: the snapshot it is proposed on, and its exact change and undo."""
    t = _fix_target(g, action_id)
    if not t or t["kind"] != "disable_flag" or not t["key"] or not linked(g.tenant):
        return None
    snap = snapshot(t["key"])
    worse = [v for v in experiment_verdicts(g, t["service"], t["key"]) if v["verdict"] == "worse"]
    p = plan(snap, worse[0]["arm"] if worse else None, json.loads(t["seg"]) if t["seg"] else None, t["incident"])
    g.write("MATCH (a:Action {id: $id}) SET a.snapshot = $s, a.plan = $p",
            {"id": action_id, "s": json.dumps(snap, default=str) if snap else None, "p": json.dumps(p) if p else None})
    return p


def drift(g: Graph, action_id: str) -> str | None:
    """At approval: has the flag changed in Flagsmith since the fix was proposed? Then the person approved a change
    to a state that is no longer there; it is refused and the plan is redone on what is there now."""
    t = _fix_target(g, action_id)
    if not t or not t["snap"] or not linked(g.tenant):
        return None
    was, now = json.loads(t["snap"]), snapshot(t["key"])
    if now is None or now["fingerprint"] == was["fingerprint"]:
        return None
    prepare_fix(g, action_id)
    return f"{t['key']} changed in Flagsmith since this fix was proposed: it was {describe(was)}, now {describe(now)}"


def propose_undo(g: Graph, action_id: str, who: str = "") -> dict:
    """Undo an executed flag fix: a restore action that puts the flag back exactly as it was before the fix. It waits
    for a person's approval like any fix."""
    t = _fix_target(g, action_id)
    if not t or t["kind"] != "disable_flag":
        raise KeyError(f"{action_id} isn't a flag fix")
    if t["status"] != "executed" or not t["before"]:
        raise ValueError(f"{action_id} hasn't changed Flagsmith, so there is nothing to undo")
    before = json.loads(t["before"])
    if t["seg"]:
        raise ValueError("a fix for one segment is undone by removing its segment override in Flagsmith (not automated yet)")
    if g.read("MATCH (r:Action {restores: $id}) WHERE r.status IN ['proposed', 'executed'] RETURN r.id AS id", {"id": action_id}):
        raise ValueError(f"{action_id} already has an undo")
    done = plan(before)
    rid = "ACT-" + hashlib.sha1(f"undo-{action_id}".encode()).hexdigest()[:8].upper()
    inc = g.read("MATCH (:Action {id: $id})-[:FOR]->(i:Incident) RETURN i.id AS id", {"id": action_id})[0]["id"]
    p = {"change": done["undo"], "undo": done["change"], "on": describe(before), "fingerprint": before["fingerprint"],
         "cli": {**done["cli"], "change": done["cli"]["undo"], "undo": done["cli"]["change"]} if done.get("cli") else None}
    g.write("""MATCH (a:Action {id: $id})-[:FOR]->(i:Incident), (a)-[:TARGETS]->(s)
               CREATE (r:Action {id: $rid, kind: 'restore_flag', status: 'proposed', at: $at, restores: $id,
                                 summary: $summary, reason: $reason, snapshot: a.before, plan: $plan, change_id: a.change_id})
               CREATE (r)-[:FOR]->(i), (r)-[:TARGETS]->(s)""",
            {"id": action_id, "rid": rid, "at": int(time.time()), "plan": json.dumps(p),
             "summary": f"Undo {action_id}: put {t['key']} back as it was ({describe(before)})",
             "reason": f"asked by {who}" if who else "asked from the incident room"})
    return {"id": rid, "kind": "restore_flag", "status": "proposed", "restores": action_id, "incident": inc, "plan": p}


def apply_restore(g: Graph, action_id: str) -> dict:
    """An approved undo: the experiment's split put back (and started again if it was running), or the flag turned
    back on. Then what users are served, as after a fix."""
    r = g.read("""MATCH (r:Action {id: $id, kind: 'restore_flag'})-[:TARGETS]->(s) OPTIONAL MATCH (r)-[:REVERTS]->(c:Change)
                  RETURN r.snapshot AS snap, r.restores AS fix, s.name AS service""", {"id": action_id})
    if not r or not r[0]["snap"]:
        return {"applied": False, "reason": "no snapshot to restore"}
    snap, fix = json.loads(r[0]["snap"]), r[0]["fix"]
    if not linked(g.tenant):
        return {"applied": False, "reason": "tenant not linked to Flagsmith"}
    c = cfg()
    e, f = snap.get("experiment"), snap.get("flag")
    if c["read_only"]:
        res = {"applied": False, "read_only": True, "how": "read-only: in Flagsmith, " + "; ".join(plan(snap)["undo"])}
    elif e:
        base = f"/api/v1/environments/{c['environment']}/experiments/{e['id']}"
        st, _ = _call("PATCH", base + "/rollout/", {"enabled": e["enabled"], "rollout_percentage": e["rollout_percentage"],
                                                   "feature_state_value": e["feature_state_value"],
                                                   "multivariate_feature_state_values": [
                                                       {"multivariate_feature_option": s["option"], "percentage_allocation": s["pct"]}
                                                       for s in e["split"]]})
        if st == 200 and e["status"] == "running":
            _call("POST", base + "/start/")
        res = {"applied": st == 200, "status": st,
               "how": f"put experiment {e['id']}'s split back ({_split_text(e['split'])})"
                      + (" and started it again" if e["status"] == "running" else "")}
    elif f and f["enabled"]:
        st, states = _call("GET", f"/api/v1/environments/{c['environment']}/featurestates/?feature={snap['feature_id']}")
        row = next((x for x in _rows(states) if x.get("identity") is None and x.get("feature_segment") is None), None)
        if not row:
            return {"applied": False, "reason": "no environment-wide state for the flag"}
        if _versioned():
            on = {**_off(row), "enabled": True}
            st, _ = _publish_version(snap["feature_id"], update=[on])
            st = 200 if st == 201 else st
        else:
            st, _ = _call("PATCH", f"/api/v1/environments/{c['environment']}/featurestates/{row['id']}/", {"enabled": True})
        res = {"applied": st == 200, "status": st, "how": f"turned {snap['feature']} back on"}
    else:
        res = {"applied": True, "how": f"nothing to put back: {snap['feature']} was already off"}
    if res.get("applied"):
        now = served(snap["feature"])
        res |= {"served": now.get("served"), "sample": now.get("sample")}
    g.write("""MATCH (r:Action {id: $id}) SET r.flagsmith = $res, r.applied = $state, r.applied_detail = $how,
                   r.verification = 'the flag is as it was before ' + $fix
               WITH r MATCH (a:Action {id: $fix}) SET a.undone_by = $id""",
            {"id": action_id, "res": json.dumps(res, default=str), "fix": fix, "how": res.get("how", ""),
             "state": "APPLIED" if res.get("applied") else "NOT_APPLIED"})
    return res


def after_recovery(g: Graph, verification: dict) -> dict | None:
    """Monitoring says the fix worked: tell Flagsmith the flag is healthy again (and Slack, when a webhook is set)."""
    if not linked(g.tenant) or verification.get("verified") is not True:
        return None
    from . import notify
    try:
        notify.on_outcome(g, verification.get("action"), "verified")
    except Exception:       # noqa: BLE001 - a message must never touch the recovery
        pass
    a = g.read("""MATCH (a:Action {id: $id, kind: 'disable_flag'}) OPTIONAL MATCH (a)-[:REVERTS]->(c:Change)
                  RETURN c.key AS key, a.applied AS applied, a.segment AS seg""", {"id": verification.get("action")})
    if not a or not a[0]["key"]:
        return None
    if a[0]["applied"] != "APPLIED":
        return {"reported": False, "reason": f"the fix never landed in Flagsmith ({a[0]['applied']}): not marking it healthy"}
    out = report_health(a[0]["key"], True, f"Fix {verification['action']} verified: the alerts cleared after "
                                           f"the flag's guilty variant was stopped.", "Hypocenter: recovered")
    inc = g.read("MATCH (:Action {id: $id})-[:FOR]->(i:Incident) RETURN i.id AS id LIMIT 1", {"id": verification.get("action")})
    _note_health(g, a[0]["key"], "healthy", "Hypocenter: recovered", out.get("reported", False), inc[0]["id"] if inc else None)
    seg = json.loads(a[0]["seg"]) if a[0]["seg"] else None
    if inc:
        from . import cleanup, tools
        svc = g.read("MATCH (:Action {id: $id})-[:TARGETS]->(s:Service) RETURN s.name AS s", {"id": verification["action"]})[0]["s"]
        worse = [v for v in experiment_verdicts(g, svc, a[0]["key"]) if v["verdict"] == "worse" and v.get("source") != "diagnostic"]
        if seg:
            # fixed for one segment: the variant still serves everyone else, so its code stays
            out["cleanup"] = {"created": False, "reason": f"the variant still serves everyone outside {seg['trait']} = "
                                                          f"{seg['value']}: its code stays until the bug is fixed"}
        else:
            # the variant is proved broken and turned off: propose deleting its code (Piranha-style), for the owner
            try:
                own = tools.who_owns(g, svc) or {}
                out["cleanup"] = cleanup.propose(g, inc[0]["id"], svc, a[0]["key"], worse[0]["arm"] if worse else None,
                                                 own.get("team") if isinstance(own, dict) else None)
            except Exception as e:      # noqa: BLE001 - a cleanup proposal must never undo a verified recovery
                out["cleanup"] = {"created": False, "reason": f"{type(e).__name__}: {e}"[:200]}
        try:
            v = worse[0] if worse else None
            fix = json.loads(g.read("MATCH (a:Action {id: $id}) RETURN a.flagsmith AS f", {"id": verification["action"]})[0]["f"] or "{}")
            text = (f"{a[0]['key']}{' ' + v['arm'] if v else ''} caused {inc[0]['id']} on {svc}"
                    + (f": its users failed {v['arm_rate']:.1%} vs {v['control_rate']:.1%} without it on {v['metric']}" if v else "")
                    + f". Fixed: {fix.get('how') or 'turned off'}, verified by monitoring."
                    + (f" Cleanup proposed: {out['cleanup'].get('id')}." if (out.get('cleanup') or {}).get("id") else "")
                    + " (Hypocenter)")
            out["remembered"] = remember_incident(g, inc[0]["id"], a[0]["key"], text)
        except Exception as e:      # noqa: BLE001
            out["remembered"] = {"remembered": False, "reason": f"{type(e).__name__}: {e}"[:200]}
    return out


# --- out: a guarded rollout -------------------------------------------------------------------------------------

MAX_CANARY_PCT = 50       # a guarded rollout starts small; going further is a decision the guardrail informs
HISTORY_MAX_PCT = 5       # ...and a flag that has caused an incident before starts at this or less
INCIDENT_TAG = "incident "
INCIDENT_COLOR = "#e5484d"


# --- flags that remember their incidents ---------------------------------------------------------------------------

def remember_incident(g: Graph, incident_id: str, key: str, text: str) -> dict:
    """Write the incident into the flag, in Flagsmith: a red tag `INC-501 · 22 Nov` whose description says what
    happened and how it was fixed. Whoever opens the flag in Flagsmith's dashboard sees it, and guarded_rollout reads it
    back before the next rollout. Once per incident and flag."""
    if cfg()["read_only"]:
        return {"remembered": False, "reason": "read-only: Hypocenter doesn't write to Flagsmith"}
    c = cfg()
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={key}")
    f = next((x for x in _rows(feats) if x.get("name") == key), None) if st == 200 else None
    if not f:
        return {"remembered": False, "reason": f"no flag {key} in Flagsmith"}
    label = f"{incident_id} · {time.strftime('%d %b')}"       # short: Flagsmith's list truncates long tags
    _, tags = _all(f"/api/v1/projects/{c['project']}/tags/")
    tag = next((t for t in tags if t.get("label") == label), None)
    if tag is None:
        st, tag = _call("POST", f"/api/v1/projects/{c['project']}/tags/",
                        {"label": label, "color": INCIDENT_COLOR, "description": text[:500]})
        if st not in (200, 201):
            return {"remembered": False, "reason": f"Flagsmith refused the tag: HTTP {st}"}
    elif (tag.get("description") or "") != text[:500]:
        # the same label is the same incident looked at again (or, in a demo reset, its id reused): the latest story
        _call("PATCH", f"/api/v1/projects/{c['project']}/tags/{tag['id']}/", {"description": text[:500]})
    have = [t if isinstance(t, int) else t.get("id") for t in f.get("tags") or []]
    if tag["id"] not in have:
        st, _ = _call("PATCH", f"/api/v1/projects/{c['project']}/features/{f['id']}/", {"tags": have + [tag["id"]]})
        if st != 200:
            return {"remembered": False, "reason": f"Flagsmith refused to tag {key}: HTTP {st}"}
    return {"remembered": True, "flag": key, "tag": label, "text": text[:500]}


def flag_history(key: str) -> list[dict]:
    """The incidents a flag has caused, as Flagsmith remembers them (its `incident ...` tags), oldest first."""
    c = cfg()
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={key}")
    f = next((x for x in _rows(feats) if x.get("name") == key), None) if st == 200 else None
    ids = {t if isinstance(t, int) else t.get("id") for t in (f or {}).get("tags") or []}
    if not ids:
        return []
    _, tags = _all(f"/api/v1/projects/{c['project']}/tags/")
    return [{"tag": t["label"], "what": t.get("description") or ""} for t in sorted(tags, key=lambda t: t["id"])
            if t["id"] in ids and (re.match(r"^[A-Z]+-\d+ · \d{2} \w{3}$", str(t.get("label", "")))
                                   or str(t.get("label", "")).startswith(INCIDENT_TAG))]


def _metric(name: str) -> dict | None:
    st, mets = _call("GET", f"/api/v1/environments/{cfg()['environment']}/experiment-metrics/")
    return next((m for m in _rows(mets) if m.get("name") == name), None) if st == 200 else None


def guarded_rollout(tenant: str, flag: str, percent: float, metric: str = "checkout_error", variant: str | None = None,
                    hypothesis: str | None = None, override_hold: bool = False, who: str | None = None) -> dict:
    """Roll out a flag's variant to `percent` of users as a guarded experiment, so the watchdog can stop a bad one
    while it is still small:

      1. preflight the flag's service (what's downstream, open incidents there, past incidents, who's on call):
         a "hold" refuses unless override_hold;
      2. refuse what would make the guardrail meaningless or unsafe: an experiment already live on the flag (one per
         flag), a variant stranded by a completed experiment, a metric that isn't lower-is-better, no variant;
      3. create the Flagsmith experiment (control for everyone else, the variant at `percent`) with `metric` as a
         guardrail (expected not to increase), and start it.

    The watchdog takes it from there. This changes what users are served, so MCP clients mark it as a change and ask."""
    from . import preflight as pf
    if not linked(tenant):
        return {"started": False, "reason": "tenant not linked to Flagsmith"}
    if cfg()["read_only"]:
        return {"started": False, "reason": "read-only: Hypocenter doesn't start rollouts (FLAGSMITH_READ_ONLY=1)"}
    if not 0 < percent <= MAX_CANARY_PCT:
        return {"started": False, "reason": f"percent must be above 0 and at most {MAX_CANARY_PCT}: a guarded rollout starts small"}
    c, env = cfg(), cfg()["environment"]
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={flag}")
    f = next((x for x in _rows(feats) if x.get("name") == flag), None) if st == 200 else None
    if not f:
        return {"started": False, "reason": f"no flag {flag} in Flagsmith"}
    svc = service_of(flag, f.get("description"), c["services"])
    if not svc:
        return {"started": False, "reason": f"no service mapped for {flag} (FLAGSMITH_SERVICES or 'service: <name>' in its description)"}
    feature = _feature(f["id"]) or {}
    options = feature.get("mv") or {}
    opt = next((o for o in options.values() if variant in (None, o.get("key"), o.get("string_value"))), None)
    if not opt:
        return {"started": False, "reason": f"{flag} has no variant {variant or ''} to roll out".replace("  ", " ")}
    if not opt.get("key"):
        return {"started": False, "reason": f"{flag}'s variant {opt.get('string_value') or opt.get('id')} has no key: Flagsmith "
                                            f"records no exposures for a variant without one, so the experiment would show "
                                            f"control only and the guardrail could never see it fail. Give the variant a key "
                                            f"in Flagsmith first"}
    history = flag_history(flag)
    if history and percent > HISTORY_MAX_PCT and not override_hold:
        return {"started": False, "history": history,
                "reason": f"{flag} has caused {len(history)} incident{'s' if len(history) > 1 else ''} before "
                          f"({'; '.join(h['tag'] for h in history)}): start at {HISTORY_MAX_PCT}% or less, or a person overrides"}
    live = _experiment_on(f["id"])
    if live:
        why = ("is completed but still serves a variant (Flagsmith keeps a completed experiment's rollout live): "
               "fix that first" if live.get("status") == "completed" else f"is {live.get('status')}: one experiment per flag")
        return {"started": False, "reason": f"experiment {live['id']} on {flag} {why}", "experiment": live["id"]}
    m = _metric(metric)
    if not m:
        return {"started": False, "reason": f"no metric {metric} in this environment"}
    if m.get("direction") != "down":
        return {"started": False, "reason": f"{metric} isn't lower-is-better, so it can't be a guardrail"}
    check = pf.preflight(Graph(tenant), svc, "flag", f"{flag}: {opt.get('key')} for {percent:g}%", live_only=True, flag=flag)
    if check["decision"] == "hold" and not override_hold:
        return {"started": False, "reason": f"preflight says hold: {check['headline']}", "preflight": _brief(check)}
    st, s = _call("GET", f"/api/v1/environments/{env}/featurestates/?feature={f['id']}")
    row = next((x for x in _rows(s) if x.get("identity") is None and x.get("feature_segment") is None), {}) if st == 200 else {}
    control = row.get("feature_state_value") if row.get("feature_state_value") not in (None, "") else f.get("initial_value")
    name = f"{flag} {opt.get('key')} at {percent:g}% (guarded by Hypocenter, {time.strftime('%H:%M')})"
    st, exp = _call("POST", f"/api/v1/environments/{env}/experiments/", {
        "feature": f["id"], "name": name[:200],
        "hypothesis": hypothesis or f"{flag} {opt.get('key')} does not increase {metric}.",
        "metrics": [{"metric": str(m["id"]), "expected_direction": "not_increase"}],
        "experiment_rollout": {"enabled": True, "rollout_percentage": 100,
                               "feature_state_value": {"type": "string", "value": str(control)},
                               "multivariate_feature_state_values": [{"multivariate_feature_option": opt["id"],
                                                                      "percentage_allocation": percent}]}})
    if st != 201:
        return {"started": False, "reason": f"Flagsmith refused the experiment: HTTP {st} {str(exp)[:200]}"}
    st, started = _call("POST", f"/api/v1/environments/{env}/experiments/{exp['id']}/start/")
    if st != 200:
        return {"started": False, "reason": f"Flagsmith refused to start experiment {exp['id']}: HTTP {st}", "experiment": exp["id"]}
    # Flagsmith won't say who started it (no webhook on start): Hypocenter knows, it was asked
    note_experiment_author(Graph(tenant), int(exp["id"]), (who or "a person, through Hypocenter's guarded_rollout")[:120],
                           _ts(started.get("started_at")) or int(time.time()), flag, "guarded_rollout")
    return {"started": True, "experiment": exp["id"], "flag": flag, "service": svc, "variant": opt.get("key"), "history": history,
            "percent": percent, "control": control, "guardrail": metric, "started_at": started.get("started_at"),
            "preflight": _brief(check),
            "watchdog": "first look after about 45 s of traffic, then every 5 minutes (Flagsmith's refresh limit); "
                        "a losing variant raises a FlagsmithGuardrail alert and a fix a person approves"}


RAMP = (5, 20, 50)      # the guided ramp: each step needs a clean guardrail on fresh numbers and a person's yes


def _arm_share(exp: dict, options: dict, variant: str | None) -> tuple[dict | None, float]:
    roll = exp.get("experiment_rollout") or {}
    for m in roll.get("multivariate_feature_state_values") or []:
        o = options.get(m["multivariate_feature_option"]) or {}
        if variant in (None, o.get("key"), o.get("string_value")):
            return o, float(m.get("percentage_allocation") or 0)
    return None, 0.0


def ramp_status(tenant: str, flag: str, variant: str | None = None) -> dict:
    """Is a guarded rollout ready for its next step (5% → 20% → 50%)? Only when the experiment is running, Flagsmith's
    guardrail verdict on fresh numbers (newer than the last step) says the variant's users don't fail more, with at
    least 50 users in each arm, and nothing live is failing on the flag's service. Above 50% it's a person's call in
    Flagsmith: complete the experiment."""
    from . import preflight as pf
    if not linked(tenant):
        return {"ready": False, "why": ["tenant not linked to Flagsmith"]}
    c = cfg()
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={flag}")
    f = next((x for x in _rows(feats) if x.get("name") == flag), None) if st == 200 else None
    if not f:
        return {"ready": False, "why": [f"no flag {flag} in Flagsmith"]}
    exp = _experiment_on(f["id"])
    if not exp or exp.get("status") != "running":
        return {"ready": False, "why": [f"no running experiment on {flag}" + (f" ({exp.get('status')})" if exp else "")]}
    svc = service_of(flag, f.get("description"), c["services"])
    opt, now_pct = _arm_share(exp, (_feature(f["id"]) or {}).get("mv") or {}, variant)
    arm = (opt or {}).get("key") or (opt or {}).get("string_value")
    nxt = next((r for r in RAMP if r > now_pct), None)
    out = {"ready": False, "flag": flag, "service": svc, "experiment": exp["id"], "variant": arm, "current": now_pct,
           "next": nxt, "why": []}
    if nxt is None:
        out["why"].append(f"{arm} is at {now_pct:g}%: going further is completing the experiment in Flagsmith, a person's call")
        return out
    sync(tenant)                                   # record Flagsmith's latest results on the guardrail
    g = Graph(tenant)
    since = max([_ts(exp.get("started_at"))] + [r["at"] for r in g.read(
        "MATCH (r:Ramp {experiment: $e}) RETURN r.at AS at", {"e": str(exp["id"])})])
    vs = [v for v in experiment_verdicts(g, svc, flag) if v["id"] == str(exp["id"]) and v["arm"] == arm] if svc else []
    v = vs[0] if vs else None
    if not v:
        out["why"].append("Flagsmith has no results on the guardrail yet")
    elif v["verdict"] == "worse":
        out["why"].append(f"the guardrail says {arm}'s users fail more: stop, don't ramp")
    elif v["verdict"] == "leaning_worse":
        out["why"].append(f"the guardrail leans against {arm} (chance it beats control {v['chance_to_win']:.1%}), and its "
                          f"95% interval still spans zero: not proven either way, so not a step up")
    elif v["verdict"] == "broken_split":
        out["why"].append(f"users weren't split as the experiment says (sample ratio check p {v['srm_p']:.2g}): "
                          f"its numbers can't be trusted, so they can't say the step is safe")
    elif v["verdict"] == "not_enough_data" or (v["arm_n"] or 0) < MIN_PER_ARM:
        out["why"].append(f"too few users on {arm} yet ({v['arm_n']}; Flagsmith needs {MIN_PER_ARM} per arm)")
    elif (v["as_of"] or 0) <= since:
        out["why"].append("no results newer than the last step yet (Flagsmith refreshes an experiment at most every 5 minutes)")
    check = pf.preflight(g, svc, "flag", f"{flag}: {arm} to {nxt}%", live_only=True, flag=flag) if svc else None
    if check and check["decision"] == "hold":
        out["why"].append(f"preflight says hold: {check['headline']}")
    out["guardrail"] = {k: v[k] for k in ("verdict", "arm_rate", "control_rate", "arm_n", "control_n", "chance_to_win",
                                          "metric", "as_of")} if v else None
    out["ready"] = not out["why"]
    return out


def ramp_rollout(tenant: str, flag: str, percent: float | None = None, variant: str | None = None) -> dict:
    """Take a guarded rollout one step up (5% → 20% → 50%), only when ramp_status says it's ready and only to the
    next step. Changes what users are served: MCP clients mark it as a change and ask the person first."""
    if cfg()["read_only"]:
        return {"ramped": False, "reason": "read-only: Hypocenter doesn't change rollouts (FLAGSMITH_READ_ONLY=1)"}
    s = ramp_status(tenant, flag, variant)
    if not s.get("ready"):
        return {"ramped": False, "reason": "; ".join(s.get("why") or ["not ready"]), "status": s}
    if percent is not None and float(percent) != float(s["next"]):
        return {"ramped": False, "reason": f"the next step is {s['next']}%, not {percent:g}%: one step at a time", "status": s}
    env = cfg()["environment"]
    exp = _experiment(s["experiment"]) or {}
    roll = exp.get("experiment_rollout") or {}
    options = (_feature(_fid(exp["feature"])) or {}).get("mv") or {}
    mvs = []
    for m in roll.get("multivariate_feature_state_values") or []:
        o = options.get(m["multivariate_feature_option"]) or {}
        mine = s["variant"] in (o.get("key"), o.get("string_value"))
        mvs.append({"multivariate_feature_option": m["multivariate_feature_option"],
                    "percentage_allocation": s["next"] if mine else m["percentage_allocation"]})
    # PATCH .../rollout/ needs the whole rollout: partial bodies are refused (400).
    st, r = _call("PATCH", f"/api/v1/environments/{env}/experiments/{s['experiment']}/rollout/",
                  {"enabled": roll.get("enabled", True), "rollout_percentage": roll.get("rollout_percentage", 100),
                   "feature_state_value": roll.get("feature_state_value"), "multivariate_feature_state_values": mvs})
    if st != 200:
        return {"ramped": False, "reason": f"Flagsmith refused the step: HTTP {st} {str(r)[:200]}", "status": s}
    now = int(time.time())
    Graph(tenant).write("CREATE (:Ramp {experiment: $e, flag: $f, variant: $v, from: $a, to: $b, at: $t})",
                        {"e": str(s["experiment"]), "f": flag, "v": s["variant"], "a": s["current"], "b": s["next"], "t": now})
    seen = served(flag, sample=100, prefix="hypocenter-ramp")
    return {"ramped": True, "flag": flag, "variant": s["variant"], "from": s["current"], "to": s["next"],
            "served": seen.get("served"), "guardrail": s.get("guardrail"),
            "next": next((r for r in RAMP if r > s["next"]), None)}


def _brief(check: dict) -> dict:
    return {"decision": check["decision"], "headline": check["headline"],
            "reasons": [r["text"] for r in check["reasons"][:4]],
            "downstream_of_users": check["blast"]["internet_exposed"], "services_affected": check["blast"]["affected"],
            "teams_paged": check["blast"]["teams_paged"]}


def rollout_status(tenant: str, flag: str) -> dict:
    """Where a guarded rollout stands: the experiment, what a sample of users is served, Flagsmith's latest verdict on
    the guardrail, and the watchdog's alerts for it."""
    from . import watchdog
    if not linked(tenant):
        return {"linked": False}
    c = cfg()
    st, feats = _call("GET", f"/api/v1/projects/{c['project']}/features/?search={flag}")
    f = next((x for x in _rows(feats) if x.get("name") == flag), None) if st == 200 else None
    if not f:
        return {"linked": True, "flag": flag, "reason": f"no flag {flag} in Flagsmith"}
    exp = _experiment_on(f["id"])
    svc = service_of(flag, f.get("description"), c["services"])
    # the next step first: it records Flagsmith's latest results, which the verdicts below then include
    step = {k: v for k, v in ramp_status(tenant, flag).items() if k in ("ready", "current", "next", "why", "guardrail")} \
        if exp and exp.get("status") == "running" else None
    verdicts = experiment_verdicts(Graph(tenant), svc, flag) if svc else []
    return {"linked": True, "flag": flag, "service": svc,
            "experiment": {k: (exp or {}).get(k) for k in ("id", "name", "status", "started_at")} if exp else None,
            "served": served(flag, sample=100, prefix="hypocenter-status").get("served"),
            "next_step": step,
            "verdicts": [v for v in verdicts if not exp or v["id"] == str(exp["id"])][:4],
            "watchdog": [x for x in watchdog.status["raised"] if x.get("flag") == flag][-3:]}


# --- the case file's Flagsmith card -----------------------------------------------------------------------------

def incident_card(g: Graph, incident_id: str) -> dict:
    """Everything Flagsmith contributed to one incident, from the graph alone (no calls to Flagsmith): each flag
    change among the suspects with its role in the verdict and its experiment's numbers, who caught it first (the
    guardrail watchdog or monitoring), what Feature Health was told, and what users were served after the fix."""
    from . import tools
    c = cfg()
    gate = tools.evidence_gate(g, incident_id)
    role = {r["change"]: r for r in gate.get("sweep") or [] if r.get("change")}
    rows = g.read("""
        MATCH (ch:Change {kind: 'flag'})-[:CHANGED]->(s:Service) WHERE ch.id IN $ids
        RETURN ch.id AS id, ch.key AS key, ch.summary AS summary, ch.at AS at, ch.source AS source, s.name AS service""",
                  {"ids": list(role)})
    flags = []
    for r in sorted(rows, key=lambda r: role[r["id"]]["status"] != "leader"):
        vs = experiment_verdicts(g, r["service"], r["key"])
        meta = g.read("""MATCH (e:Experiment {key: $key, service: $svc}) RETURN e.split AS split, e.status AS status,
                                e.started_at AS started, e.name AS name, e.id AS id ORDER BY e.as_of DESC LIMIT 1""",
                      {"key": r["key"], "svc": r["service"]})
        m = meta[0] if meta else {}
        flags.append({"change": r["id"], "key": r["key"], "service": r["service"], "summary": r["summary"],
                      "from_flagsmith": r["source"] == "flagsmith", "role": role[r["id"]]["status"],
                      "failed": role[r["id"]]["failed"], "experiment": {k: m.get(k) for k in ("id", "name", "split", "status", "started")},
                      "changed_by": who_changed(g, r["id"]), "at": r["at"],
                      "verdicts": [{k: v.get(k) for k in ("arm", "metric", "verdict", "arm_rate", "control_rate", "arm_n",
                                                          "control_n", "lift", "ci_low", "ci_high", "chance_to_win", "source",
                                                          "computed_by")}
                                   for v in vs[:2]]})
    alerts = g.read("""
        MATCH (i:Incident {id: $id})-[:SYMPTOM_ON]->(sym:Service)
        MATCH (a:Alert)-[:FIRED_ON]->(s:Service) WHERE a.at >= i.started - 600 AND a.at <= i.started + 3600
              AND (s = sym OR (sym)-[:CALLS*1..5]->(s))
        RETURN a.id AS id, s.name AS service, a.at AS at, coalesce(a.received_at, a.at) AS received, a.signal AS signal
        ORDER BY received""", {"id": incident_id})
    # Who caught it first is who reached Hypocenter first: a page's start time is when its condition began, about a
    # minute before Alertmanager sends it, so start times would flatter monitoring.
    guard = [a for a in alerts if (a["signal"] or "").startswith("Flagsmith guardrail")]
    pages = [a for a in alerts if not (a["signal"] or "").startswith("Flagsmith guardrail")]
    first = None
    if guard or pages:
        first = {"by": "watchdog" if guard and (not pages or guard[0]["received"] <= pages[0]["received"]) else "monitoring",
                 "watchdog_at": guard[0]["received"] if guard else None,
                 "monitoring_at": pages[0]["received"] if pages else None,
                 "lead_s": (pages[0]["received"] - guard[0]["received"]) if guard and pages else None}
    health = g.read("""MATCH (h:HealthReport {incident: $id}) RETURN h.key AS key, h.health AS health, h.title AS title,
                              h.reported AS reported, h.at AS at ORDER BY h.at""", {"id": incident_id})
    fixes = []
    for a in g.read("""MATCH (a:Action {kind: 'disable_flag'})-[:FOR]->(:Incident {id: $id})
                       RETURN a.id AS id, a.status AS status, a.flagsmith AS fs, a.applied AS applied,
                              a.verified AS verified, a.decided_at AS at""", {"id": incident_id}):
        fs = json.loads(a["fs"]) if a["fs"] else None
        fixes.append({"action": a["id"], "status": a["status"], "applied": a["applied"], "verified": a["verified"],
                      "how": (fs or {}).get("how"), "served": (fs or {}).get("served"), "sample": (fs or {}).get("sample"),
                      "config": (fs or {}).get("config"), "outside": (fs or {}).get("outside"),
                      "segment": (fs or {}).get("segment"),
                      "read_only": bool((fs or {}).get("read_only")), "at": a["at"]})
    dash = None
    if c["dashboard"] and c["project"] and c["environment"]:
        dash = f"{c['dashboard']}/project/{c['project']}/environment/{c['environment']}/features"
    from . import cleanup
    return {"incident": incident_id, "linked": linked(g.tenant), "flags": flags, "caught": first, "health": health,
            "fixes": fixes, "dashboard": dash, "cost": cost(flags, rows, fixes), "cleanup": cleanup.for_incident(g, incident_id)}


def cost(flags: list[dict], changes: list[dict], fixes: list[dict]) -> dict | None:
    """What the guilty flag cost before it was stopped, from its own experiment: how many users got the variant, how
    many of them failed and how many of those failures the variant added, and what it would have been with everyone on
    the variant over the same window (the arm's rate applied to every user in the experiment). Plus rollout → fix."""
    lead = next((f for f in flags if f["role"] == "leader"), None)
    v = next((v for v in (lead or {}).get("verdicts") or [] if v["verdict"] == "worse"), None)
    if not v or not v.get("arm_n") or v.get("arm_rate") is None or v.get("control_rate") is None:
        return None
    arm_n, ctl_n, ar, cr = v["arm_n"], v["control_n"] or 0, v["arm_rate"], v["control_rate"]
    at = next((c["at"] for c in changes if c["id"] == lead["change"]), None)
    fix = min((x["at"] for x in fixes if x["status"] == "executed" and x.get("at")), default=None)
    return {"flag": lead["key"], "arm": v["arm"], "metric": v["metric"], "exposed": arm_n, "users": arm_n + ctl_n,
            "share": round(arm_n / (arm_n + ctl_n), 3) if arm_n + ctl_n else None,
            "failed": round(arm_n * ar), "added": max(0, round(arm_n * (ar - cr))),
            "failed_all": round(arm_n * ar + ctl_n * cr), "if_everyone": round((arm_n + ctl_n) * ar),
            "rollout_to_fix_s": (fix - at) if fix and at else None, "source": v.get("source")}


def wrong_fix_cost(g: Graph, incident_id: str) -> dict | None:
    """What each minute of a wrong fix costs: the guilty variant keeps failing its users at the rate its experiment
    measured. Its failures above control, over the time the experiment had run at Flagsmith's last refresh."""
    card = incident_card(g, incident_id)
    k = card.get("cost")
    lead = next((f for f in card["flags"] if f["role"] == "leader"), None)
    if not k or not lead:
        return None
    row = g.read("""MATCH (e:Experiment {key: $key, service: $svc}) WHERE e.started_at IS NOT NULL
                    RETURN e.started_at AS started, e.as_of AS as_of ORDER BY e.as_of DESC LIMIT 1""",
                 {"key": lead["key"], "svc": lead["service"]})
    window = (row[0]["as_of"] - row[0]["started"]) if row and row[0]["as_of"] else None
    if not window or window < 30:
        return None
    per_min = 60 / window
    return {"flag": k["flag"], "arm": k["arm"], "metric": k["metric"], "window_s": window,
            "exposed_per_min": round(k["exposed"] * per_min, 1), "added_per_min": round(k["added"] * per_min, 1),
            "source": k["source"]}

"""Live input: changes pushed by CI/CD and alerts pushed by monitoring.

Nothing is polled. A deploy pipeline (or a config/flag service) posts each change as it lands; Alertmanager, or
Grafana alerting in the same format, posts alerts as they fire and resolve. Hypocenter writes both into the graph,
opens an incident when the opening rule says so, and has the agents investigate it straight away. Resolved alerts
set `cleared_at`, which is exactly what `verify_fix` reads, so a fix is verified by real recovery.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import datetime

from . import tools
from .db import Graph

SEVERITIES = {"page", "critical", "warning", "info"}
# Opening rule: a paging alert on a tier-1 or internet-facing service, with no unresolved incident whose
# symptom already covers it (the service is the symptom or sits below it) within this many minutes.
ATTACH_WINDOW_MIN = 60



def _tidy(text: str) -> str:
    """Percentages to one decimal: Prometheus's humanizePercentage writes `4.754%`, which reads as false precision."""
    return re.sub(r"\d+\.\d{2,}%", lambda m: f"{float(m.group()[:-1]):.1f}%", str(text))


def _ts(v) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().replace("Z", "+00:00")
    return int(datetime.fromisoformat(s).timestamp())


def _next_id(g: Graph, label: str, prefix: str, floor: int) -> str:
    rows = g.read(f"MATCH (n:{label}) WHERE n.id STARTS WITH $p RETURN n.id AS id", {"p": prefix})
    nums = [int(m.group(1)) for r in rows if (m := re.fullmatch(re.escape(prefix) + r"(\d+)", r["id"] or ""))]
    return f"{prefix}{max([floor - 1, *nums]) + 1}"


def _services(g: Graph) -> dict[str, dict]:
    return {r["name"]: r for r in g.read(
        "MATCH (s:Service) RETURN s.name AS name, s.tier AS tier, s.internet_exposed AS exposed")}


# --- changes from CI/CD ---------------------------------------------------------------------------------

def record_change(g: Graph, kind: str, service: str, summary: str, at, author: str | None = None,
                  version: str | None = None, key: str | None = None, old: str | None = None,
                  new: str | None = None, risk: str = "medium", change_id: str | None = None) -> dict:
    if kind not in ("deploy", "config", "flag"):
        raise ValueError("kind must be deploy, config or flag")
    if service not in _services(g):
        raise KeyError(f"no service {service}")
    prefix = {"deploy": "D-", "config": "C-", "flag": "F-"}[kind]
    cid = change_id or _next_id(g, "Change", prefix, 6001)
    if not re.fullmatch(r"[CDF]-\d{1,8}", cid):
        raise ValueError("change id must look like D-6001")
    if g.read("MATCH (c:Change {id: $id}) RETURN c.id AS id", {"id": cid}):
        return {"id": cid, "created": False}
    g.write("""
        MATCH (s:Service {name: $svc})
        OPTIONAL MATCH (p:Person {handle: $author})
        CREATE (c:Change {id: $id, kind: $kind, at: $at, summary: $summary, risk: $risk, version: $version,
                          key: $key, old: $old, new: $new, source: 'ci', author: $author})-[:CHANGED]->(s)
        FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | CREATE (p)-[:MADE]->(c))""",
            {"svc": service, "author": author, "id": cid, "kind": kind, "at": _ts(at), "summary": summary,
             "risk": risk if risk in ("low", "medium", "high") else "medium", "version": version, "key": key,
             "old": old, "new": new})
    return {"id": cid, "created": True}


# --- alerts from Alertmanager / Grafana ---------------------------------------------------------------------

def _alert_id(a: dict) -> str:
    # One id per occurrence. Alertmanager's fingerprint is a hash of the labels, so it is the same every time that
    # alert fires (CheckoutErrors today and next week); with the start time it names this occurrence, and the
    # resolved post carries the same start time as the firing one. Hashed to 8 characters (A-1F3C09B2).
    key = (a.get("fingerprint") or repr(sorted((a.get("labels") or {}).items()))) + str(a.get("startsAt"))
    return "A-" + hashlib.sha1(key.encode()).hexdigest()[:8].upper()


# Labels every alert has (or that say where it ran, not who it hurt). Any other label is a dimension of the failure:
# country=JP, platform=ios, plan=enterprise. When every alert of an incident shares one, the failure is in that slice of
# users, and a flag's fix can be for that slice only (flagsmith.segment_scope).
ROUTING_LABELS = {"alertname", "service", "app", "job", "service_name", "severity", "instance", "pod", "container",
                  "namespace", "cluster", "node", "endpoint", "team", "prometheus", "env", "environment", "le", "quantile"}


def dimensions(labels: dict) -> dict:
    return {str(k)[:40]: str(v)[:80] for k, v in sorted((labels or {}).items())
            if k not in ROUTING_LABELS and not str(k).startswith("__") and v not in (None, "")}


def _service_of(labels: dict) -> str | None:
    for k in ("service", "app", "job", "service_name"):
        if labels.get(k):
            return str(labels[k])
    return None


def _covering_incident(g: Graph, svc: str, at: int) -> dict | None:
    """An unresolved incident this alert belongs to: its symptom is the service, or the service is below it."""
    for inc in tools.list_incidents(g, None):
        if inc["status"] == "resolved" or abs(inc["started"] - at) > ATTACH_WINDOW_MIN * 60:
            continue
        below = {d["service"] for d in tools.dependencies(g, inc["symptom"])}
        if svc == inc["symptom"] or svc in below:
            return inc
    return None


def _climbed_incident(g: Graph, svc: str, at: int) -> dict | None:
    """An unresolved incident whose symptom is below this service: the failure has climbed up the call graph (it
    started in payments, now checkout pages too). The alert joins it instead of opening a second incident."""
    below_svc = {d["service"] for d in tools.dependencies(g, svc)}
    for inc in tools.list_incidents(g, None):
        if inc["status"] == "resolved" or abs(inc["started"] - at) > ATTACH_WINDOW_MIN * 60:
            continue
        if inc["symptom"] in below_svc:
            return inc
    return None


# --- alerts from any monitoring tool ----------------------------------------------------------------------------
# Datadog, New Relic, Sentry, PagerDuty, a cron job: anything that can POST a little JSON. One alert, or {"alerts": [...]}:
#   {"service": "checkout", "summary": "checkout errors 5% (SLO 1%)", "severity": "critical", "status": "firing",
#    "id": "monitor-123", "labels": {"country": "JP"}}
# The service can also come from labels.service or a "service:checkout" tag (Datadog's $TAGS). status "resolved",
# "recovered", "ok" or "closed" clears it; a resolved alert finds its firing one by id (or service and summary), so
# tools that don't repeat the start time still verify a fix. It goes through the same opening rule as Alertmanager.
RESOLVED_WORDS = {"resolved", "recovered", "recovery", "ok", "closed", "normal", "resolve"}
PAGE_WORDS = {"page", "critical", "high", "error", "fatal", "p1", "p2", "sev1", "sev2", "1", "2"}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat()


def _when(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        n = float(v)
        return n / 1000 if n > 1e12 else n        # epoch seconds, or milliseconds
    except (TypeError, ValueError):
        return float(_ts(v))


def from_generic(g: Graph, body: dict) -> dict:
    """A simple JSON alert (or a list of them) as the Alertmanager payload ingest_alertmanager reads."""
    items = body["alerts"] if isinstance(body.get("alerts"), list) else [body]
    out = []
    for it in items[:500]:
        if not isinstance(it, dict):
            continue
        labels = {str(k): str(v) for k, v in (it.get("labels") or {}).items()} if isinstance(it.get("labels"), dict) else {}
        tags = it.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        tagged = dict(str(t).split(":", 1) for t in tags if ":" in str(t))
        svc = str(it.get("service") or labels.get("service") or tagged.get("service") or "").strip()
        summary = _tidy(str(it.get("summary") or it.get("title") or it.get("message") or it.get("text") or "alert").strip())[:200]
        resolved = str(it.get("status") or "firing").strip().lower() in RESOLVED_WORDS
        sev = str(it.get("severity") or "page").strip().lower()
        sev = "critical" if sev in PAGE_WORDS else sev if sev in SEVERITIES else "warning"
        key = "generic:" + str(it.get("id") or f"{svc}|{summary}")[:200]
        now = time.time()
        if resolved:
            open_ = g.read("""MATCH (x:Alert {key: $k})-[:FIRED_ON]->(s:Service) WHERE x.cleared_at IS NULL
                              RETURN x.at AS at, s.name AS service ORDER BY x.at DESC LIMIT 1""", {"k": key})
            starts = open_[0]["at"] if open_ else (_when(it.get("at")) or now)
            svc = svc or (open_[0]["service"] if open_ else "")       # a recovery may carry only the alert's id
            ends = _iso(int(_when(it.get("ended_at")) or now))
        else:
            starts, ends = _when(it.get("at")) or now, "0001-01-01T00:00:00Z"
        starts = int(starts)        # whole seconds: the resolved post must name the same start as the firing one
        out.append({"status": "resolved" if resolved else "firing", "fingerprint": key, "startsAt": _iso(starts), "endsAt": ends,
                    "labels": {**labels, "alertname": labels.get("alertname") or summary[:80], "service": svc, "severity": sev},
                    "annotations": {"summary": summary}})
    return {"status": "firing", "alerts": out}


def ingest_alertmanager(g: Graph, payload: dict) -> dict:
    """Write each alert (idempotent on its fingerprint), clear resolved ones, then apply the opening rule.
    Returns what changed and which incidents were opened, so one curl shows the whole story."""
    svcs = _services(g)
    created, updated, ignored, firing = [], [], [], []
    for a in payload.get("alerts", []):
        labels = a.get("labels") or {}
        svc = _service_of(labels)
        if svc not in svcs:
            ignored.append({"alert": labels.get("alertname"), "service": svc, "reason": "not a service in this graph"})
            continue
        aid = _alert_id(a)
        sev = str(labels.get("severity", "page")).lower()
        sev = "page" if sev in ("critical", "page") else sev if sev in SEVERITIES else "warning"
        signal = _tidy((a.get("annotations") or {}).get("summary") or labels.get("alertname") or "alert")
        at = _ts(a.get("startsAt"))
        ends = a.get("endsAt")
        resolved = a.get("status") == "resolved" or payload.get("status") == "resolved" and a.get("status") != "firing"
        cleared = _ts(ends) if resolved and ends and not str(ends).startswith("0001") else None
        existed = g.read("MATCH (x:Alert {id: $id}) RETURN x.id AS id", {"id": aid})
        g.write("""
            MATCH (s:Service {name: $svc})
            MERGE (x:Alert {id: $id})
            ON CREATE SET x.at = $at, x.severity = $sev, x.signal = $signal, x.source = 'alertmanager',
                          x.received_at = $received, x.dims = $dims, x.key = $key
            SET x.cleared_at = CASE WHEN $cleared IS NULL THEN x.cleared_at ELSE $cleared END
            MERGE (x)-[:FIRED_ON]->(s)""",
                {"svc": svc, "id": aid, "at": at, "sev": sev, "signal": str(signal)[:200], "cleared": cleared,
                 "received": int(time.time()), "dims": json.dumps(dimensions(labels)) if dimensions(labels) else None,
                 "key": a.get("fingerprint")})   # when it reached Hypocenter (a page arrives well after its start)
        (updated if existed else created).append(aid)
        if not resolved and not existed and sev == "page":
            firing.append({"id": aid, "service": svc, "at": at, "signal": str(signal)[:200]})

    opened, attached = [], []
    for a in firing:
        inc = _covering_incident(g, a["service"], a["at"])
        if inc:
            attached.append({"alert": a["id"], "incident": inc["id"]})
            continue
        inc = _climbed_incident(g, a["service"], a["at"])
        if inc:
            attached.append({"alert": a["id"], "incident": inc["id"], "climbed_to": a["service"]})
            if svcs[a["service"]]["tier"] == 1 or svcs[a["service"]]["exposed"]:
                # what users see is now this service: the incident's symptom moves up to it
                g.write("""
                    MATCH (i:Incident {id: $id})-[r:SYMPTOM_ON]->(:Service)
                    MATCH (s:Service {name: $svc})
                    DELETE r CREATE (i)-[:SYMPTOM_ON]->(s)
                    SET i.title = $title, i.climbed_from = coalesce(i.climbed_from, $was)""",
                        {"id": inc["id"], "svc": a["service"], "was": inc["symptom"],
                         "title": f"{a['service']}: {a['signal']}"[:120]})
    new = [a for a in firing if not any(x["alert"] == a["id"] for x in attached)]
    if new:
        alerting = {a["service"] for a in new}
        # the symptom is the paging service highest up: the one with the most of the new alerts below it
        def above(svc):
            below = {d["service"] for d in tools.dependencies(g, svc)}
            return len(below & alerting)
        cands = [a for a in new if svcs[a["service"]]["tier"] == 1 or svcs[a["service"]]["exposed"]]
        if cands:
            sym = max(cands, key=lambda a: (above(a["service"]), a["at"]))
            iid = _next_id(g, "Incident", "INC-", 501)
            exposed = svcs[sym["service"]]["exposed"]
            g.write("""
                MATCH (s:Service {name: $svc})
                CREATE (:Incident {id: $id, title: $title, started: $at, status: 'open', severity: $sev,
                                   source: 'alertmanager'})-[:SYMPTOM_ON]->(s)""",
                    {"svc": sym["service"], "id": iid, "title": f"{sym['service']}: {sym['signal']}"[:120],
                     "at": sym["at"], "sev": "SEV1" if exposed else "SEV2"})
            opened.append(iid)
            attached += [{"alert": a["id"], "incident": iid} for a in new]
    # an alert joining an incident can end a fix's scope to one segment (flagsmith.rescope)
    for inc_id in sorted({x["incident"] for x in attached if x["incident"] not in opened}):
        try:
            from . import flagsmith
            flagsmith.rescope(g, inc_id)
        except Exception:     # noqa: BLE001 - never lose an alert over refining a fix
            pass
    # Kept, but no incident yet: an incident opens on what users see. Say so, or a first try looks like nothing happened.
    waiting = [{"alert": a["id"], "service": a["service"],
                "reason": f"{a['service']} isn't user-facing (tier: 1 or exposed: true in services.yml). The alert is kept: "
                          "an incident opens when a service users see pages too, and this alert is part of it"}
               for a in firing if not any(x["alert"] == a["id"] for x in attached)]

    # a resolved alert can be the recovery a fix was waiting for
    reverified = []
    if any(True for a in payload.get("alerts", []) if a.get("status") == "resolved"):
        for r in g.read("""
                MATCH (a:Action {status: 'executed'})-[:FOR]->(i:Incident)
                WHERE i.status <> 'resolved' AND (a.verified IS NULL OR a.verified = false)
                RETURN DISTINCT a.id AS id"""):
            reverified.append(tools.verify_fix(g, r["id"]))
    return {"created": created, "updated": updated, "ignored": ignored, "opened": opened,
            "attached": attached, "waiting": waiting, "reverified": reverified}


# --- one investigation per incident at a time -------------------------------------------------------------

_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


class Busy(Exception):
    pass


def exclusive(tenant: str, incident_id: str):
    """Context manager: refuse a second investigation of the same incident while one runs."""
    with _guard:
        lock = _locks.setdefault(f"{tenant}/{incident_id}", threading.Lock())
    if not lock.acquire(blocking=False):
        raise Busy(f"{incident_id} is already being investigated")

    class _Held:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            lock.release()
    return _Held()


_queued: set[str] = set()


def look_again_after(tenant: str, incident_id: str, investigate) -> bool:
    """The incident changed (its failure climbed) while an investigation of it was running: investigate once more
    when that one ends, so the new symptom and its alerts are judged. At most one queued look per incident."""
    key = f"{tenant}/{incident_id}"
    with _guard:
        if key in _queued:
            return False
        _queued.add(key)
        lock = _locks.setdefault(key, threading.Lock())

    def run():
        try:
            if lock.acquire(timeout=300):
                try:
                    _queued.discard(key)
                    investigate(tenant, incident_id)
                finally:
                    lock.release()
        except Exception:          # noqa: BLE001 - a background second look must never take the server down
            pass
        finally:
            _queued.discard(key)
    threading.Thread(target=run, daemon=True, name=f"look-again-{incident_id}").start()
    return True

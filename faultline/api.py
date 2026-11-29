"""HTTP API and the static UI."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import queue
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, bench, connect, drift, execute, flagsmith, ingest, learn, notify, paging, postmortem, preflight, public_postmortems, reasoning, results, seed, site, tools, upload, watchdog, world
from .db import Graph, ensure_reader, list_tenants

WEB = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(_: FastAPI):
    seed.build_all(force=False)
    watchdog.start()          # only when a tenant is linked to Flagsmith (FAULTLINE_WATCHDOG=0 turns it off)
    yield


app = FastAPI(title="Hypocenter", lifespan=lifespan)

# --- running on a public server ---------------------------------------------------------------------------
# FAULTLINE_PUBLIC=1 turns on what a shared, internet-facing demo needs: per-client rate limits on the routes that
# do real work, and the webhook routes (alerts, changes) only with FAULTLINE_INGEST_TOKEN, so strangers can look,
# investigate, approve and upload, but can't feed the graph fake monitoring data.
PUBLIC = os.environ.get("FAULTLINE_PUBLIC") == "1"
INGEST_TOKEN = os.environ.get("FAULTLINE_INGEST_TOKEN", "")
# route suffix -> (requests, per seconds), per client address
LIMITS = [("/investigate", 20, 60), ("/investigate/stream", 20, 60), ("/upload", 4, 600), ("/bench", 2, 60), ("/reset", 2, 300), ("/ask", 30, 60),
          ("/alerts/alertmanager", 60, 60), ("/alerts", 60, 60), ("/changes", 60, 60), ("/feedback", 20, 60), ("/learning/train", 2, 300), ("/run", 30, 60),
          ("/preflight", 30, 60), ("/page", 20, 60), ("/ack", 30, 60), ("/escalate", 20, 60), ("/pages/tick", 30, 60),
          ("/standing", 10, 60), ("/revoke", 10, 60), ("/flagsmith/webhook", 120, 60), ("/flagsmith/sync", 6, 60),
          ("/watchdog/tick", 6, 60), ("/flagsmith/rollouts", 6, 60),
          ("/flagsmith/drift", 4, 60), ("/widen", 20, 60), ("/undo", 10, 60), ("/affected", 30, 60), ("/affected.csv", 10, 60),
          ("/flagcheck", 30, 60)]
_hits: dict[tuple[str, str], deque] = {}


def _client(request) -> str:
    # behind the bundled Caddy proxy the client is in X-Forwarded-For; otherwise the socket peer
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")


@app.middleware("http")
async def public_guard(request, call_next):
    # In public mode the app has no published port: visitors reach it only through Caddy, which always sets
    # X-Forwarded-For (and replaces any a client sends). A request without it came from inside the server, such as
    # the demo's own Alertmanager, Flagsmith's webhooks or the demo script, so it is not a visitor's.
    if PUBLIC and request.method == "POST" and request.headers.get("x-forwarded-for"):
        path = request.url.path
        if path.endswith(("/alerts/alertmanager", "/alerts", "/changes", "/flagsmith/rollouts", "/ramp", "/watchdog/tick", "/flagsmith/drift")) and (
                not INGEST_TOKEN or not hmac.compare_digest(request.headers.get("x-hypocenter-token", ""), INGEST_TOKEN)):
            return JSONResponse({"detail": "webhooks need X-Hypocenter-Token on this server"}, status_code=403)
        for suffix, n, per in LIMITS:
            if path.endswith(suffix):
                q = _hits.setdefault((_client(request), suffix), deque())
                now_ = time.monotonic()
                while q and now_ - q[0] > per:
                    q.popleft()
                if len(q) >= n:
                    return JSONResponse({"detail": f"slow down: at most {n} of these per {per} s"}, status_code=429,
                                        headers={"Retry-After": str(int(per - (now_ - q[0])) + 1)})
                q.append(now_)
                break
    return await call_next(request)


MAX_INGEST_BYTES = 1_000_000


@app.middleware("http")
async def cap_ingest(request, call_next):
    # Webhook bodies come from outside; refuse anything large before reading it.
    if request.method == "POST" and request.url.path.endswith(("/alerts/alertmanager", "/alerts", "/changes", "/flagsmith/webhook")):
        n = request.headers.get("content-length")
        if n is None or not n.isdigit() or int(n) > MAX_INGEST_BYTES:
            return JSONResponse({"detail": "body too large or without a length"}, status_code=413)
    return await call_next(request)


@app.middleware("http")
async def revalidate_static(request, call_next):
    # The UI is plain ES modules; make the browser revalidate them so an update never runs against stale code.
    res = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path in PAGES:
        res.headers["Cache-Control"] = "no-cache"
    return res


def _g(tenant: str) -> Graph:
    if tenant not in seed.TENANTS and not (tenant.startswith(upload.PREFIX) and upload.is_upload(tenant)) \
            and not connect.is_connected(tenant):
        raise HTTPException(404, f"unknown tenant {tenant}")
    ensure_reader(tenant)        # this request's reads go through the tenant's own read-only database user
    return Graph(tenant)


def _guard(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except KeyError as e:
        raise HTTPException(404, str(e).strip("'"))
    except ValueError as e:
        raise HTTPException(400, str(e))


class Ask(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    session: str | None = Field(default=None, pattern=r"^[a-z0-9-]{8,40}$")   # keep the conversation in the graph


class Decision(BaseModel):
    approve: bool
    who: str = Field(default="you", max_length=60)


class ChangeIn(BaseModel):
    kind: str = Field(pattern="^(deploy|config|flag)$")
    service: str = Field(min_length=1, max_length=80)
    summary: str = Field(min_length=3, max_length=300)
    at: int | str
    author: str | None = Field(default=None, max_length=60)
    version: str | None = Field(default=None, max_length=40)
    key: str | None = Field(default=None, max_length=120)
    old: str | None = Field(default=None, max_length=120)
    new: str | None = Field(default=None, max_length=120)
    risk: str = "medium"
    id: str | None = Field(default=None, max_length=12)


class AMAlert(BaseModel):
    status: str = "firing"
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}
    startsAt: str | int
    endsAt: str | int | None = None
    fingerprint: str | None = Field(default=None, max_length=64)


class AMPayload(BaseModel):
    """Alertmanager's webhook body (Grafana alerting can send the same)."""
    status: str = "firing"
    alerts: list[AMAlert] = Field(max_length=500)


class Resolution(BaseModel):
    change_id: str | None = None
    cause_service: str | None = None
    lesson: str = Field(min_length=3, max_length=1000)


# Shown in the header. From the test suite and the two evals in this repo (README, "Evaluation" and
# "Public data"); update them when those numbers change.
PROOF = {"tests": 402, "planted": "94.5–96.8%", "real": "292/360"}


def focus() -> str | None:
    """Focus mode (Toggle Wars): the app shows one room, the incidents of the tenant linked to Flagsmith, and hides
    everything else Hypocenter does. HYPOCENTER_FOCUS=flagsmith turns it on, =off turns it off; by default it is on
    whenever Flagsmith is linked. A viewer can still leave it (/app?focus=off)."""
    v = os.environ.get("HYPOCENTER_FOCUS", "auto").strip().lower()
    if v in ("off", "0", "no", "none"):
        return None
    if v == "flagsmith" or flagsmith.linked(flagsmith.cfg()["tenant"]):
        return "flagsmith"
    return None


@app.get("/api/health")
def health():
    c = flagsmith.cfg()
    return {"ok": True, "graphs": list_tenants(), "claude": agent.claude_available(), "model": agent.MODEL,
            "now": tools.now(), "proof": PROOF, "public": PUBLIC, "focus": focus(),
            "flagsmith": {"tenant": c["tenant"], "linked": flagsmith.linked(c["tenant"]), "dashboard": c["dashboard"],
                          "read_only": c["read_only"], "changes": c["changes"],
                          "project": (flagsmith.project_info() or {}).get("name") if flagsmith.linked(c["tenant"]) else None},
            "slack": notify.status()}


# What each company's data is, said plainly in the UI next to its name.
DATA_KIND = {"kestrel": "synthetic company", "boutique": "real telemetry (RCAEval) · real owners", "harbor": "synthetic company",
             "sockshop": "real telemetry and logs (RCAEval RE2 + RE3)", "trainticket": "real telemetry, traces and logs (RCAEval RE2 + RE3)"}


@app.get("/api/tenants")
def tenants():
    built = [{"id": t, "title": title, "kind": "demo", "data": DATA_KIND.get(t, ""), **tools.stats(Graph(t))}
             for t, title in seed.TENANTS.items()]
    mine = [{"id": o["id"], "title": o["title"], "kind": "uploaded", "data": f"your upload · {o['format']}",
             **tools.stats(Graph(o["id"]))} for o in upload.uploaded()]
    yours = [{"id": o["id"], "title": o["title"], "kind": "connected",
              "data": "your services · " + ("linked to Flagsmith" if flagsmith.linked(o["id"]) else "not linked"),
              **tools.stats(Graph(o["id"]))} for o in connect.connected()]
    return yours + built + mine


@app.post("/api/upload")
async def upload_case(request: Request, filename: str = "upload.json"):
    """Bring your own incident: Hypocenter's incident JSON, or an RCAEval-layout case zip. Becomes a new tenant."""
    n = request.headers.get("content-length")
    if n is None or not n.isdigit() or int(n) > upload.MAX_ZIP_BYTES:
        raise HTTPException(413, "upload too large (40 MB at most) or without a length")
    data = await request.body()
    try:
        return await asyncio.to_thread(upload.handle, data, filename[:120], request.headers.get("content-type", ""))
    except upload.Busy as e:
        raise HTTPException(409, str(e))
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e).strip("'"))


@app.get("/api/{tenant}/graph")
def graph(tenant: str):
    return tools.graph_view(_g(tenant))


@app.get("/api/{tenant}/incidents")
def incidents(tenant: str, status: str | None = None):
    return tools.list_incidents(_g(tenant), status)


@app.get("/api/{tenant}/incidents/{incident_id}")
def incident(tenant: str, incident_id: str):
    g = _g(tenant)
    inc = _guard(tools.get_incident, g, incident_id)
    return {**inc, "actions": tools.list_actions(g, incident_id),
            "investigations": tools.past_investigations(g, incident_id)}


@app.get("/api/{tenant}/incidents/{incident_id}/case")
def case(tenant: str, incident_id: str):
    """Read-only case file for an incident, ready the moment it is opened."""
    _guard(tools.get_incident, _g(tenant), incident_id)
    return agent.preview(tenant, incident_id)


@app.get("/api/{tenant}/incidents/{incident_id}/gate")
def gate(tenant: str, incident_id: str):
    """The evidence gate: each named check the leader has to pass before it is called proven, with the query that
    decided it, and every other suspect through the same checks. Read-only."""
    g = _g(tenant)
    return _guard(agent.gate, g, incident_id)


class PreflightIn(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    kind: str = Field(default="deploy", pattern="^(deploy|config|flag)$")
    summary: str = Field(default="", max_length=300)


@app.get("/api/{tenant}/preflight")
def preflight_get(tenant: str, service: str, kind: str = "deploy", summary: str = ""):
    """Before a change ships: what breaks if it goes wrong, and ship, review or hold, with every reason."""
    g = _g(tenant)
    return {**_guard(preflight.preflight, g, service, kind, summary[:300]), "traces": g.trace.queries}


class FlagCheckIn(BaseModel):
    flags: list[str] = Field(min_length=1, max_length=50)
    summary: str = Field(default="", max_length=300)
    services: dict[str, str] | None = None


@app.get("/api/{tenant}/flags")
def flags_known(tenant: str):
    """Every flag this tenant knows, with the service that reads it (for CI: which strings in a diff are flags)."""
    from . import flagcheck
    return {"flags": flagcheck.known_flags(_g(tenant))}


@app.post("/api/{tenant}/flagcheck")
def flag_check(tenant: str, body: FlagCheckIn):
    """Before a pull request that touches flags merges: ship, review or hold per flag (scripts/flag_check.py)."""
    from . import flagcheck
    return _guard(flagcheck.check, _g(tenant), body.flags, body.summary, body.services)


@app.post("/api/{tenant}/preflight")
def preflight_post(tenant: str, body: PreflightIn):
    """The same check for CI, before merge (scripts/preflight.sh). Nothing is written."""
    g = _g(tenant)
    return _guard(preflight.preflight, g, body.service, body.kind, body.summary)


@app.get("/api/{tenant}/incidents/{incident_id}/postmortem.md")
def postmortem_md(tenant: str, incident_id: str):
    """The incident as a Markdown postmortem, built only from the graph. A draft until it is resolved."""
    out = _guard(postmortem.postmortem, _g(tenant), incident_id)
    name = f"{incident_id}-postmortem{'' if out['final'] else '-draft'}.md"
    return PlainTextResponse(out["markdown"], media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/{tenant}/board")
def board(tenant: str):
    """The risk board: every unresolved incident with its leading suspect and how far it reaches."""
    g = _g(tenant)
    out = []
    for inc in tools.list_incidents(g, None):
        row = dict(inc)
        if inc["status"] != "resolved":
            r = agent.judged(g, inc["id"])
            top = r["suspects"][0] if r["suspects"] else None
            row["leader"] = tools._label(top) if top else None
            row["leader_service"] = top["service"] if top else None
            row["confidence"] = r["confidence"]
            row["explains"] = top["footprint"]["explained"] if top else []
        out.append(row)
    return out


@app.get("/api/{tenant}/company")
def company(tenant: str):
    g = _g(tenant)
    return {**tools.company(g), "traces": g.trace.queries}


@app.get("/api/{tenant}/services/{service}")
def service(tenant: str, service: str):
    """One service's card: owners, experts, callers, changes, history, runbooks, and the queries behind it."""
    g = _g(tenant)
    return {**_guard(tools.service_card, g, service), "traces": g.trace.queries}


@app.get("/api/{tenant}/incidents/{incident_id}/argument")
def argument(tenant: str, incident_id: str):
    """The argument stored by the last investigation, read back from the graph, with the queries that read it."""
    g = _g(tenant)
    _guard(tools.get_incident, g, incident_id)
    return {"hypotheses": reasoning.argument(g, incident_id), "traces": g.trace.queries}


class FeedbackIn(BaseModel):
    target: str = Field(max_length=120)
    verdict: str = Field(pattern="^(not_cause|confirmed)$")
    who: str = Field(default="on-call", max_length=60)
    note: str = Field(default="", max_length=300)


@app.post("/api/{tenant}/incidents/{incident_id}/feedback")
def feedback(tenant: str, incident_id: str, body: FeedbackIn):
    """A person's verdict on one suspect. 'not_cause' takes it out of this incident's ranking at once; both are
    kept as labelled outcomes the model learns from at the next retrain."""
    g = _g(tenant)
    return _guard(tools.give_feedback, g, incident_id, body.target, body.verdict, body.who, body.note)


@app.get("/api/{tenant}/incidents/{incident_id}/public")
def public(tenant: str, incident_id: str):
    """Public post-mortems from other companies that look like this incident (fetched locally, never scored)."""
    g = _g(tenant)
    _guard(tools.get_incident, g, incident_id)
    return public_postmortems.similar(agent.judged(g, incident_id))


@app.get("/api/{tenant}/learning")
def learning(tenant: str):
    g = _g(tenant)
    return {"model": learn.summary(g), "traces": g.trace.queries}


@app.post("/api/{tenant}/learning/train")
def learning_train(tenant: str):
    """Refit the weights from the solved incidents and people's verdicts, as they stand now."""
    return learn.train(_g(tenant), tenant)


@app.get("/api/{tenant}/alerts/{alert_id}/why")
def why(tenant: str, alert_id: str):
    g = _g(tenant)
    return {**reasoning.why(g, alert_id), "traces": g.trace.queries}


@app.get("/api/{tenant}/incidents/{incident_id}/timeline")
def timeline(tenant: str, incident_id: str):
    return _guard(tools.timeline, _g(tenant), incident_id)


@app.post("/api/{tenant}/incidents/{incident_id}/investigate")
def investigate(tenant: str, incident_id: str):
    _guard(tools.get_incident, _g(tenant), incident_id)
    try:
        with ingest.exclusive(tenant, incident_id):
            return _after_investigation(tenant, agent.investigate(tenant, incident_id))
    except ingest.Busy as e:
        raise HTTPException(409, str(e))


def _after_investigation(tenant: str, out: dict) -> dict:
    """A fix approved under a standing approval is applied and verified like any other approval."""
    return out      # a fix approved under a standing approval was applied by the investigation (execute.py)


def _brief(st: dict) -> dict:
    """A step as the stream sends it: what ran, why, how long FalkorDB took, and a short result."""
    res = st.get("result")
    short = (f"{len(res)} rows" if isinstance(res, list) else
             ", ".join(f"{k}: {str(v)[:60]}" for k, v in list(res.items())[:3]) if isinstance(res, dict) else str(res)[:120])
    return {"tool": st["tool"], "role": st.get("role"), "note": st.get("note") or "", "error": st.get("error"),
            "queries": len(st.get("cypher") or []), "ms": round(sum(q["ms"] for q in st.get("cypher") or []), 1),
            "result": short, "input": {k: str(v)[:60] for k, v in (st.get("input") or {}).items()}}


@app.get("/api/{tenant}/incidents/{incident_id}/investigate/stream")
async def investigate_stream(tenant: str, incident_id: str, pace_ms: int = 0):
    """The same investigation as POST .../investigate, streamed as server-sent events: one `step` event per
    tool call as it happens, then `done` with the full result (or `error`). The offline playbook finishes in well
    under a second, so `pace_ms` (at most 500) can space the steps out for someone watching; it only waits
    between steps, nothing is replayed or faked."""
    _guard(tools.get_incident, _g(tenant), incident_id)
    pace = max(0, min(int(pace_ms), 500)) / 1000
    q: queue.Queue = queue.Queue()

    def sink(st: dict) -> None:
        q.put(("step", _brief(st)))
        if pace:
            time.sleep(pace)

    def work() -> None:
        token = agent.STEP_SINK.set(sink)
        try:
            with ingest.exclusive(tenant, incident_id):
                q.put(("done", _after_investigation(tenant, agent.investigate(tenant, incident_id))))
        except ingest.Busy as e:
            q.put(("error", {"detail": str(e)}))
        except Exception as e:  # reported to the watcher, not swallowed
            q.put(("error", {"detail": f"{type(e).__name__}: {e}"[:300]}))
        finally:
            agent.STEP_SINK.reset(token)

    threading.Thread(target=work, daemon=True).start()

    async def events():
        while True:
            kind, data = await asyncio.to_thread(q.get)
            yield f"event: {kind}\ndata: {json.dumps(data, default=str)}\n\n"
            if kind in ("done", "error"):
                break
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/{tenant}/changes")
def change(tenant: str, body: ChangeIn):
    """A deploy, config or flag change, posted by CI/CD as it lands."""
    return _guard(ingest.record_change, _g(tenant), body.kind, body.service, body.summary, body.at, body.author,
                  body.version, body.key, body.old, body.new, body.risk, body.id)


@app.post("/api/{tenant}/alerts/alertmanager")
def alertmanager(tenant: str, body: AMPayload):
    """Alerts pushed by monitoring. New paging alerts open an incident (see ingest.py for the rule) and the
    agents investigate it at once; resolved alerts can verify a fix that was waiting for recovery."""
    return _ingest_and_investigate(tenant, _g(tenant), body.model_dump())


@app.post("/api/{tenant}/alerts")
async def any_monitoring(tenant: str, request: Request):
    """Alerts from any monitoring tool that can POST JSON (Datadog, New Relic, Sentry, PagerDuty, a script): one alert
    {"service", "summary", "severity", "status", "id"} or {"alerts": [...]}. Same opening rule, investigation and
    fix verification as Alertmanager's webhook (ingest.from_generic)."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "send JSON: {\"service\": \"checkout\", \"summary\": \"...\", \"status\": \"firing\"}")
    if not isinstance(body, dict):
        raise HTTPException(400, "send one alert as a JSON object, or {\"alerts\": [...]}")
    g = _g(tenant)
    return _ingest_and_investigate(tenant, g, ingest.from_generic(g, body))


def _ingest_and_investigate(tenant: str, g, payload: dict) -> dict:
    out = _guard(ingest.ingest_alertmanager, g, payload)
    out["flagsmith_health"] = [h for h in (flagsmith.after_recovery(g, v) for v in out.get("reverified") or []) if h]
    out["investigations"] = []
    climbed = sorted({x["incident"] for x in out.get("attached") or [] if x.get("climbed_to")} - set(out["opened"]))
    for iid in out["opened"] + climbed:     # a climbed incident has a new symptom and more alerts: look again
        try:
            with ingest.exclusive(tenant, iid):
                run = agent.investigate(tenant, iid)
        except ingest.Busy:
            if iid in climbed:         # one is running on the old symptom: look again when it ends
                out["investigations"].append({"incident": iid, "queued": ingest.look_again_after(tenant, iid, agent.investigate)})
            continue
        f = run["findings"]
        out["investigations"].append({
            "incident": iid, "run_id": run.get("run_id"), "root_cause": f.get("change_id") or f.get("root_cause_service"),
            "confidence": run["ranking"]["confidence"], "summary": f.get("summary")})
    return out


@app.post("/api/flagsmith/webhook")
async def flagsmith_webhook(request: Request):
    """Flagsmith's environment webhook (FLAG_UPDATED), signed with the webhook secret: every flag change lands in
    the linked tenant's graph with its old and new state, as it happens."""
    body = await request.body()
    try:
        return flagsmith.ingest_webhook(body, request.headers.get("X-Flagsmith-Signature"))
    except PermissionError as e:
        raise HTTPException(401, str(e))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/{tenant}/flagsmith/sync")
def flagsmith_sync(tenant: str, refresh: bool = False):
    """Read the linked environment's experiments: when each split started, and Flagsmith's current results."""
    _g(tenant)
    return flagsmith.sync(tenant, refresh)


class RolloutIn(BaseModel):
    flag: str = Field(min_length=1, max_length=120)
    percent: float = Field(gt=0, le=100)
    metric: str = Field(default="checkout_error", max_length=120)
    variant: str | None = Field(default=None, max_length=120)
    hypothesis: str | None = Field(default=None, max_length=300)
    override_hold: bool = False
    who: str | None = Field(default=None, max_length=120)


class RampIn(BaseModel):
    percent: float | None = None


@app.post("/api/{tenant}/flagsmith/rollouts/{flag}/ramp")
def ramp_rollout(tenant: str, flag: str, body: RampIn):
    """Take a guarded rollout one step up (5% → 20% → 50%) when its guardrail is clean on fresh numbers."""
    _g(tenant)
    out = flagsmith.ramp_rollout(tenant, flag, body.percent)
    if not out.get("ramped"):
        raise HTTPException(409, out.get("reason", "not ready"))
    return out


@app.post("/api/{tenant}/flagsmith/rollouts")
def guarded_rollout(tenant: str, body: RolloutIn):
    """Start a guarded rollout: preflight, then a Flagsmith experiment with a guardrail the watchdog watches."""
    _g(tenant)
    out = flagsmith.guarded_rollout(tenant, body.flag, body.percent, body.metric, body.variant, body.hypothesis,
                                    body.override_hold, body.who)
    if not out.get("started"):
        raise HTTPException(409, out.get("reason", "not started"))
    return out


@app.get("/api/{tenant}/flagsmith/rollouts/{flag}")
def rollout_status(tenant: str, flag: str):
    _g(tenant)
    return flagsmith.rollout_status(tenant, flag)


@app.get("/api/{tenant}/incidents/{incident_id}/flagsmith")
def incident_flagsmith(tenant: str, incident_id: str):
    """The case file's Flagsmith card: each flag among the suspects, its experiment's numbers, who caught it first,
    what Feature Health was told, and what users were served after the fix."""
    g = _g(tenant)
    _guard(tools.get_incident, g, incident_id)
    return flagsmith.incident_card(g, incident_id)


@app.get("/api/{tenant}/incidents/{incident_id}/affected")
def affected(tenant: str, incident_id: str):
    """Who got the guilty flag's variant, by trait, from Flagsmith's identities: read when the verdict lands and kept
    with the incident. With alerts labelled by a dimension (country=JP), which segment is failing."""
    g = _g(tenant)
    _guard(tools.get_incident, g, incident_id)
    return _guard(flagsmith.affected, g, incident_id) or {"available": False, "why": "no flag in Flagsmith leads this incident"}


@app.get("/api/{tenant}/incidents/{incident_id}/affected.csv")
def affected_csv(tenant: str, incident_id: str):
    """The identities in the sample that got the variant, with their traits: for support, or a status page."""
    import csv
    import io
    g = _g(tenant)
    _guard(tools.get_incident, g, incident_id)
    a = flagsmith.affected(g, incident_id) or {}
    rows = a.get("identities") or []
    keys = sorted({k for r in rows for k in r["traits"]})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["identity", "flag", "served", *keys])
    for r in rows:
        w.writerow([r["identity"], a.get("flag"), a.get("arm"), *[r["traits"].get(k, "") for k in keys]])
    return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{incident_id}-affected.csv"'})


class UndoBody(BaseModel):
    who: str = ""


@app.post("/api/{tenant}/actions/{action_id}/undo")
def undo(tenant: str, action_id: str, body: UndoBody | None = None):
    """Propose undoing an executed flag fix: the flag put back exactly as it was. It waits for approval."""
    return _guard(flagsmith.propose_undo, _g(tenant), action_id, (body.who if body else "") or "")


@app.post("/api/{tenant}/actions/{action_id}/widen")
def widen(tenant: str, action_id: str):
    """A fix proposed for one segment, widened to everyone before approval."""
    return _guard(flagsmith.widen_action, _g(tenant), action_id)


@app.get("/api/{tenant}/incidents/{incident_id}/interaction")
def flag_interaction(tenant: str, incident_id: str, window: int | None = Query(None, ge=60, le=3600)):
    """Do the incident's two flag changes break only together? The four groups of users (neither, only A, only B,
    both) from the app's per-flag request counts. Read-only: nothing is written anywhere."""
    from . import interaction
    g = _g(tenant)
    _guard(tools.get_incident, g, incident_id)
    return interaction.check(g, incident_id, window=window)


@app.get("/api/{tenant}/incidents/{incident_id}/obvious")
def obvious_fix(tenant: str, incident_id: str):
    """What the obvious fix would have done: undo the newest change before the incident, tried on a copy of the
    graph. When the guilty flag has an experiment, also what every minute of the wrong fix costs in users."""
    from . import proof
    g = _g(tenant)
    _guard(tools.get_incident, g, incident_id)
    out = proof.obvious_fix(g, incident_id)
    if out.get("obvious") and not out.get("same"):
        out = {**out, "cost": flagsmith.wrong_fix_cost(g, incident_id)}
    return out


@app.get("/api/{tenant}/flagsmith/drift")
def flag_drift(tenant: str):
    """The latest flag drift audit: every flag whose configuration and what users get disagree, with cause and fix."""
    _g(tenant)
    return drift.latest(tenant) or {"ran": False, "reason": "no audit yet"}


@app.post("/api/{tenant}/flagsmith/drift")
def flag_drift_now(tenant: str):
    """Run the flag drift audit now: every flag's configuration against what 100 sampled users are served."""
    _g(tenant)
    return drift.audit(tenant)


@app.get("/api/{tenant}/flagsmith/watchdog")
def flagsmith_watchdog(tenant: str):
    """The guardrail watchdog: what it is watching, and the guardrail alerts it raised and resolved."""
    _g(tenant)
    return {"linked": flagsmith.linked(tenant), **watchdog.status}


@app.post("/api/{tenant}/flagsmith/watchdog/tick")
def flagsmith_watchdog_tick(tenant: str):
    """Look at every live experiment now, instead of waiting for the next tick."""
    _g(tenant)
    return watchdog.tick(tenant)


@app.get("/api/{tenant}/flagsmith/flags")
def flagsmith_flags(tenant: str):
    """The Flags page: every flag this tenant knows, from the graph alone (no calls to Flagsmith): the service that
    reads it, its latest changes, its experiment's latest verdict, the last thing Feature Health was told, and the
    incidents it caused. The next-rollout check (POST /flagcheck) and the drift audit are read beside it."""
    from . import flagcheck
    g = _g(tenant)
    out = []
    for key, svc in sorted(flagcheck.known_flags(g).items()):
        changes = g.read("""MATCH (c:Change {kind: 'flag', key: $key}) RETURN c.id AS id, c.at AS at, c.summary AS summary
                            ORDER BY c.at DESC LIMIT 3""", {"key": key})
        meta = g.read("""MATCH (e:Experiment {key: $key}) RETURN e.id AS id, e.name AS name, e.split AS split, e.status AS status,
                         e.source AS source ORDER BY e.as_of DESC LIMIT 1""", {"key": key})
        health = g.read("""MATCH (h:HealthReport {key: $key}) RETURN h.health AS health, h.title AS title, h.at AS at,
                           h.incident AS incident ORDER BY h.at DESC LIMIT 1""", {"key": key})
        verdicts = flagsmith.experiment_verdicts(g, svc, key) if svc else []
        out.append({"key": key, "service": svc, "changes": changes, "experiment": meta[0] if meta else None,
                    "verdict": {k: verdicts[0].get(k) for k in ("arm", "metric", "verdict", "arm_rate", "control_rate", "arm_n",
                                                                "control_n", "lift", "ci_low", "ci_high", "chance_to_win",
                                                                "source", "as_of")} if verdicts else None,
                    "health": health[0] if health else None, "incidents": flagcheck._past(g, key)})
    linked = flagsmith.linked(tenant)
    if linked:
        for f in out:
            f["link"] = flagsmith.feature_link(f["key"])
    return {"linked": linked, "project": (flagsmith.project_info() or {}).get("name") if linked else None, "flags": out}


@app.get("/api/{tenant}/flagsmith/checks")
def flagsmith_checks(tenant: str):
    """The next-rollout check (ship, review or hold, with reasons) for every flag this tenant knows: the same as POST
    /flagcheck with all of them, as a read the Flags page, `make record` and the offline replay can share."""
    from . import flagcheck
    g = _g(tenant)
    return _guard(flagcheck.check, g, sorted(flagcheck.known_flags(g)))


@app.get("/api/{tenant}/flagsmith")
def flagsmith_status(tenant: str):
    """Is this tenant linked to Flagsmith, and every experiment verdict Hypocenter holds for it."""
    g = _g(tenant)
    rows = g.read("""MATCH (e:Experiment) RETURN e.id AS id, e.key AS key, e.service AS service, e.metric AS metric,
                     e.arm AS arm, e.verdict AS verdict, e.chance_to_win AS chance_to_win, e.lift AS lift,
                     e.ci_low AS ci_low, e.ci_high AS ci_high, e.arm_n AS arm_n, e.control_n AS control_n,
                     e.source AS source, e.as_of AS as_of ORDER BY e.as_of DESC""")
    return {"linked": flagsmith.linked(tenant), "experiments": rows}


@app.post("/api/{tenant}/incidents/{incident_id}/resolve")
def resolve(tenant: str, incident_id: str, body: Resolution):
    return _guard(tools.resolve_incident, _g(tenant), incident_id, body.change_id, body.lesson, body.cause_service)


@app.post("/api/{tenant}/actions/{action_id}")
def decide(tenant: str, action_id: str, body: Decision):
    """A person approves or rejects. On approval the fix is applied to the simulated system (world.py, which
    stands in for production), then verified from the alerts in the graph alone."""
    g = _g(tenant)
    out = _guard(tools.decide_action, g, action_id, body.approve, body.who)
    if out["status"] == "executed":
        out |= execute.after_executed(g, tenant, action_id)
    return out


@app.post("/api/{tenant}/ask")
def ask(tenant: str, body: Ask):
    _g(tenant)
    return agent.ask(tenant, body.question, body.session)


@app.get("/api/{tenant}/sessions/{session_id}")
def session_history(tenant: str, session_id: str):
    """A conversation's turns, read back from the graph."""
    return {"session": session_id, "turns": tools.conversation(_g(tenant), session_id)}


@app.get("/api/{tenant}/memory")
def memory(tenant: str):
    """What the agent has learned: resolved incidents, their causes, fixes and lessons."""
    g = _g(tenant)
    return g.read("""
        MATCH (i:Incident {status: 'resolved'})-[:SYMPTOM_ON]->(sym:Service)
        OPTIONAL MATCH (i)-[:ROOT_CAUSE]->(c:Change)-[:CHANGED]->(cs:Service)
        OPTIONAL MATCH (i)-[:RESOLVED_BY]->(a:Action)
        OPTIONAL MATCH (i)-[:TAUGHT]->(l:Lesson)
        RETURN i.id AS id, i.title AS title, i.started AS started, sym.name AS symptom,
               cs.name AS cause_service, c.kind AS cause_kind, c.summary AS cause,
               collect(DISTINCT a.summary) AS fixes, collect(DISTINCT l.text) AS lessons,
               collect(DISTINCT a.decided_by)[0] AS approved_by
        ORDER BY started DESC""")


@app.get("/api/{tenant}/memory/fixes")
def memory_fixes(tenant: str):
    """Procedural memory: each kind of fix on each service, how often it worked (alerts cleared) or failed."""
    return tools.fix_track_record(_g(tenant))


@app.post("/api/{tenant}/bench")
async def bench_run(tenant: str, runs: int = 25):
    """Many four-agent investigations at once on a copy of this graph: speed, isolation, consistency."""
    _g(tenant)
    try:
        return await asyncio.to_thread(bench.run_once, runs, 8, tenant)
    except bench.Busy as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/{tenant}/memory/search")
def memory_search(tenant: str, q: str):
    """Full-text search over lessons, change summaries, alert signals and incident titles."""
    g = _g(tenant)
    return {"hits": tools.search_memory(g, q[:200]), "traces": g.trace.queries}


@app.get("/api/{tenant}/memory/stats")
def memory_stats(tenant: str):
    """The numbers above the Memory tab: what is remembered, and how often the agents have used it."""
    g = _g(tenant)
    r = g.read("""
        OPTIONAL MATCH (i:Incident {status: 'resolved'}) WITH count(i) AS solved
        OPTIONAL MATCH (l:Lesson) WITH solved, count(l) AS lessons
        OPTIONAL MATCH (v:Investigation) WITH solved, lessons, count(v) AS runs
        OPTIONAL MATCH (e:Episode) WITH solved, lessons, runs, count(e) AS handoffs
        OPTIONAL MATCH (x:Incident) WHERE x.signature IS NOT NULL
        RETURN solved, lessons, runs, handoffs, count(x) AS shapes""")[0]
    return r


@app.post("/api/reset")
def reset():
    out = seed.build_all(force=True)
    watchdog.forget()
    return out


app.mount("/static", StaticFiles(directory=WEB), name="static")


# --- the site around the incident room ---------------------------------------------------------------------

@app.get("/api/engine")
def engine():
    return site.engine()


@app.get("/api/{tenant}/oncall")
def oncall(tenant: str):
    g = _g(tenant)
    return {**site.oncall(g), "paging": paging.pages(g), "standing": paging.standing(g), "escalate_s": paging.ESCALATE_S}


class Who(BaseModel):
    who: str = Field(default="on-call", max_length=60)


class StandingIn(BaseModel):
    kind: str = Field(pattern="^(rollback|revert_config|disable_flag|page_owner)$")
    service: str = Field(min_length=1, max_length=80)
    uses: int = Field(default=3, ge=1, le=paging.MAX_USES)
    days: int = Field(default=30, ge=1, le=paging.MAX_DAYS)
    who: str = Field(default="on-call", max_length=60)


@app.post("/api/{tenant}/incidents/{incident_id}/page")
def page_incident(tenant: str, incident_id: str):
    """Page the on-call person of the team that owns what the judge blames."""
    return _guard(paging.page, _g(tenant), incident_id)


@app.post("/api/{tenant}/pages/{page_id}/ack")
def ack_page(tenant: str, page_id: str, body: Who):
    return _guard(paging.acknowledge, _g(tenant), page_id, body.who)


@app.post("/api/{tenant}/pages/{page_id}/escalate")
def escalate_page(tenant: str, page_id: str):
    return _guard(paging.escalate, _g(tenant), page_id, "escalated by hand")


@app.post("/api/{tenant}/pages/tick")
def pages_tick(tenant: str):
    """Escalate every page left unacknowledged past the timeout (the on-call page calls this as it polls)."""
    return {"escalated": paging.escalate_overdue(_g(tenant))}


@app.post("/api/{tenant}/standing")
def grant_standing(tenant: str, body: StandingIn):
    return _guard(paging.grant_standing, _g(tenant), body.kind, body.service, body.who, body.uses, body.days)


@app.post("/api/{tenant}/standing/{sid}/revoke")
def revoke_standing(tenant: str, sid: str, body: Who):
    return _guard(paging.revoke_standing, _g(tenant), sid, body.who)


@app.get("/api/{tenant}/explore")
def explore(tenant: str, labels: str = "", limit: int = site.EXPLORE_LIMIT):
    return site.explore(_g(tenant), [x for x in labels.split(",") if x][:30] or None, limit)


@app.get("/api/{tenant}/nodes/{key}")
def node(tenant: str, key: int):
    return _guard(site.node, _g(tenant), key)


@app.get("/api/{tenant}/incidents/{incident_id}/depth")
def incident_depth(tenant: str, incident_id: str):
    """The same incident judged at depth 1 to 5: what a one-hop look blames, and where the verdict settles."""
    g = _g(tenant)
    try:
        return tools.depth_sweep(g, incident_id)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/{tenant}/incidents/{incident_id}/spread")
def incident_spread(tenant: str, incident_id: str):
    """How the failure spread: a minimum spanning forest over the alerting services, weighted by alert timing."""
    g = _g(tenant)
    try:
        return tools.spread_tree(g, incident_id)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/{tenant}/changes/{change_id}/trail")
def change_trail(tenant: str, change_id: str):
    """Where a change came from: who made it, the chat that led to it, what it shipped, what was said after."""
    try:
        return tools.decision_trail(_g(tenant), change_id)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/{tenant}/depth")
def tenant_depth(tenant: str):
    return site.depth_report(_g(tenant))


@app.get("/api/results")
def all_results():
    return {**results.load(), "proof": PROOF}


@app.post("/api/results/proofs/run")
def run_proofs():
    return site.prove_fixes(_g("kestrel"))


@app.get("/", include_in_schema=False)
def home(focus_: str | None = Query(None, alias="focus")):
    """In focus mode the front door is the incident room; the full landing page stays at /hypocenter."""
    if focus() and focus_ != "off":
        return RedirectResponse("/app", status_code=307)
    return FileResponse(WEB / "landing.html")


# path -> page; every page but the incident room is a static file around the same API
PAGES = {"/hypocenter": "landing.html", "/app": "index.html", "/replay": "replay.html", "/flags": "flags.html", "/explore": "explore.html",
         "/results": "results.html"}


def _page(path: str, file: str):
    def serve(focus_: str | None = Query(None, alias="focus")):
        # the full landing page belongs to "Everything else": with Flagsmith linked, the front door is the incident room
        if file == "landing.html" and focus() and focus_ != "off":
            return RedirectResponse("/app", status_code=307)
        return FileResponse(WEB / file)
    app.add_api_route(path, serve, methods=["GET"], include_in_schema=False)


for _path, _file in PAGES.items():
    _page(_path, _file)

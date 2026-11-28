"""Slack: tell the team what Hypocenter found, with a one-tap link to approve the fix.

Set HYPOCENTER_SLACK_WEBHOOK to a Slack incoming webhook (https://hooks.slack.com/services/...). Then, for every live
incident (opened by Alertmanager or the guardrail watchdog):
  - when a fix is proposed, Hypocenter posts the verdict (the stamp, Flagsmith's numbers, the checks), the exact
    change and what it was proved to clear on a copy of the graph, with "Review and approve" opening the case file
    at the approve button;
  - when a fix is stopped by a standing approval, or verified by monitoring, it posts that too.

Approval stays in Hypocenter, where the drift check, the exact-state refusal and the undo live: Slack carries the news
and the link, never the decision. An incoming webhook needs no public address and no Slack app, so it works behind a
firewall. Each message is sent once per fix. HYPOCENTER_APP_URL (else FAULTLINE_PUBLIC_URL, else localhost) is where
the links point. The webhook address is a secret: it is never logged, returned by the API, or written to the graph.

    python -m faultline.notify --test        # one test message to the webhook
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

from .db import Graph

ASYNC = True            # tests turn this off to see what would be sent


def webhook() -> str:
    return (os.environ.get("HYPOCENTER_SLACK_WEBHOOK") or "").strip()


def enabled() -> bool:
    return webhook().startswith("https://")


def app_url() -> str:
    return (os.environ.get("HYPOCENTER_APP_URL") or os.environ.get("FAULTLINE_PUBLIC_URL") or "http://localhost:8090").rstrip("/")


sent: list[dict] = []   # what was sent in this process (newest last), for tests and the status line; no addresses


def _post(payload: dict) -> dict:
    """POST one message to the webhook. Errors come back as text with the address left out."""
    req = urllib.request.Request(webhook(), data=json.dumps(payload).encode(), method="POST",
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            return {"sent": 200 <= r.status < 300, "status": r.status}
    except urllib.error.HTTPError as e:
        return {"sent": False, "status": e.code, "reason": e.read().decode("utf-8", "replace")[:200]}
    except Exception as e:      # noqa: BLE001 - Slack being down must never touch an incident
        return {"sent": False, "reason": type(e).__name__}


def _send(payload: dict, kind: str, ref: str) -> dict:
    row = {"kind": kind, "ref": ref, "at": round(time.time()), "text": payload.get("text", "")}
    if not ASYNC:
        row |= {"payload": payload, "result": {"sent": False, "reason": "not sent (tests)"}}
        sent.append(row)
        return row

    def go() -> None:
        row["result"] = _post(payload)
    sent.append(row)
    del sent[:-50]
    threading.Thread(target=go, daemon=True, name="slack").start()
    return row


def _once(g: Graph, action_id: str, field: str) -> bool:
    """Mark the fix as told (field = slack_proposed / slack_verified); False if it already was."""
    rows = g.write(f"""MATCH (a:Action {{id: $id}}) WHERE a.{field} IS NULL SET a.{field} = $at RETURN a.id AS id""",
                   {"id": action_id, "at": int(time.time())})
    return bool(rows)


def _live(g: Graph, incident_id: str) -> bool:
    return bool(g.read("MATCH (i:Incident {id: $id}) WHERE i.source = 'alertmanager' RETURN i.id AS id", {"id": incident_id}))


def _button(text: str, url: str, primary: bool = False) -> dict:
    b = {"type": "button", "text": {"type": "plain_text", "text": text}, "url": url}
    return b | ({"style": "primary"} if primary else {})


def _stamp(g: Graph, gate: dict) -> tuple[str, str]:
    """The one-line verdict, as the case file's stamp says it, and the evidence under it."""
    from . import flagsmith
    hit = flagsmith.guilty_flag(g, gate) if gate else None
    if hit:
        return f"Flag guilty: turn {hit['key']} {hit['arm']} off", hit["evidence"]
    verdict = (gate or {}).get("verdict")
    word = {"confirmed": "Cause confirmed", "not_confident": "Leading suspect, not proven", "cannot_prove": "The graph can't prove a cause"}
    return word.get(verdict, "Verdict"), (gate or {}).get("headline", "")


def proposal_message(g: Graph, incident_id: str, gate: dict, action: dict) -> dict:
    """The Slack message for a proposed fix (Block Kit, with a plain-text fallback)."""
    from . import flagsmith, tools
    inc = tools.get_incident(g, incident_id)
    word, evidence = _stamp(g, gate)
    cleared = [s for s in (gate.get("sweep") or []) if s.get("status") != "leader" and s.get("change")]
    flags_cleared = [r["key"] for s in cleared
                     for r in g.read("MATCH (c:Change {id: $id, kind: 'flag'}) RETURN c.key AS key", {"id": s["change"]}) if r["key"]]
    plan = (action.get("plan") or {}).get("change") or []
    preview = action.get("preview") or {}
    if isinstance(preview, str):
        try:
            preview = json.loads(preview)
        except ValueError:
            preview = {}
    try:
        owner = tools.who_owns(g, action.get("target") or "")
    except KeyError:
        owner = {}
    on_call = (owner.get("on_call") or {}).get("name") if isinstance(owner, dict) else None
    link = f"{app_url()}/app?incident={incident_id}&approve={action['id']}"
    key = g.read("MATCH (c:Change {id: $id}) RETURN c.key AS key", {"id": action.get("change_id")}) if action.get("change_id") else []
    fs_link = flagsmith.feature_link(key[0]["key"]) if key and key[0]["key"] and flagsmith.linked(g.tenant) else None
    lines = [f"*{word}*", evidence]
    if flags_cleared:
        lines.append(f"Cleared by {'its' if len(flags_cleared) == 1 else 'their'} own experiment: {', '.join(flags_cleared)}")
    if gate.get("total"):
        lines.append(f"{gate.get('passed')} of {gate.get('total')} checks pass")
    fix = [f"*Proposed fix* · {action.get('summary')}"] + [f"• {p}" for p in plan]
    if preview.get("summary"):
        fix.append(f"_{preview['summary']}_")
    test = g.read("""MATCH (a:Action {kind: 'diagnostic_split', status: 'proposed'})-[:FOR]->(:Incident {id: $i})
                      RETURN a.id AS id, a.summary AS summary LIMIT 1""", {"i": incident_id})
    if test:
        fix.append(f"_Not sure? {test[0]['summary']}: it halves the harm at once and proves or clears the flag._")
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"{incident_id} · {inc.get('title', '')}"[:150]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(x for x in lines if x)[:2900]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(fix)[:2900]}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text":
            f"Nothing changes until a person approves this exact plan: if the flag changes in Flagsmith first, approving is "
            f"refused and the plan is redone. {('On call: ' + on_call + '. ') if on_call else ''}Sent by Hypocenter."}]},
        {"type": "actions", "elements": [_button("Review and approve", link, primary=True)]
            + ([_button("Test it first", f"{app_url()}/app?incident={incident_id}&approve={test[0]['id']}")] if test else [])
            + ([_button("Open in Flagsmith", fs_link)] if fs_link else [])},
    ]
    return {"text": f"{incident_id}: {word}. Proposed fix: {action.get('summary')}. Review and approve: {link}", "blocks": blocks}


def outcome_message(g: Graph, action_id: str, how: str) -> dict:
    """The Slack message once a fix is stopped by a standing approval (how='standing') or verified (how='verified')."""
    a = g.read("""MATCH (a:Action {id: $id})-[:FOR]->(i:Incident)
                  RETURN a.summary AS summary, a.verification AS verification, a.flagsmith AS fs, i.id AS incident
                  LIMIT 1""", {"id": action_id})[0]
    fs = json.loads(a["fs"]) if a.get("fs") else {}
    served = fs.get("served") or {}
    lines = []
    if how == "diagnostic":
        head = f"{a['incident']}: the diagnostic split is in"
        lines.append(a["verification"] or "")
    elif how == "verified":
        head = f"{a['incident']} fixed and verified"
        if served:
            arm, n = max(served.items(), key=lambda kv: kv[1])
            lines.append(f"Did it land? {n} of {fs.get('sample') or sum(served.values())} users are served {arm}.")
        lines.append(f"Did it work? {a['verification'] or 'monitoring reports the alerts cleared'}.")
    elif how == "standing":
        head = f"{a['incident']}: stopped by a standing approval"
        lines.append(f"{a['summary']}. Inside the terms someone agreed to, so nobody was paged; Hypocenter checks it landed and worked.")
    link = f"{app_url()}/app?incident={a['incident']}"
    return {"text": f"{head}. {' '.join(lines)} {link}",
            "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{head}*\n" + "\n".join(lines)}},
                       {"type": "actions", "elements": [_button("Open the case file", link)]}]}


# --- the hooks: called where the verdict, the standing approval and the recovery already happen ------------------

def on_proposed(g: Graph, incident_id: str, gate: dict, action: dict) -> dict | None:
    if not enabled() or not _live(g, incident_id) or not _once(g, action["id"], "slack_proposed"):
        return None
    return _send(proposal_message(g, incident_id, gate, action), "proposed", action["id"])


def on_outcome(g: Graph, action_id: str, how: str) -> dict | None:
    if not enabled() or not action_id:
        return None
    inc = g.read("MATCH (:Action {id: $id})-[:FOR]->(i:Incident) RETURN i.id AS id LIMIT 1", {"id": action_id})
    if not inc or not _live(g, inc[0]["id"]) or not _once(g, action_id, f"slack_{how}"):
        return None
    return _send(outcome_message(g, action_id, how), how, action_id)


def status() -> dict:
    """For the header: on or off, and how the last message went. Never the address."""
    last = next((r for r in reversed(sent) if "result" in r), None)
    return {"enabled": enabled(), "sent": len(sent), "last": ({"kind": last["kind"], "ref": last["ref"], "at": last["at"],
                                                                "ok": last["result"].get("sent")} if last else None)}


if __name__ == "__main__":
    import sys
    if "--test" in sys.argv:
        if not enabled():
            raise SystemExit("set HYPOCENTER_SLACK_WEBHOOK to a Slack incoming webhook (https://hooks.slack.com/...)")
        r = _post({"text": f"Hypocenter is connected. Verdicts and fixes for live incidents will arrive here, with a link "
                           f"to approve them in {app_url()}/app."})
        print("sent" if r["sent"] else f"not sent: {r}")

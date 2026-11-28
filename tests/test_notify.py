"""Slack: a live incident's proposed fix is posted once, with the verdict and a link that lands on its approve button;
nothing is posted without a webhook or for the built-in history; the webhook's address goes nowhere but Slack."""
from fastapi.testclient import TestClient

from faultline import agent, connect, notify, tools

HOOK = "https://hooks.slack.test/hypocenter-test"       # a fake address: nothing leaves the machine (ASYNC off)


def _live(g, iid="INC-301"):
    g.write("MATCH (i:Incident {id: $id}) SET i.source = 'alertmanager'", {"id": iid})


def test_nothing_is_posted_without_a_webhook(fresh, monkeypatch):
    monkeypatch.delenv("HYPOCENTER_SLACK_WEBHOOK", raising=False)
    monkeypatch.setattr(notify, "ASYNC", False)
    _live(fresh)
    before = len(notify.sent)
    out = agent.investigate("kestrel", "INC-301")
    assert out.get("slack") is None and len(notify.sent) == before


def test_a_live_incidents_fix_is_posted_once_with_a_link_to_approve_it(fresh, monkeypatch):
    monkeypatch.setenv("HYPOCENTER_SLACK_WEBHOOK", HOOK)
    monkeypatch.setenv("HYPOCENTER_APP_URL", "https://hypocenter.example")
    monkeypatch.setattr(notify, "ASYNC", False)
    _live(fresh)
    out = agent.investigate("kestrel", "INC-301")
    row = out["slack"]
    action = next(a for a in tools.list_actions(fresh, "INC-301") if a["status"] == "proposed")
    assert row["kind"] == "proposed" and row["ref"] == action["id"]
    msg = row["payload"]
    link = f"https://hypocenter.example/app?incident=INC-301&approve={action['id']}"
    assert link in msg["text"]
    buttons = [e for b in msg["blocks"] if b["type"] == "actions" for e in b["elements"]]
    assert buttons[0]["url"] == link and buttons[0]["text"]["text"] == "Review and approve"
    body = " ".join(b["text"]["text"] for b in msg["blocks"] if b["type"] == "section")
    assert "C-5101" in body and "Proposed fix" in body and action["summary"] in body
    assert "Nothing changes until a person approves" in str(msg)
    assert HOOK not in str(msg)                                   # the address is where it goes, never what it says
    # once per fix: the same proposal isn't posted again
    assert notify.on_proposed(fresh, "INC-301", out["gate"], action) is None


def test_the_built_in_history_is_never_posted(fresh, monkeypatch):
    monkeypatch.setenv("HYPOCENTER_SLACK_WEBHOOK", HOOK)
    monkeypatch.setattr(notify, "ASYNC", False)
    out = agent.investigate("kestrel", "INC-302")                 # not opened by monitoring
    assert out.get("slack") is None


def test_a_verified_fix_is_posted_and_the_address_stays_secret(fresh, monkeypatch):
    monkeypatch.setenv("HYPOCENTER_SLACK_WEBHOOK", HOOK)
    monkeypatch.setattr(notify, "ASYNC", False)
    _live(fresh)
    agent.investigate("kestrel", "INC-301")
    aid = next(a["id"] for a in tools.list_actions(fresh, "INC-301") if a["status"] == "proposed")
    fresh.write("MATCH (a:Action {id: $id}) SET a.verification = 'INC-301: all alerts cleared'", {"id": aid})
    row = notify.on_outcome(fresh, aid, "verified")
    assert "fixed and verified" in row["payload"]["text"] and "all alerts cleared" in row["payload"]["text"]
    assert notify.on_outcome(fresh, aid, "verified") is None      # once
    with TestClient(__import__("faultline.api", fromlist=["app"]).app) as c:
        h = c.get("/api/health").json()
    assert h["slack"]["enabled"] is True and HOOK not in str(h)
    assert HOOK not in str(fresh.read("MATCH (n) RETURN properties(n) AS p"))
    assert "hidden" in connect._masked("HYPOCENTER_SLACK_WEBHOOK", HOOK)

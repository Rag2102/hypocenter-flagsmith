"""The hard cap on Claude tokens (faultline/budget.py): checked before every request, one ledger for every process."""
import subprocess
import sys

import pytest

from faultline import agent, budget


@pytest.fixture()
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("HYPOCENTER_CLAUDE_LEDGER", str(tmp_path / "usage.json"))
    monkeypatch.setenv("HYPOCENTER_CLAUDE_TOKENS", "20000")
    return tmp_path / "usage.json"


def test_a_request_that_would_go_over_the_cap_is_not_sent(ledger):
    assert budget.status()["used"] == 0
    assert budget.record({"input_tokens": 6000, "output_tokens": 3000, "cache_read_input_tokens": 1000}) == 10000
    budget.check(5000)                                           # 15,000 of 20,000: fine
    with pytest.raises(budget.BudgetReached, match="10,000 of 20,000"):
        budget.check(16000)                                      # a request reserving max_tokens would go over


def test_every_process_shares_one_ledger(ledger):
    code = "from faultline import budget; budget.record({'input_tokens': 7000, 'output_tokens': 500})"
    subprocess.run([sys.executable, "-c", code], check=True)    # another process: the watchdog, make live-run
    assert budget.status()["used"] == 7500 and budget.status()["requests"] == 1


def test_over_the_cap_the_offline_playbook_answers_and_says_why(fresh, ledger, monkeypatch):
    monkeypatch.setenv("HYPOCENTER_CLAUDE_TOKENS", "0")
    monkeypatch.setattr(agent, "claude_available", lambda: True)
    monkeypatch.setattr(agent, "_client", lambda: pytest.fail("no Claude client is even made over the cap"))
    out = agent.investigate("kestrel", "INC-302")
    assert out["mode"] != "claude" and "Claude token cap reached" in out["fallback_reason"]
    assert out["findings"]                                       # the investigation still answered

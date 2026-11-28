"""A hard cap on the Claude tokens Hypocenter spends, across every process, before any call is sent.

    HYPOCENTER_CLAUDE_TOKENS=2000000   # the cap (input, output and cached tokens together); 0 means Claude never runs
    HYPOCENTER_CLAUDE_LEDGER=...       # where the running total is kept (default data/claude-usage.json)

The live agents (with ANTHROPIC_API_KEY set) check the ledger before every request, reserving that request's
max_tokens, and add what the response used after it. Once a request would go over the cap it isn't sent: the agents
fall back to the offline playbook, and the case file says why. One ledger, behind a file lock, so the API, the
watchdog and `make live-run` share the same total. Tokens rather than dollars: no prices to go stale.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CAP = 2_000_000


class BudgetReached(RuntimeError):
    """The next Claude request would go over HYPOCENTER_CLAUDE_TOKENS."""


def cap() -> int:
    return int(os.environ.get("HYPOCENTER_CLAUDE_TOKENS", DEFAULT_CAP))


def _ledger() -> Path:
    return Path(os.environ.get("HYPOCENTER_CLAUDE_LEDGER") or ROOT / "data" / "claude-usage.json")


@contextmanager
def _locked():
    path = _ledger()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = json.loads(path.read_text()) if path.exists() else {"tokens": 0, "requests": 0, "since": int(time.time())}
            yield state
            path.write_text(json.dumps(state))
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def status() -> dict:
    with _locked() as s:
        return {"used": s["tokens"], "cap": cap(), "requests": s["requests"], "since": s["since"]}


def check(reserve: int) -> None:
    """Raise BudgetReached if a request that may use `reserve` more tokens would go over the cap."""
    with _locked() as s:
        if s["tokens"] + reserve > cap():
            raise BudgetReached(f"Claude token cap reached: {s['tokens']:,} of {cap():,} tokens used "
                                f"(HYPOCENTER_CLAUDE_TOKENS); the offline playbook answers until it is raised")


def record(usage) -> int:
    """Add a response's usage (an SDK usage object or a dict) to the running total. Returns the new total."""
    get = (lambda k: usage.get(k)) if isinstance(usage, dict) else (lambda k: getattr(usage, k, None))
    n = sum(int(get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                        "cache_creation_input_tokens"))
    with _locked() as s:
        s["tokens"] += n
        s["requests"] += 1
        return s["tokens"]

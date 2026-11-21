"""Kestrel's checkout path, small but real: checkout -> payments -> the payment provider.

One file, three roles (ROLE=checkout|payments|provider), stdlib HTTP plus the official Flagsmith SDK and
prometheus_client.

payments reads `new_payment_flow` for each shopper through the Flagsmith SDK (get_experiment_flag, which also records
the exposure). v1 uses the old provider client. v2 uses the new one, which has a real bug: a units typo in its timeout
(see NewProviderClient). Every request is counted on /metrics, so Prometheus sees what users see; checkout reports
`checkout_error` to Flagsmith for the shopper whose checkout failed, so Flagsmith's experiment sees it too.
"""
from __future__ import annotations

import json
import math
import os
import random
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

ROLE = os.environ.get("ROLE", "checkout")
PORT = int(os.environ.get("PORT", "8080"))
PAYMENTS = os.environ.get("PAYMENTS_URL", "http://payments:8080")
PROVIDER = os.environ.get("PROVIDER_URL", "http://provider:8080")
PROVIDER_TIMEOUT_MS = 3000          # the provider's documented p99.9 is under 2 s

REQUESTS = Counter(f"{ROLE}_requests_total", f"{ROLE} requests by outcome", ["outcome"])
LATENCY = Histogram(f"{ROLE}_request_seconds", f"{ROLE} request latency")
_flagsmith = None


def flagsmith():
    """One SDK client per process, remote evaluation, events on (exposures and checkout_error)."""
    global _flagsmith
    if _flagsmith is None:
        from flagsmith import EventProcessorConfig, Flagsmith
        api = os.environ["FLAGSMITH_API_URL"]                      # http://flagsmith.internal:8000/api/v1/
        _flagsmith = Flagsmith(environment_key=os.environ["FLAGSMITH_ENVIRONMENT_KEY"], api_url=api,
                               enable_events=True,
                               event_processor_config=EventProcessorConfig(events_api_url=api.rsplit("v1/", 1)[0],
                                                                           flush_interval_seconds=2))
    return _flagsmith


def post(url: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


class OldProviderClient:
    def charge(self, order: dict) -> dict:
        return post(f"{PROVIDER}/charge", order, timeout=PROVIDER_TIMEOUT_MS / 1000)


class NewProviderClient:
    """The v2 provider client: idempotency keys and a smaller payload. And the bug."""

    def charge(self, order: dict) -> dict:
        body = {**order, "idempotency_key": f"{order['user']}:{order['order_id']}"}
        # BUG: milliseconds to seconds is / 1000. This is 0.3 s, so every provider call slower than that times out.
        return post(f"{PROVIDER}/charge", body, timeout=PROVIDER_TIMEOUT_MS / 10000)


CLIENTS = {"v1": OldProviderClient(), "v2": NewProviderClient()}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code: int, body: dict | bytes, ctype: str = "application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/metrics":
            return self.reply(200, generate_latest(), CONTENT_TYPE_LATEST)
        if self.path == "/health":
            return self.reply(200, {"ok": True, "role": ROLE})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        t0 = time.monotonic()
        try:
            code, out = {"checkout": checkout, "payments": payments, "provider": provider}[ROLE](body)
        except Exception as e:                       # noqa: BLE001 - a failed request is an outcome, not a crash
            code, out = 500, {"error": f"{type(e).__name__}: {e}"[:200]}
        LATENCY.observe(time.monotonic() - t0)
        if ROLE != "provider":
            REQUESTS.labels("ok" if code < 400 else "error").inc()
        self.reply(code, out)


def checkout(body: dict) -> tuple[int, dict]:
    user = body["user"]
    # The pay button's label is A/B tested (checkout_copy_v2). It changes what the shopper reads, nothing else.
    copy = flagsmith().get_experiment_flag("checkout_copy_v2", identifier=user)
    label = copy.value if copy.enabled and copy.value else "Pay now"
    try:
        paid = post(f"{PAYMENTS}/pay", body, timeout=10)
        return 200, {"ok": True, "order_id": body["order_id"], "button": label, "payment": paid}
    except urllib.error.HTTPError as e:
        why = json.loads(e.read() or b"{}").get("error", str(e))
    except Exception as e:                           # noqa: BLE001
        why = f"{type(e).__name__}: {e}"
    flagsmith().track_event("checkout_error", identifier=user)   # Flagsmith's experiment metric
    return 502, {"error": f"payment failed: {why}"[:200]}


def payments(body: dict) -> tuple[int, dict]:
    flag = flagsmith().get_experiment_flag("new_payment_flow", identifier=body["user"])
    flow = flag.value if flag.enabled and flag.value in CLIENTS else "v1"
    try:
        return 200, {"flow": flow, **CLIENTS[flow].charge(body)}
    except Exception as e:                           # noqa: BLE001
        return 502, {"flow": flow, "error": f"provider: {type(e).__name__}: {e}"[:200]}


_rng = random.Random()
_rng_lock = threading.Lock()


def provider(body: dict) -> tuple[int, dict]:
    """A stand-in for the external payment provider: answers with a realistic, long-tailed latency
    (median about 0.22 s) and a rare error of its own."""
    with _rng_lock:
        wait = _rng.lognormvariate(math.log(0.22), 0.6)
        flaky = _rng.random() < 0.005
    time.sleep(min(wait, 2.5))
    if flaky:
        return 503, {"error": "provider unavailable"}
    return 200, {"charged": body.get("amount"), "latency_ms": round(wait * 1000)}


if __name__ == "__main__":
    print(f"{ROLE} on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

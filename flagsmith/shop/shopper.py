"""Shoppers: the only simulated part. Each one is a new identity with a random cart, checking out through the real
checkout service. CONCURRENCY workers, each one checkout after another, forever."""
from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
import uuid

CHECKOUT = os.environ.get("CHECKOUT_URL", "http://checkout:8080")
# Who shops: a country (with its currency) and a platform, sent as Flagsmith traits so segments can target them.
COUNTRIES = [("US", "USD", 45), ("IN", "INR", 20), ("GB", "GBP", 15), ("DE", "EUR", 12), ("JP", "JPY", 8)]
PLATFORMS = [("web", 50), ("ios", 30), ("android", 20)]
CONCURRENCY = int(os.environ.get("CONCURRENCY", "8"))
PAUSE = float(os.environ.get("PAUSE_S", "0.05"))
done = {"ok": 0, "error": 0}
lock = threading.Lock()


def shop(worker: int) -> None:
    rng = random.Random(worker)
    while True:
        country, currency, _ = rng.choices(COUNTRIES, weights=[c[2] for c in COUNTRIES])[0]
        platform = rng.choices(PLATFORMS, weights=[p[1] for p in PLATFORMS])[0][0]
        # prices in the shopper's currency: yen has no minor unit
        price = (lambda: f"{rng.randint(3, 300) * 100}") if currency == "JPY" else (lambda: f"{rng.randint(1, 199)}.{rng.randint(0, 99):02d}")
        cart = [{"sku": f"SKU-{rng.randint(100, 999)}", "price": price()} for _ in range(rng.randint(1, 4))]
        total = sum(float(i["price"]) for i in cart)
        body = {"user": f"shopper-{uuid.uuid4().hex[:12]}", "order_id": uuid.uuid4().hex[:10], "cart": cart,
                "amount": f"{total:.0f}" if currency == "JPY" else f"{total:.2f}", "currency": currency,
                "traits": {"country": country, "platform": platform}}
        req = urllib.request.Request(f"{CHECKOUT}/checkout", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15):
                outcome = "ok"
        except (urllib.error.URLError, OSError):
            outcome = "error"
        with lock:
            done[outcome] += 1
        time.sleep(PAUSE)


if __name__ == "__main__":
    for w in range(CONCURRENCY):
        threading.Thread(target=shop, args=(w,), daemon=True).start()
    while True:
        time.sleep(15)
        with lock:
            print(f"checkouts ok {done['ok']} failed {done['error']}", flush=True)

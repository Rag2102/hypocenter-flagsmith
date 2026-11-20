"""Tiny client for the local self-hosted Flagsmith used in the day-one checks.

Reads flagsmith/local-credentials.env (a localhost-only test account) and keeps the session token in memory.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _env() -> dict:
    out = {}
    for line in (HERE / "local-credentials.env").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


ENV = _env()
BASE = ENV["FS_URL"].rstrip("/")


class FS:
    def __init__(self, token: str | None = None, api_key: str | None = None):
        self.token, self.api_key = token, api_key

    def call(self, method: str, path: str, body=None, headers=None, raw=False):
        url = path if path.startswith("http") else f"{BASE}{path}"
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Api-Key {self.api_key}"
        elif self.token:
            h["Authorization"] = f"Token {self.token}"
        h |= headers or {}
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                txt = r.read().decode()
                return r.status, (txt if raw else (json.loads(txt) if txt else None))
        except urllib.error.HTTPError as e:
            txt = e.read().decode()
            try:
                return e.code, json.loads(txt)
            except Exception:
                return e.code, txt[:500]

    def get(self, p, **kw): return self.call("GET", p, **kw)
    def post(self, p, b=None, **kw): return self.call("POST", p, b, **kw)
    def put(self, p, b=None, **kw): return self.call("PUT", p, b, **kw)
    def patch(self, p, b=None, **kw): return self.call("PATCH", p, b, **kw)
    def delete(self, p, **kw): return self.call("DELETE", p, **kw)


def login() -> FS:
    fs = FS()
    st, r = fs.post("/api/v1/auth/login/", {"email": ENV["FS_EMAIL"], "password": ENV["FS_PASSWORD"]})
    if st != 200:
        st2, r2 = fs.post("/api/v1/auth/users/", {"email": ENV["FS_EMAIL"], "password": ENV["FS_PASSWORD"],
                                                  "re_password": ENV["FS_PASSWORD"], "first_name": "Hypo",
                                                  "last_name": "Center"})
        if st2 not in (200, 201):
            raise SystemExit(f"signup failed {st2}: {r2}")
        st, r = fs.post("/api/v1/auth/login/", {"email": ENV["FS_EMAIL"], "password": ENV["FS_PASSWORD"]})
    if st != 200 or "key" not in (r or {}):
        raise SystemExit(f"login failed {st}: {r}")
    fs.token = r["key"]
    return fs

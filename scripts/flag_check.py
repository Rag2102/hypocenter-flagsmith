#!/usr/bin/env python3
"""The flags a pull request touches, checked before it merges: ship, review or hold for each, with every reason.

    python scripts/flag_check.py --base origin/main
    python scripts/flag_check.py --diff my.patch --flags new_payment_flow=payments

It reads the diff, finds the flags in its changed lines (the flags Hypocenter knows, the ones in services.yml or
--flags, and any flag read through a Flagsmith SDK call: get_experiment_flag("x"), is_feature_enabled("x"),
getValue("x")...), and asks Hypocenter about each (POST /api/<tenant>/flagcheck): the pre-deploy check of the service
that reads it, the incidents the flag caused before, whether its experiment says its users fail right now, and whether
an open incident points at it.

It prints the answer, writes it to the job summary on GitHub Actions, and with GITHUB_TOKEN keeps one comment on the
pull request up to date. Exit 0 on ship or review, 1 on hold (STRICT=1: review too), 2 if Hypocenter couldn't answer.
HYPOCENTER_URL (default http://localhost:8090), TENANT (default kestrel), HYPOCENTER_TOKEN if the server wants one.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

MARK = "<!-- hypocenter-flag-check -->"
SDK = re.compile(r"\b(?:get_experiment_flag|get_feature_value|is_feature_enabled|get_flag|getValue|hasFeature|"
                 r"isFeatureEnabled|getFeatureValue|getFlag|is_enabled)\(\s*[\"']([A-Za-z0-9_.\-]{2,100})[\"']")
WORD = {"hold": "HOLD", "review": "REVIEW", "ship": "SHIP", "unknown": "UNKNOWN"}


def http(method: str, url: str, body=None, headers: dict | None = None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json", "Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            txt = r.read().decode()
            return r.status, (json.loads(txt) if txt else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:400]
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e)


def changed_lines(diff: str) -> list[tuple[str, int, str, str]]:
    """(file, line, '+' or '-', text) for every changed line of a unified diff."""
    out, path, new_line = [], None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            new_line = int(m.group(1)) if m else 0
        elif line.startswith("+") and not line.startswith("+++"):
            out.append((path, new_line, "+", line[1:]))
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            out.append((path, new_line, "-", line[1:]))
        elif not line.startswith("\\"):
            new_line += 1
    return [x for x in out if x[0] and x[0] != "/dev/null"]


def services_yml_flags(path: str) -> dict[str, str]:
    """The flags: section of services.yml (key: service), read without a YAML library."""
    out, inside = {}, False
    try:
        for line in open(path):
            if re.match(r"^flags:\s*$", line):
                inside = True
            elif inside and re.match(r"^\s+[A-Za-z0-9_.\-]+:\s*\S", line):
                k, v = line.strip().split(":", 1)
                out[k.strip()] = v.strip().strip("\"'")
            elif inside and line.strip() and not line.startswith((" ", "\t", "#")):
                inside = False
    except OSError:
        pass
    return out


def touched(lines, known: dict) -> dict[str, list[str]]:
    """Each flag the diff touches, with where: a known flag's name in a changed line, or any flag read through an SDK."""
    hits: dict[str, list[str]] = {}
    pats = {k: re.compile(rf"(?<![\w\-]){re.escape(k)}(?![\w\-])") for k in known}
    for path, n, sign, text in lines:
        names = {m.group(1) for m in SDK.finditer(text)} | {k for k, p in pats.items() if p.search(text)}
        for k in names:
            hits.setdefault(k, []).append(f"{path}:{n} ({'added' if sign == '+' else 'removed'})")
    return hits


def render(result: dict, hits: dict, url: str) -> str:
    rows = []
    for c in result["checks"]:
        rows.append(f"| `{c['flag']}` | {c['service'] or '?'} | **{WORD[c['decision']]}** | {c['headline']} |")
    out = [MARK, f"### Hypocenter: the flags this pull request touches: **{WORD[result['decision']]}**", "",
           "| Flag | Read by | Verdict | Why |", "|---|---|---|---|", *rows, ""]
    for c in result["checks"]:
        if not c["reasons"] and not hits.get(c["flag"]):
            continue
        out.append(f"<details><summary><code>{c['flag']}</code>: {len(c['reasons'])} reasons</summary>\n")
        for r in c["reasons"]:
            out.append(f"- **{r['level']}** {r['text']}")
        if c.get("first_step"):
            out.append(f"- **next** roll it out guarded, from {c['first_step']}% "
                       f"(Hypocenter's `guarded_rollout`: a Flagsmith experiment with a guardrail it watches)")
        for w in hits.get(c["flag"], [])[:6]:
            out.append(f"- touched at `{w}`")
        out.append("\n</details>\n")
    out.append(f"<sub>From the graph at {url}, tenant `{result['tenant']}`. Read-only: nothing was changed.</sub>")
    return "\n".join(out)


def comment(body: str) -> str | None:
    """Keep one comment on the pull request up to date (found by its marker)."""
    token, repo, event = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_EVENT_PATH")
    if not (token and repo and event):
        return None
    try:
        pr = (json.load(open(event)).get("pull_request") or {}).get("number")
    except (OSError, ValueError):
        return None
    if not pr:
        return None
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    st, rows = http("GET", f"{api}/repos/{repo}/issues/{pr}/comments?per_page=100", headers=h)
    mine = next((c for c in rows if MARK in (c.get("body") or "")), None) if st == 200 and isinstance(rows, list) else None
    if mine:
        st, _ = http("PATCH", f"{api}/repos/{repo}/issues/comments/{mine['id']}", {"body": body}, h)
    else:
        st, _ = http("POST", f"{api}/repos/{repo}/issues/{pr}/comments", {"body": body}, h)
    return f"comment on #{pr}: HTTP {st}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default=os.environ.get("BASE_REF", "origin/main"), help="diff against this ref (base...HEAD)")
    ap.add_argument("--diff", help="read the diff from this file instead of git")
    ap.add_argument("--flags", default=os.environ.get("FLAGS", ""), help="flag=service,... beyond what Hypocenter knows")
    ap.add_argument("--services", default="services.yml", help="services.yml with a flags: section, if there is one")
    ap.add_argument("--summary", default=os.environ.get("PR_TITLE", ""), help="what the change does (the PR title)")
    a = ap.parse_args()
    url = os.environ.get("HYPOCENTER_URL", "http://localhost:8090").rstrip("/")
    tenant = os.environ.get("TENANT", "kestrel")
    h = {"X-Hypocenter-Token": os.environ["HYPOCENTER_TOKEN"]} if os.environ.get("HYPOCENTER_TOKEN") else {}

    diff = open(a.diff).read() if a.diff else subprocess.run(
        ["git", "diff", "--unified=0", "--no-color", f"{a.base}...HEAD"], capture_output=True, text=True, check=True).stdout
    mapped = {k.strip(): v.strip() for k, v in (p.split("=", 1) for p in a.flags.split(",") if "=" in p)}
    mapped = {**services_yml_flags(a.services), **mapped}
    st, kn = http("GET", f"{url}/api/{tenant}/flags", headers=h)
    if st != 200:
        print(f"flag check: no answer from {url} ({st}: {kn})")
        return 2
    known = {**(kn.get("flags") or {}), **mapped}
    hits = touched(changed_lines(diff), known)
    if not hits:
        print("flag check: this pull request touches no flag Hypocenter knows, and reads none through a Flagsmith SDK call")
        return 0
    st, res = http("POST", f"{url}/api/{tenant}/flagcheck",
                   {"flags": sorted(hits), "summary": a.summary[:300], "services": {k: known[k] for k in hits if known.get(k)}}, h)
    if st != 200 or not isinstance(res, dict):
        print(f"flag check: Hypocenter answered {st}: {res}")
        return 2
    md = render(res, hits, url)
    print(f"{WORD[res['decision']]}: {', '.join(c['flag'] + ' ' + c['decision'] for c in res['checks'])}")
    for c in res["checks"]:
        print(f"  {c['flag']} ({c['service']}): {c['headline']}")
        for r in c["reasons"][:5]:
            print(f"    {r['level']:<6} {r['text']}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(md + "\n")
    posted = comment(md)
    if posted:
        print(posted)
    strict = os.environ.get("STRICT") == "1"
    return 1 if res["decision"] == "hold" or (strict and res["decision"] in ("review", "unknown")) else 0


if __name__ == "__main__":
    sys.exit(main())

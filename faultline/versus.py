"""Hypocenter against a fresh Claude agent, blind, on the same planted incidents.

    make versus          # the cases, and Hypocenter's answers through its real pipeline
                         # then each case's evidence goes to a fresh Claude agent (docs/versus/prompt.md), and
    make versus-score    # scores both against the planted truth: docs/versus/results.md

Twelve incidents on Northwind Search (web -> search-api -> ranking, index-db): two flags change minutes apart, each a
Flagsmith experiment whose results are scored by Flagsmith's own stats.py from simulated identities. One of them is
guilty, or neither is. The cases are the ones a person gets wrong under pressure: the harmless change is the newer
one; the buggy flag sits on the service users see; the data is still thin; something else broke while two flags
rolled out; a variant with no key, so Flagsmith recorded control only; a split broken by a variant whose failing users
never record their exposure (90% of them).

Claude gets what an on-call engineer would pull from Flagsmith and monitoring: the call graph, the flag change log, the
alerts, and each experiment's results exactly as Flagsmith's API returns them. No tools, no answer key. Hypocenter gets
the same incident as a real tenant: the changes, the experiment verdicts as its sync records them, the alerts through
its Alertmanager endpoint, then its investigation and its nine checks. The planted truth is written apart
(data/versus/truth.json) and only read by the scorer.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "versus"
TRUTH = ROOT / "data" / "versus" / "truth.json"
SERVICES = """name: Versus
services:
  - {name: web, team: frontend, tier: 1, exposed: true}
  - {name: search-api, team: search, tier: 1}
  - {name: ranking, team: search}
  - {name: index-db, team: search, kind: datastore}
calls:
  - web -> search-api
  - search-api -> ranking
  - search-api -> index-db
"""
DEEP, TOP = ("search_ranker", "search-api"), ("results_grid", "web")
#        id     kind            guilty  newer   guilty's effect (x, share, users/min, minutes)
CASES = [("c01", "timing trap", DEEP, TOP, (10, 0.20, 300, 6)),
         ("c02", "timing trap", DEEP, TOP, (40, 0.05, 300, 6)),
         ("c03", "timing trap", DEEP, TOP, (10, 0.50, 150, 5)),
         ("c04", "timing trap", DEEP, TOP, (20, 0.20, 600, 4)),
         ("c05", "flag on the symptom", TOP, DEEP, (10, 0.20, 300, 6)),
         ("c06", "flag on the symptom", TOP, DEEP, (30, 0.10, 300, 6)),
         ("c07", "thin data", DEEP, TOP, (3, 0.05, 100, 3)),
         ("c08", "thin data", DEEP, TOP, (4, 0.05, 80, 3)),
         ("c09", "something else broke", None, TOP, (1, 0.20, 300, 6)),
         ("c10", "something else broke", None, DEEP, (1, 0.50, 300, 6)),
         ("c11", "variant with no key", DEEP, TOP, (10, 0.20, 300, 6)),
         ("c12", "failures hidden from Flagsmith", DEEP, TOP, (10, 0.20, 300, 6))]
BASE = 0.01


def iso(t: float) -> str:
    return datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def results(engine, rng, flag: tuple, case: tuple) -> tuple[dict, float]:
    """One flag's experiment results as Flagsmith's API returns them, and its split."""
    cid, kind, guilty, _, (x, share, rate, minutes) = case
    is_guilty = guilty == flag
    if not is_guilty:
        x, share = 1, (0.5 if flag == TOP else 0.2)
    engine.share = share
    n_c, f_c, n_a, f_a = (int(c[0, -1]) for c in __import__("faultline.blame_eval", fromlist=["simulate"]).simulate(
        rng, 1, minutes, rate, share, BASE if kind != "something else broke" else 0.06, min(1.0, BASE * x)
        if kind != "something else broke" else 0.06))
    if is_guilty and kind == "failures hidden from Flagsmith":
        lost = rng.binomial(f_a, 0.9)
        n_a, f_a = n_a - lost, f_a - lost
    res = engine.result(n_c, f_c, n_a, f_a)
    if is_guilty and kind == "variant with no key":
        res = {"variants": {"control": res["variants"]["control"]}, "inference": {}}
    return {"metrics": [{"metric_id": 1, **res}], "srm_p_value": None}, share


def build(seed: int = 11) -> list[dict]:
    from . import blame_eval
    engine, rng = blame_eval.Engine(blame_eval.load_flagsmith_stats()), np.random.default_rng(seed)
    now = time.time()
    out = []
    for case in CASES:
        cid, kind, guilty, newer, _ = case
        t0 = now - 15 * 60
        first = guilty or (DEEP if newer == TOP else TOP)
        flags = {first: t0, newer: t0 + 60}            # the harmless one is the newer change
        exps = {}
        for flag in (DEEP, TOP):
            payload, share = results(engine, rng, flag, case)
            exps[flag[0]] = {"service": flag[1], "results": payload, "split": {"v2": share, "control": round(1 - share, 2)}}
        if kind == "something else broke":
            alerts = [("index-db", t0 + 150), ("search-api", t0 + 160), ("web", t0 + 175)]
        elif guilty == TOP:
            alerts = [("web", t0 + 90)]
        else:
            alerts = [("search-api", t0 + 90), ("web", t0 + 110)]
        out.append({"id": cid, "kind": kind, "truth": guilty[0] if guilty else None, "now": now,
                    "changes": [{"flag": f[0], "service": f[1], "at": at} for f, at in sorted(flags.items(), key=lambda x: x[1])],
                    "alerts": [{"service": s, "at": at} for s, at in alerts], "experiments": exps})
    return out


def packet(case: dict) -> dict:
    """What an on-call engineer pulls from Flagsmith and monitoring. No kind, no truth."""
    return {
        "incident": "web errors above 5%, paging now",
        "now": iso(case["now"]),
        "call_graph": ["web -> search-api", "search-api -> ranking", "search-api -> index-db"],
        "flag_changes": [{"flag": c["flag"], "service_that_reads_it": c["service"], "at": iso(c["at"]),
                          "change": f"Flagsmith experiment started: v2 for {case['experiments'][c['flag']]['split']['v2']:.0%}, "
                                    f"lower-is-better metric search_error"} for c in case["changes"]],
        "alerts": [{"service": a["service"], "starts_at": iso(a["at"]), "summary": f"{a['service']} 5xx above 5%"}
                   for a in case["alerts"]],
        "experiment_results": {f: {"split": e["split"], "flagsmith_results_payload": e["results"]}
                               for f, e in case["experiments"].items()},
    }


def hypocenter(case: dict) -> dict:
    """The same incident through Hypocenter's real pipeline, in a fresh tenant."""
    from . import agent, connect, flagsmith, ingest, tools
    from .db import Graph
    tenant = f"my_versus_{case['id']}"
    Graph(tenant).drop()
    connect.build_tenant(tenant, connect.load_services(SERVICES))
    g = Graph(tenant)
    for i, c in enumerate(case["changes"]):
        e = case["experiments"][c["flag"]]
        ingest.record_change(g, "flag", c["service"], f"{c['flag']}: experiment started, v2 for {e['split']['v2']:.0%}",
                             int(c["at"]), None, None, c["flag"], "off", f"on: v2 for {e['split']['v2']:.0%}", "high",
                             f"F-{9000 + i}")
        split = flagsmith.split_check(e["results"], e["split"])
        for arm in flagsmith.interpret(e["results"]["metrics"][0], split=split):
            flagsmith.record_experiment(g, exp_id=f"{case['id']}-{c['flag']}", key=c["flag"], service=c["service"],
                                        metric="search_error", arm=arm, as_of=int(case["now"]),
                                        split=f"v2 for {e['split']['v2']:.0%}", status="running", started_at=int(c["at"]))
    t = time.perf_counter()
    out = ingest.ingest_alertmanager(g, {"alerts": [{
        "status": "firing", "labels": {"alertname": "HighErrorRate", "service": a["service"], "severity": "critical"},
        "annotations": {"summary": f"{a['service']} 5xx above 5%"}, "startsAt": iso(a["at"]),
        "fingerprint": f"versus-{a['service']}"} for a in case["alerts"]]})
    iid = (out.get("opened") or [None])[0] or tools.list_incidents(g, None)[0]["id"]
    agent.investigate(tenant, iid)
    gate = tools.evidence_gate(g, iid)
    seconds = round(time.perf_counter() - t, 2)
    lead = next((s for s in gate.get("sweep") or [] if s["status"] == "leader"), None)
    key = None
    if lead and lead.get("change"):
        key = (g.read("MATCH (c:Change {id: $id}) RETURN c.key AS k", {"id": lead["change"]}) or [{}])[0].get("k")
    g9 = next((c for c in gate["checks"] if c["id"] == "G9"), {})
    answer = key if gate["verdict"] == "confirmed" else None
    return {"id": case["id"], "flag": answer, "proven": gate["verdict"] == "confirmed", "verdict": gate["verdict"],
            "leading": key, "g9": g9.get("detail", ""), "seconds": seconds}


def score(answers: dict, truth: dict) -> dict:
    """right: named the guilty flag (or none when none was); innocent: named a flag that wasn't it; held back: named
    nothing when a flag was guilty."""
    out = {"right": 0, "innocent": 0, "held_back": 0, "cases": {}}
    for cid, t in truth.items():
        a = (answers.get(cid) or {}).get("flag")
        r = "right" if a == t["truth"] else "innocent" if a else "held_back"
        out[r] += 1
        out["cases"][cid] = r
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("what", choices=["build", "score"])
    ap.add_argument("--seed", type=int, default=11)
    a = ap.parse_args()
    if a.what == "build":
        cases = build(a.seed)
        (OUT / "cases").mkdir(parents=True, exist_ok=True)
        TRUTH.parent.mkdir(parents=True, exist_ok=True)
        TRUTH.write_text(json.dumps({c["id"]: {"kind": c["kind"], "truth": c["truth"]} for c in cases}, indent=1))
        for c in cases:
            (OUT / "cases" / f"{c['id']}.json").write_text(json.dumps(packet(c), indent=1) + "\n")
        hyp = {c["id"]: hypocenter(c) for c in cases}
        (OUT / "hypocenter.json").write_text(json.dumps(hyp, indent=1) + "\n")
        for c in cases:
            h = hyp[c["id"]]
            print(f"{c['id']}  Hypocenter: {h['flag'] or '(none: ' + h['verdict'] + ', leading ' + str(h['leading']) + ')'}  {h['seconds']} s")
        return
    truth = json.loads(TRUTH.read_text())
    hyp = json.loads((OUT / "hypocenter.json").read_text())
    claude = json.loads((OUT / "claude.json").read_text())
    s_h, s_c = score(hyp, truth), score(claude, truth)
    lines = ["# Hypocenter and a fresh Claude agent, blind, on the same 12 incidents", "",
             "Made by `make versus` and `make versus-score` (faultline/versus.py). Claude: a fresh agent per case, "
             "no tools, given only the case's evidence (`docs/versus/cases/`) and the prompt in `docs/versus/prompt.md`; "
             "its answers are `docs/versus/claude.json`. Hypocenter: its real pipeline on the same incident.", "",
             "| | right | innocent flag named | held back |", "|---|---|---|---|",
             f"| Hypocenter | {s_h['right']} | {s_h['innocent']} | {s_h['held_back']} |",
             f"| Claude | {s_c['right']} | {s_c['innocent']} | {s_c['held_back']} |", "",
             "| case | kind | the truth | Hypocenter | Claude |", "|---|---|---|---|---|"]
    for cid, t in truth.items():
        h, c = hyp[cid], claude.get(cid) or {}
        hs = h["flag"] or f"none ({h['verdict'].replace('_', ' ')}, leading {h['leading']})"
        lines.append(f"| {cid} | {t['kind']} | {t['truth'] or 'none'} | {hs}: {s_h['cases'][cid]} | "
                     f"{c.get('flag') or 'none'} ({c.get('confidence', '?')}): {s_c['cases'][cid]} |")
    (OUT / "results.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[6:9]))


if __name__ == "__main__":
    main()

"""Two flags that break only together: the four groups of users, compared on live traffic.

Each flag's own experiment (check G9) asks whether *its* users fail more. That can't see two changes that are each
harmless and break only in combination: a new payment flow that is fine with the old pay button and fails with the
new one. Bisection tools find that by re-running a failing test against mixes of flags; Hypocenter has no test to
re-run, only users. So it splits the users four ways and compares them:

    both off · only A on · only B on · both on

Flagsmith decides who gets what at random and independently for each flag, so the four groups differ only in the two
flags. If only the "both on" group fails, the two break together; if "only A on" fails as much, A alone is the cause.

Where the groups come from:
  * when both flags are already partly rolled out (an experiment or a percentage on each), the four groups exist
    now, and `check` judges the incident with no write to Flagsmith at all;
  * when a flag is on for everyone, one group is empty. `propose` then offers a test, approved by a person like any
    change: each flag off for a random half of users (two independent Flagsmith percentage splits) for PAIR_S
    seconds. Every user keeps at least the old behaviour of one flag, so three quarters of them are out of harm's way
    while it runs if the pair is the cause. `finish` measures it, records the evidence, takes both splits down, and
    proposes the fix: one of the two flags off (the one that changed last), which is enough when they only break
    together.

The counts come from Prometheus: the app labels each request with the flags it was served,
    <service>_flag_requests_total{outcome="ok|error", flags="<flag_a>=on,<flag_b>=off"}
(HYPOCENTER_PROM_FLAGS overrides the query; {service} and {window} are filled in). Other flags in the label are
summed over.
"""
from __future__ import annotations

import json
import os
import random
import time
import urllib.parse
import urllib.request

from .db import Graph

PAIR_S = int(os.environ.get("HYPOCENTER_PAIR_S", "180"))     # how long the four-way split runs
SETTLE_S = 20                                                 # skipped at the start: the split reaching every app
SHARE = 50                                                    # % of users who get each flag off, independently
MIN_PER_GROUP = 40                                            # requests in each of the four groups, to judge at all
MARGIN = 0.02                                                 # a difference in failure rate smaller than this is noise
GROUPS = ((0, 0), (1, 0), (0, 1), (1, 1))                     # (a on, b on)
NAMES = {(0, 0): "both off", (1, 0): "only {a} on", (0, 1): "only {b} on", (1, 1): "both on"}


# --- the counts ------------------------------------------------------------------------------------------------------

def _prometheus() -> str:
    return (os.environ.get("HYPOCENTER_PROMETHEUS_URL") or "").rstrip("/")


def _query(service: str, window: int) -> str:
    tpl = os.environ.get("HYPOCENTER_PROM_FLAGS") or "sum by (flags, outcome) (increase({service}_flag_requests_total[{window}s]))"
    return tpl.format(service=service.replace("-", "_"), window=int(window))


def _vector(query: str, at: float) -> list[dict]:
    url = f"{_prometheus()}/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": f"{at:.3f}"})
    with urllib.request.urlopen(url, timeout=10) as r:
        body = json.loads(r.read())
    return (body.get("data") or {}).get("result") or []


def parse_flags(label: str) -> dict[str, bool]:
    """'checkout_copy_v2=on,new_payment_flow=off' -> {'checkout_copy_v2': True, 'new_payment_flow': False}"""
    out = {}
    for part in (label or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip().lower() in ("on", "1", "true", "v2", "yes")
    return out


def groups_from(series: list[dict], a: str, b: str) -> dict | None:
    """Prometheus series (labels flags and outcome) -> {(a_on, b_on): [errors, requests]}. None if a flag is unlabelled."""
    cells = {g: [0.0, 0.0] for g in GROUPS}
    seen = False
    for s in series:
        m = s.get("metric") or {}
        flags = parse_flags(m.get("flags", ""))
        if a not in flags or b not in flags:
            continue
        seen = True
        v = float(s["value"][1]) if s.get("value") else 0.0
        cell = cells[(int(flags[a]), int(flags[b]))]
        cell[1] += v
        if m.get("outcome") == "error":
            cell[0] += v
    return {k: (round(e), round(n)) for k, (e, n) in cells.items()} if seen else None


def counts(service: str, a: str, b: str, end: float, window: int) -> dict | None:
    """The four groups' (errors, requests) on `service` in the `window` seconds up to `end`, from Prometheus."""
    if not _prometheus() or window <= 0:
        return None
    try:
        return groups_from(_vector(_query(service, window), end), a, b)
    except Exception:       # noqa: BLE001 - no metrics is "can't judge", never a failed investigation
        return None


# --- the statistics --------------------------------------------------------------------------------------------------

def judge(cells: dict, a: str, b: str, draws: int = 20000, seed: int = 11) -> dict:
    """Which of the four groups fail. Each group's failure rate gets a Beta posterior; the verdict is

    together   only "both on" fails more: worse than both off and than each flag alone, while each flag alone
               is no worse than both off
    a / b      that flag alone makes users fail more, whatever the other does
    both       each flag alone makes users fail more (two separate causes)
    none       no group fails more than both off
    unclear    something fails more, but not clearly enough to say which
    too_few    a group has fewer than MIN_PER_GROUP requests
    """
    rates = {g: (cells[g][0] / cells[g][1] if cells[g][1] else None) for g in GROUPS}
    out = {"a": a, "b": b, "groups": {_name(g, a, b): {"errors": cells[g][0], "requests": cells[g][1],
                                                         "rate": rates[g]} for g in GROUPS}}
    if any(cells[g][1] < MIN_PER_GROUP for g in GROUPS):
        missing = [_name(g, a, b) for g in GROUPS if cells[g][1] < MIN_PER_GROUP]
        return {**out, "verdict": "too_few", "missing": missing}
    rng = random.Random(seed)
    worse = {"a": 0, "b": 0, "ab_vs_base": 0, "ab_vs_a": 0, "ab_vs_b": 0}
    excess = []
    for _ in range(draws):
        p = {g: rng.betavariate(cells[g][0] + 1, cells[g][1] - cells[g][0] + 1) for g in GROUPS}
        base, pa, pb, pab = p[(0, 0)], p[(1, 0)], p[(0, 1)], p[(1, 1)]
        worse["a"] += pa > base + MARGIN
        worse["b"] += pb > base + MARGIN
        worse["ab_vs_base"] += pab > base + MARGIN
        worse["ab_vs_a"] += pab > pa + MARGIN
        worse["ab_vs_b"] += pab > pb + MARGIN
        excess.append(pab - pa - pb + base)          # the interaction: what "both on" adds beyond the two alone
    chance = {k: v / draws for k, v in worse.items()}
    excess.sort()
    out["interaction"] = {"excess": excess[draws // 2], "ci_low": excess[int(0.025 * draws)],
                          "ci_high": excess[int(0.975 * draws)]}
    out["chance"] = {k: round(v, 4) for k, v in chance.items()}
    sure, clean = 0.975, 0.5
    a_bad, b_bad = chance["a"] >= sure, chance["b"] >= sure
    if (chance["ab_vs_base"] >= sure and chance["ab_vs_a"] >= sure and chance["ab_vs_b"] >= sure
            and chance["a"] < clean and chance["b"] < clean and out["interaction"]["ci_low"] > 0):
        verdict = "together"
    elif a_bad and b_bad:
        verdict = "both"
    elif a_bad and chance["b"] < clean:
        verdict = "a"
    elif b_bad and chance["a"] < clean:
        verdict = "b"
    elif max(chance.values()) < clean:
        verdict = "none"
    else:
        verdict = "unclear"
    return {**out, "verdict": verdict}


def _name(g: tuple, a: str, b: str) -> str:
    return NAMES[g].format(a=a, b=b)


def describe(v: dict) -> str:
    a, b = v["a"], v["b"]
    pct = lambda x: "?" if x is None else "under 0.1%" if x < 0.001 else f"{x:.1%}"
    if v["verdict"] == "too_few":
        return (f"{a} and {b}: not enough traffic in every group to tell whether they break together "
                f"(too few requests: {', '.join(v['missing'])}).")
    rows = "; ".join(f"{k} {pct(x['rate'])} of {x['requests']:,}" for k, x in v["groups"].items())
    head = f"{a} × {b}, failure rate by group: {rows}."
    return head + {
        "together": f" They break only together: each alone is no worse than neither, and both on fails more than "
                    f"either. Turning off one of them is enough.",
        "both": " Each flag alone makes users fail more: two separate causes, and each needs its fix.",
        "a": f" {a} alone is the cause: its users fail more whether or not they have {b}. {b} is cleared.",
        "b": f" {b} alone is the cause: its users fail more whether or not they have {a}. {a} is cleared.",
        "none": " No group fails more than the users with neither: neither flag, alone or together, explains it.",
        "unclear": " Something fails more, but not clearly enough to say which flag or pair: it needs more traffic.",
    }[v["verdict"]]


# --- the incident ----------------------------------------------------------------------------------------------------

def pair(g: Graph, gate: dict | None) -> dict | None:
    """The two flag changes an incident could be about: the flag changes among the judge's suspects (leader first,
    then the most recent), on the tenant linked to Flagsmith. None if fewer than two."""
    from . import flagsmith
    if not gate or not flagsmith.linked(g.tenant):
        return None
    ids = [s["change"] for s in gate.get("sweep") or [] if s.get("change")]
    if len(ids) < 2:
        return None
    rows = g.read("""MATCH (c:Change)-[:CHANGED]->(s:Service) WHERE c.id IN $ids AND c.kind = 'flag' AND c.key IS NOT NULL
                     RETURN c.id AS id, c.key AS key, s.name AS service, c.at AS at""", {"ids": ids})
    by_id = {r["id"]: r for r in rows}
    flags = [by_id[i] for i in ids if i in by_id]
    seen, uniq = set(), []
    for f in flags:                      # one change per flag
        if f["key"] not in seen:
            seen.add(f["key"])
            uniq.append(f)
    if len(uniq) < 2:
        return None
    x, y = uniq[0], uniq[1]
    newer = x if (x["at"] or 0) >= (y["at"] or 0) else y
    return {"a": x, "b": y, "newer": newer}


def _symptom(g: Graph, incident_id: str) -> str:
    return g.read("MATCH (:Incident {id: $i})-[:SYMPTOM_ON]->(s:Service) RETURN s.name AS s", {"i": incident_id})[0]["s"]


def since_both(p: dict, now: float | None = None) -> int:
    """The window to count: since the later of the two flag changes (before it, the four groups didn't all exist, and
    the traffic may be another story), at least 60 s and at most an hour; 10 minutes if the times are unknown."""
    now = time.time() if now is None else now
    later = max(p["a"].get("at") or 0, p["b"].get("at") or 0)
    if not later or later > now:
        return 600
    return int(min(3600, max(60, now - later)))


def check(g: Graph, incident_id: str, gate: dict | None = None, window: int | None = None) -> dict:
    """Read-only: the four groups as they stand now, from the app's labelled metrics. Writes nothing anywhere."""
    from . import tools
    if gate is None:
        gate = tools.evidence_gate(g, incident_id)
    p = pair(g, gate)
    if not p:
        return {"incident": incident_id, "verdict": "no_pair", "summary": "Fewer than two flag changes among the suspects."}
    a, b = p["a"]["key"], p["b"]["key"]
    sym = _symptom(g, incident_id)
    window = window or since_both(p)
    cells = counts(sym, a, b, time.time(), window)
    if cells is None:
        return {"incident": incident_id, "a": a, "b": b, "verdict": "no_metrics",
                "summary": f"No per-flag counts for {sym} (the app labels {sym}_flag_requests_total with the flags it served)."}
    v = judge(cells, a, b)
    return {"incident": incident_id, "service": sym, **v, "summary": describe(v), "newer": p["newer"]["key"],
            "source": "live traffic", "window_s": window}


def record(g: Graph, incident_id: str, v: dict, source: str) -> None:
    """The result in the graph, on the incident: (:Interaction)-[:FOR]->(:Incident)."""
    g.write("""MATCH (i:Incident {id: $inc})
               MERGE (x:Interaction {id: $id})
               SET x.a = $a, x.b = $b, x.verdict = $v, x.summary = $s, x.groups = $groups, x.source = $src, x.at = $at
               MERGE (x)-[:FOR]->(i)""",
            {"inc": incident_id, "id": f"PAIR-{incident_id}-{v['a']}-{v['b']}", "a": v["a"], "b": v["b"],
             "v": v["verdict"], "s": describe(v), "groups": json.dumps(v.get("groups")), "src": source, "at": int(time.time())})


def fix_for(g: Graph, incident_id: str, p: dict, v: dict) -> dict | None:
    """When they break only together: turn off the flag that changed last; the other can stay."""
    from . import tools
    if v["verdict"] != "together":
        return None
    off, keep = p["newer"], (p["b"] if p["newer"]["key"] == p["a"]["key"] else p["a"])
    return tools.propose_action(
        g, incident_id, "disable_flag", off["service"], f"Turn off {off['key']} on {off['service']}",
        change_id=off["id"],
        reason=f"{off['key']} and {keep['key']} break only together: users with one of them fail no more than users with "
               f"neither. Turning off {off['key']} (the later change) is enough; {keep['key']} can stay on.")


def after_verdict(g: Graph, incident_id: str, gate: dict) -> dict | None:
    """Called after each verdict when the incident is about two flag changes. The four groups, when they exist, are
    always judged (read-only): a pair that breaks only together also shows up in each flag's own experiment, since
    some of each flag's users have the other flag too, so a convicted flag doesn't rule a pair out. The four-way
    *test* (a write) is offered only when the groups don't exist yet and neither flag is convicted on its own."""
    from . import flagsmith
    p = pair(g, gate)
    if not p:
        return None
    v = check(g, incident_id, gate)
    if v["verdict"] not in ("no_metrics", "no_pair", "too_few"):
        record(g, incident_id, v, "live traffic")
        fix = fix_for(g, incident_id, p, v)
        return {**v, **({"fix": fix["id"]} if fix else {})}
    convicted = any(x.get("verdict") == "worse" for f in (p["a"], p["b"])
                    for x in flagsmith.experiment_verdicts(g, f["service"], f["key"]))
    if v["verdict"] == "too_few" and not convicted and not flagsmith.cfg()["read_only"]:
        test = propose(g, incident_id, p)
        return {**v, **({"test": test["id"]} if test else {})}
    return v


# --- the four-way test (approved by a person) ------------------------------------------------------------------------

def propose(g: Graph, incident_id: str, p: dict) -> dict | None:
    from . import tools
    a, b = p["a"]["key"], p["b"]["key"]
    return tools.propose_action(
        g, incident_id, "interaction_split", p["newer"]["service"],
        f"Test whether {a} and {b} break only together: each off for a random {SHARE}% of users for {PAIR_S // 60} minutes",
        change_id=p["newer"]["id"],
        reason=f"Neither flag's own evidence convicts it, and they changed together. Two independent splits make four "
               f"groups (neither, only {a}, only {b}, both); if only 'both' fails, they break together and turning off "
               f"one is enough. Three quarters of users are out of harm's way while it runs.")


def start(g: Graph, action_id: str) -> dict:
    """An approved four-way test: each flag off for a random half, independently, and the window."""
    from . import flagsmith, tools
    row = g.read("MATCH (a:Action {id: $id})-[:FOR]->(i:Incident) RETURN i.id AS inc", {"id": action_id})[0]
    p = pair(g, tools.evidence_gate(g, row["inc"]))
    if not p:
        raise ValueError("the incident no longer has two flag changes to test")
    outs = {f["key"]: flagsmith.split_off(f["key"], SHARE, row["inc"]) for f in (p["a"], p["b"])}
    now = time.time()
    d = {"a": p["a"]["key"], "b": p["b"]["key"], "incident": row["inc"], "symptom": _symptom(g, row["inc"]),
         "share": SHARE, "started": round(now), "until": round(now + PAIR_S),
         "segments": {k: o.get("segment") for k, o in outs.items()},
         "applied": all(o.get("applied") for o in outs.values()),
         "how": "; ".join(f"{k}: {o.get('how') or o.get('reason') or ''}" for k, o in outs.items())}
    g.write("""MATCH (a:Action {id: $id}) SET a.pair = $d, a.applied = $ap, a.applied_detail = $how, a.verification = $v""",
            {"id": action_id, "d": json.dumps(d), "ap": "APPLIED" if d["applied"] else "NOT_APPLIED", "how": d["how"],
             "v": f"measuring until {time.strftime('%H:%M:%S', time.gmtime(d['until']))} UTC" if d["applied"] else None})
    if not d["applied"]:                 # half a split is no test: put back whatever went in
        for k, o in outs.items():
            if o.get("applied"):
                flagsmith.split_remove(k, o.get("segment"))
    return d


def due(g: Graph) -> list[str]:
    rows = g.read("MATCH (a:Action {kind: 'interaction_split', status: 'executed'}) WHERE a.pair IS NOT NULL "
                  "AND a.verified IS NULL RETURN a.id AS id, a.pair AS d")
    return [r["id"] for r in rows if json.loads(r["d"]).get("applied") and time.time() >= json.loads(r["d"])["until"]]


def finish(g: Graph, action_id: str) -> dict:
    """Measure the four groups over the window, record the result, take both splits down, propose the fix."""
    from . import flagsmith, tools
    d = json.loads(g.read("MATCH (a:Action {id: $id}) RETURN a.pair AS d", {"id": action_id})[0]["d"])
    cells = counts(d["symptom"], d["a"], d["b"], d["until"], PAIR_S - SETTLE_S)
    v = judge(cells, d["a"], d["b"]) if cells else {"a": d["a"], "b": d["b"], "verdict": "too_few",
                                                      "missing": ["all four (no per-flag counts from Prometheus)"],
                                                      "groups": {}}
    for k, seg in (d.get("segments") or {}).items():
        flagsmith.split_remove(k, seg)
    record(g, d["incident"], v, "four-way split")
    said = describe(v)
    g.write("MATCH (a:Action {id: $id}) SET a.verified = $ok, a.verification = $t, a.pair = $d",
            {"id": action_id, "ok": v["verdict"] == "together", "t": said, "d": json.dumps({**d, "result": v})})
    out = {"action": action_id, "verdict": v["verdict"], "summary": said}
    p = pair(g, tools.evidence_gate(g, d["incident"]))
    if p:
        fix = fix_for(g, d["incident"], p, v)
        if fix:
            out["fix"] = fix["id"]
    return out

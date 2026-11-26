"""How often does Hypocenter blame an innocent flag? Simulated experiments, scored by Flagsmith's own statistics code.

    make blame-eval                                   # ~22,000 simulated experiments, a few minutes
    docker compose run --rm --no-deps app python -m faultline.blame_eval --n 100   # quicker

Hypocenter blames a flag only when the flag's Flagsmith experiment says its users fail more (G9), and its watchdog
pages a person when a running canary's experiment says so. Both rest on one question: what Flagsmith's numbers say
at the moment Hypocenter reads them. This eval simulates those numbers and asks it, thousands of times, with:

  - Flagsmith's own engine: `experimentation/stats.py` from the flagsmith/flagsmith image, loaded at run time (make
    blame-eval copies it into data/, which git ignores). Its results floor and lower-is-better flip are the ten lines
    of `_infer_treatment` in Flagsmith's services.py, mirrored below because that file needs Django.
  - Hypocenter's own code: `flagsmith.interpret` turns each result into worse / no_difference / not_enough_data,
    including its fallback when Flagsmith gives no inference, and the watchdog's real timing (first look once the
    experiment is MIN_AGE_S old, then one refresh every REFRESH_S, Flagsmith's limit).

Identities arrive at random (Poisson, per minute); each lands in the flag's variant with the rollout's share and fails
at least once with its arm's probability: the 0/1 "occurrence" metric Flagsmith uses for an error event.

Three situations:
  canary     a harmless flag (both arms fail alike) rolled out and watched for an hour. Does the watchdog page anyone?
  incident   two flags changed minutes apart; one has a real bug. Which does each rule blame when the incident opens?
  elsewhere  two harmless flags changed, then something else broke everyone's checkout. Is either flag blamed?
  lost       a buggy variant whose failing users crash before their exposure is recorded. Is the guilty flag cleared?

Every reading also gets the sample ratio check (flagsmith.split_check) against the rollout's split, as live.

The graph steps (G1 to G8: timing, the call path, rivals) are measured separately by `python -m faultline.eval`.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import time
from pathlib import Path

import numpy as np

from . import flagsmith, watchdog
from .watchdog import MIN_AGE_S, REFRESH_S

STATS_PATH = Path(os.environ.get("FLAGSMITH_STATS", "data/flagsmith-engine/stats.py"))
# Flagsmith's results floor (experimentation/constants.py): no inference below these, per variant
MIN_IDENTITIES, MIN_CONVERSIONS = 50, 5
HOUR = 60                                   # minutes the canary is watched

SHARES = (0.05, 0.20, 0.50)                 # the flag's rollout
TRAFFIC = (100, 500, 1500)                  # identities a minute reaching the service
BASE = (0.005, 0.01, 0.02)                  # how often a user fails without the flag
GUILTY_X = (3, 10, 40)                      # how many times more often the buggy variant's users fail


def load_flagsmith_stats():
    if not STATS_PATH.exists():
        raise SystemExit(f"{STATS_PATH} is missing: run `make blame-eval`, which copies Flagsmith's stats.py from "
                         f"the flagsmith/flagsmith image")
    spec = importlib.util.spec_from_file_location("flagsmith_stats", STATS_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Engine:
    """Flagsmith's results for one lower-is-better 0/1 metric, as its API returns them, then Hypocenter's reading."""

    def __init__(self, stats):
        self.stats = stats
        self.fallbacks = 0

    def result(self, n_c, f_c, n_a, f_a) -> dict:
        S = self.stats
        c, t = S.VariantStats(n_c, f_c, f_c), S.VariantStats(n_a, f_a, f_a)
        inf = None
        # Flagsmith's _infer_treatment: the floor, compare_to_control, then the flip for lower-is-better
        if min(n_c, n_a) >= MIN_IDENTITIES and min(f_c, f_a) >= MIN_CONVERSIONS:
            got = S.compare_to_control(c, t)
            if got is not None:
                inf = {"lift": got.lift, "ci_low": got.ci_low, "ci_high": got.ci_high,
                       "chance_to_win": 1.0 - got.chance_to_win}
        return {"variants": {"control": {"n": n_c, "sum": f_c, "sum_squares": f_c},
                             "v2": {"n": n_a, "sum": f_a, "sum_squares": f_a}},
                "inference": {"v2": inf}}

    share: float | None = None      # the experiment's split (the flag's rollout), for the sample ratio check

    def reading(self, n_c, f_c, n_a, f_a, check_split: bool = True, require_interval: bool = True) -> dict:
        res = self.result(int(n_c), int(f_c), int(n_a), int(f_a))
        split = (flagsmith.split_check({"metrics": [res]}, {"v2": self.share, "control": 1 - self.share})
                 if check_split and self.share else None)
        arm = flagsmith.interpret(res, split=split, require_interval=require_interval)[0]
        if arm.get("computed_by") == "hypocenter":
            self.fallbacks += 1
        return arm

    def verdict(self, *counts, check_split: bool = True, require_interval: bool = True) -> str:
        return self.reading(*counts, check_split=check_split, require_interval=require_interval)["verdict"]


def simulate(rng, n, minutes, rate, share, p_c, p_a):
    """Cumulative counts per minute for n experiments: (n_c, f_c, n_a, f_a), each shaped (n, minutes)."""
    arrivals = rng.poisson(rate, (n, minutes))
    n_a = rng.binomial(arrivals, share)
    n_c = arrivals - n_a
    f_a, f_c = rng.binomial(n_a, p_a), rng.binomial(n_c, p_c)
    return tuple(np.cumsum(x, axis=1) for x in (n_c, f_c, n_a, f_a))


def watchdog_looks(minutes: int) -> list[int]:
    """The minutes at which the watchdog reads fresh results: once the experiment is MIN_AGE_S old, then every
    REFRESH_S (it reads every tick, but between refreshes Flagsmith returns the same results)."""
    first = max(1, -(-MIN_AGE_S // 60))
    return list(range(first, minutes + 1, max(1, REFRESH_S // 60)))


def at(counts, i, m):
    return tuple(x[i, m - 1] for x in counts)


# flat: Flagsmith's 5% read afresh at every look (before 26 Nov); spent: watchdog.page_bar, the 5% spent over the
# looks; now: that, and "worse" only once the 95% interval is clear of zero (flagsmith.interpret, 26 Nov evening)
RULES = ("flat", "spent", "now")
LABELS = {"flat": "Flagsmith's 5% at every look", "spent": "the 5% spent over the looks", "now": "that, and the interval clear of 0"}


def acts(rule: str, arm: dict, k: int, total: float | None = None) -> bool:
    """Would the watchdog page (total None) or autostop (total AUTOSTOP_CHANCE) on this reading at look k?"""
    if rule in ("spent", "now"):
        return watchdog.clears_bar(arm, k, total)
    if total is None:
        return arm["verdict"] == "worse"
    return arm["verdict"] == "worse" and arm["chance_to_win"] is not None and arm["chance_to_win"] < total


def watch(engine, cnt, i, minutes, rule):
    """The watchdog over one simulated experiment: (minute it pages at, minute it would autostop at), None if never.
    The autostop is tried when it pages (a standing approval reads AUTOSTOP_CHANCE then) and at each later look."""
    page = stop = None
    for m in watchdog_looks(minutes):
        arm = engine.reading(*at(cnt, i, m), require_interval=rule == "now")
        k = watchdog.look(m * 60, arm)                # the watchdog's own count: from the first look that could judge
        if page is None and acts(rule, arm, k):
            page = m
            if arm["chance_to_win"] is not None and arm["chance_to_win"] < flagsmith.AUTOSTOP_CHANCE:
                stop = m
                break
        elif page is not None and acts(rule, arm, k, flagsmith.AUTOSTOP_CHANCE):
            stop = m
            break
    return page, stop


def canary(engine, rng, n) -> dict:
    """A harmless flag watched for an hour: how often the watchdog pages someone about it, and how often it would be
    stopped on a standing approval, under each rule; against reading Flagsmith's verdict once, at the end."""
    rows, tot = [], {r: {"paged": 0, "stopped": 0} for r in RULES}
    once_all, tot_broken = 0, [0]
    for share in SHARES:
        for rate in TRAFFIC:
            for base in BASE:
                engine.share = share
                cnt = simulate(rng, n, HOUR, rate, share, base, base)
                broken = sum(engine.verdict(*at(cnt, i, HOUR)) == "broken_split" for i in range(n))
                tot_broken[0] += broken
                row = {"share": share, "rate": rate, "base": base, "n": n}
                for r in RULES:
                    got = [watch(engine, cnt, i, HOUR, r) for i in range(n)]
                    row[f"paged_{r}"] = sum(p is not None for p, _ in got) / n
                    row[f"stopped_{r}"] = sum(s is not None for _, s in got) / n
                    tot[r]["paged"] += sum(p is not None for p, _ in got)
                    tot[r]["stopped"] += sum(s is not None for _, s in got)
                once = sum(engine.verdict(*at(cnt, i, HOUR), require_interval=False) == "worse" for i in range(n))
                row["once_at_end"], once_all = once / n, once_all + once
                rows.append(row)
    total = n * len(rows)
    return {"looks": len(watchdog_looks(HOUR)), "experiments": total, "once_at_end": once_all / total,
            **{f"paged_{r}": tot[r]["paged"] / total for r in RULES},
            **{f"stopped_{r}": tot[r]["stopped"] / total for r in RULES}, "broken_split": tot_broken[0] / total,
            "cells": rows}


def incident(engine, rng, n) -> dict:
    """Two flags changed minutes apart, one with a real bug. The incident is read 2, 5 or 10 minutes after the second
    change. Rules: blame the newest change (what a timing-only kill switch does); Hypocenter's G9 on each flag."""
    blank = lambda: {"right": 0, "innocent": 0, "both": 0, "timing_only": 0, "nothing": 0}  # noqa: E731
    out = {"newest": {"right": 0, "innocent": 0}, "hypocenter": blank(), "hypocenter_5pct": blank(),
           "watchdog_minutes": {r: [] for r in RULES}, "watchdog_stopped": {r: 0 for r in RULES},
           "experiments": 0, "cells": []}
    for share in SHARES:
        for rate in TRAFFIC:
            for x in GUILTY_X:
                base = 0.01
                engine.share = share
                gap = rng.choice([-5, -4, -3, -2, -1, 1, 2, 3, 4, 5], n)   # minutes from the guilty change to the decoy's
                read = rng.choice([2, 5, 10], n)           # minutes after the later change the incident is read
                g = simulate(rng, n, 30, rate, share, base, min(1.0, base * x))
                d = simulate(rng, n, 30, rate, share, base, base)
                cell = {"share": share, "rate": rate, "x": x, "n": n, "right": 0, "innocent": 0}
                for i in range(n):
                    t_g, t_d = max(0, -gap[i]), max(0, gap[i])   # experiment ages count from each change
                    now = max(t_g, t_d) + read[i]
                    newest_is_guilty = gap[i] < 0               # the decoy changed first
                    out["newest"]["right" if newest_is_guilty else "innocent"] += 1
                    for key, need in (("hypocenter", True), ("hypocenter_5pct", False)):
                        vg = engine.verdict(*at(g, i, now - t_g), require_interval=need)
                        vd = engine.verdict(*at(d, i, now - t_d), require_interval=need)
                        h = out[key]
                        if vg == "worse" and vd == "worse":
                            h["both"] += 1
                        elif vg == "worse":
                            h["right"] += 1
                            cell["right"] += key == "hypocenter"
                        elif vd == "worse":
                            h["innocent"] += 1
                            cell["innocent"] += key == "hypocenter"
                        elif {"not_enough_data", "leaning_worse", "broken_split"} & {vg, vd}:
                            h["timing_only"] += 1               # G9 passes on timing and path evidence, and says so
                        else:
                            h["nothing"] += 1                   # both cleared by their experiments
                    # the watchdog on the guilty canary alone: minutes from its rollout to the first page, per rule
                    for r in RULES:
                        page, stop = watch(engine, g, i, 30, r)
                        out["watchdog_minutes"][r].append(page)
                        out["watchdog_stopped"][r] += stop is not None
                out["cells"].append(cell)
                out["experiments"] += 2 * n
    trials = len(out["watchdog_minutes"]["flat"])
    out["trials"] = trials
    out["watchdog"] = {}
    for r in RULES:
        caught = [m for m in out["watchdog_minutes"][r] if m is not None]
        out["watchdog"][r] = {"caught_in_30_min": len(caught) / trials, "stopped_in_30_min": out["watchdog_stopped"][r] / trials,
                              "median_minutes": float(np.median(caught)) if caught else None}
    del out["watchdog_minutes"], out["watchdog_stopped"]
    return out


def elsewhere(engine, rng, n) -> dict:
    """Two harmless flags rolled out, then a cause that isn't a flag raises everyone's failures alike (base 1% to 6%)
    from the second change on. Read 2, 5 or 10 minutes later. The newest change is always the wrong answer here."""
    flags_blamed = timing_only = trials = blamed_5pct = 0
    for share in SHARES:
        engine.share = share
        for rate in TRAFFIC:
            gap = rng.integers(0, 6, n)
            read = rng.choice([2, 5, 10], n)
            for i in range(n):
                # before the outage both arms fail at 1%; after it at 6%: one simulation per phase, summed
                before_a = simulate(rng, 1, gap[i] or 1, rate, share, 0.01, 0.01) if gap[i] else None
                after_a = simulate(rng, 1, read[i], rate, share, 0.06, 0.06)
                after_b = simulate(rng, 1, read[i], rate, share, 0.06, 0.06)
                a = [after_a[j][0, -1] + (before_a[j][0, -1] if before_a else 0) for j in range(4)]
                b = [after_b[j][0, -1] for j in range(4)]
                va, vb = engine.verdict(*a), engine.verdict(*b)
                flags_blamed += "worse" in (va, vb)
                timing_only += "worse" not in (va, vb) and bool({"not_enough_data", "leaning_worse", "broken_split"} & {va, vb})
                blamed_5pct += "worse" in (engine.verdict(*a, require_interval=False), engine.verdict(*b, require_interval=False))
                trials += 1
    return {"trials": trials, "experiments": 2 * trials, "newest_blamed": 1.0, "hypocenter_blamed": flags_blamed / trials,
            "hypocenter_blamed_5pct": blamed_5pct / trials, "timing_only": timing_only / trials}


LOST = 0.9          # of the buggy variant's failing users, the share that crash before their exposure is recorded


def lost_exposures(engine, rng, n) -> dict:
    """A buggy variant whose failing users mostly crash before Flagsmith records that they saw it (an exposure sent
    after the call that fails, or batched and lost with the process). They vanish from the experiment: the variant
    looks healthy, and without the sample ratio check its experiment clears the guilty flag. Read 10 minutes in."""
    out = {"trials": 0, "cleared_without_check": 0, "blamed_without_check": 0, "cleared_with_check": 0, "broken_split": 0,
           "blamed_with_check": 0}
    for share in SHARES:
        engine.share = share
        for rate in TRAFFIC:
            for x in (10, 40):
                arrivals = rng.poisson(rate, (n, 10)).sum(axis=1)
                n_a = rng.binomial(arrivals, share)
                n_c = arrivals - n_a
                f_a = rng.binomial(n_a, min(1.0, 0.01 * x))
                f_c = rng.binomial(n_c, 0.01)
                lost = rng.binomial(f_a, LOST)
                for i in range(n):
                    counts = (n_c[i], f_c[i], n_a[i] - lost[i], f_a[i] - lost[i])
                    before, after = engine.verdict(*counts, check_split=False), engine.verdict(*counts)
                    out["cleared_without_check"] += before == "no_difference"
                    out["blamed_without_check"] += before == "worse"
                    out["cleared_with_check"] += after == "no_difference"
                    out["broken_split"] += after == "broken_split"
                    out["blamed_with_check"] += after == "worse"
                    out["trials"] += 1
    t = out["trials"]
    return {"trials": t, "experiments": t, **{k: v / t for k, v in out.items() if k != "trials"}}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--n", type=int, default=400, help="experiments per cell")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", default="docs/blame-eval.json", help="the published results (make claims reads them)")
    a = ap.parse_args()
    stats = load_flagsmith_stats()
    engine, rng, t0 = Engine(stats), np.random.default_rng(a.seed), time.time()
    res = {"seed": a.seed, "n_per_cell": a.n, "flagsmith_stats": str(STATS_PATH),
           "losing": flagsmith.LOSING, "autostop": flagsmith.AUTOSTOP_CHANCE,
           "canary": canary(engine, rng, a.n), "incident": incident(engine, rng, a.n),
           "elsewhere": elsewhere(engine, rng, a.n), "lost_exposures": lost_exposures(engine, rng, a.n)}
    res["experiments"] = sum(res[k]["experiments"] for k in ("canary", "incident", "elsewhere", "lost_exposures"))
    res["hypocenter_fallbacks"] = engine.fallbacks
    res["seconds"] = round(time.time() - t0, 1)
    Path(a.json).parent.mkdir(parents=True, exist_ok=True)
    Path(a.json).write_text(json.dumps(res, indent=1, default=float) + "\n")

    c, inc, e = res["canary"], res["incident"], res["elsewhere"]
    nw, T = inc["newest"], inc["trials"]
    pct = lambda x: f"{100 * x:.1f}%"  # noqa: E731
    print(f"Hypocenter blame eval: {res['experiments']:,} simulated experiments scored by Flagsmith's stats.py "
          f"(seed {a.seed}, {res['seconds']} s)\n")
    print(f"Harmless canary watched for an hour ({c['experiments']:,} experiments, {c['looks']} fresh looks):")
    for r in RULES:
        print(f"  {LABELS[r]:34} paged {pct(c[f'paged_{r}'])}, stopped on a standing approval {pct(c[f'stopped_{r}'])}")
    print(f"  read once, at the end            {pct(c['once_at_end'])}\n")
    print(f"Incident, two flags, one guilty ({T:,} incidents):")
    print(f"  blame the newest change          right {pct(nw['right'] / T)}, innocent flag blamed {pct(nw['innocent'] / T)}")
    for key, label in (("hypocenter_5pct", "Hypocenter (G9), 5% alone"), ("hypocenter", "Hypocenter (G9), interval clear")):
        h = inc[key]
        print(f"  {label:32} right {pct(h['right'] / T)}, innocent flag blamed {pct((h['innocent'] + h['both']) / T)} "
              f"({pct(h['both'] / T)} alongside the guilty one), not proven (timing only) {pct(h['timing_only'] / T)}, "
              f"both cleared {pct(h['nothing'] / T)}")
    for r in RULES:
        w = inc["watchdog"][r]
        print(f"  watchdog, {LABELS[r]:34} caught the guilty canary within 30 min {pct(w['caught_in_30_min'])} "
              f"(median {w['median_minutes']} min), stopped {pct(w['stopped_in_30_min'])}")
    print()
    print(f"Something else broke, two harmless flags changed ({e['trials']:,} incidents):")
    print(f"  blame the newest change          innocent flag blamed {pct(e['newest_blamed'])}")
    print(f"  Hypocenter (G9), 5% alone        innocent flag blamed {pct(e['hypocenter_blamed_5pct'])}")
    print(f"  Hypocenter (G9), interval clear  innocent flag blamed {pct(e['hypocenter_blamed'])}, "
          f"not proven (timing only) {pct(e['timing_only'])}")
    lo = res["lost_exposures"]
    print(f"\nA buggy variant whose failing users crash before their exposure is recorded ({lo['trials']:,} experiments):")
    print(f"  without the split check          the guilty flag cleared {pct(lo['cleared_without_check'])}, "
          f"blamed {pct(lo['blamed_without_check'])}")
    print(f"  with it                          cleared {pct(lo['cleared_with_check'])}, split found broken "
          f"{pct(lo['broken_split'])}, still blamed {pct(lo['blamed_with_check'])}")
    print(f"  healthy canaries called broken   {pct(c['broken_split'])}")
    print(f"\nHypocenter computed the chance itself (Flagsmith gave no inference) {res['hypocenter_fallbacks']:,} times")


if __name__ == "__main__":
    main()

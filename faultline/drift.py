"""The flag drift audit: every flag whose configuration and what users actually get disagree.

Building on Flagsmith we found that a flag's configuration doesn't always say what users get:
  - a flag turned off while an experiment runs on it keeps serving the experiment's variant (the kill switch that
    doesn't kill);
  - a completed experiment can keep serving its variant, and Flagsmith refuses to change it (a stranded variant);
  - segment overrides decide what some users get, whatever the environment's setting says.
Nobody sees any of these on the flag's page. So the audit reads both sides for every flag in the environment:
  configuration   the environment's flag states and segment overrides (through Flagsmith's MCP server when it's
                  configured, `list_project_features`), the variant split, and every experiment still serving;
  users           what `sample` identities are served, through the same Flags API the services use (one call per
                  identity returns every flag);
and reports each flag where they disagree, with the cause it can name and the exact fix. The watchdog runs it every
DRIFT_S; `POST /api/{tenant}/flagsmith/drift` runs it now. The sample identities are the same `sample` names every
time (hypocenter-audit-N), so Flagsmith keeps no more than that many. Not in read-only mode: evaluating an identity
creates it in Flagsmith.
"""
from __future__ import annotations

import json
import math
import os
import time

from . import flagsmith
from .db import Graph

DRIFT_S = int(os.environ.get("FAULTLINE_DRIFT_S", "600"))
SAMPLE = 100


def expected(row: dict, feature: dict) -> dict[str, float]:
    """What share of users should get each value, from the environment's configuration alone."""
    if not row.get("enabled"):
        return {"off": 1.0}
    opts = feature.get("mv") or {}
    out, rest = {}, 1.0
    for m in row.get("multivariate_feature_state_values") or []:
        pct = (m.get("percentage_allocation") or 0) / 100
        if pct > 0:
            o = opts.get(m.get("multivariate_feature_option")) or {}
            v = str(o.get("string_value") if o.get("string_value") is not None else o.get("key"))
            out[v] = out.get(v, 0) + pct
            rest -= pct
    control = str(row.get("feature_state_value"))
    out[control] = out.get(control, 0) + max(rest, 0)
    return {k: round(v, 4) for k, v in out.items() if v > 0}


def _tolerance(p: float, n: int) -> float:
    """How far a sampled share may stray from the configured one by chance: 3 standard errors, at least 8 points."""
    return max(0.08, 3 * math.sqrt(max(p, 0.02) * (1 - min(p, 0.98)) / max(n, 1)))


def compare(name: str, row: dict, feature: dict, served: dict[str, int], sample: int,
            experiments: list[dict], segment_overrides: int) -> dict | None:
    """One flag: None when users get what the configuration says, else the finding with its cause and fix."""
    want = expected(row, feature)
    off = {"off": 1.0} == want
    gaps = []
    for v in sorted(set(want) | set(served)):
        p, got = want.get(v, 0.0), served.get(v, 0) / max(sample, 1)
        if abs(got - p) > _tolerance(p, sample):
            gaps.append({"value": v, "configured": round(p, 3), "served": round(got, 3)})
    if not gaps:
        return None
    extra = {g["value"]: g["served"] for g in gaps if g["served"] > g["configured"]}
    kind = "off_but_served" if off and any(v != "off" for v in extra) else "split_mismatch"
    opts = feature.get("mv") or {}
    causes, fixes = [], []
    for e in experiments:
        roll = e.get("experiment_rollout") or {}
        alloc = []
        for m in roll.get("multivariate_feature_state_values") or []:
            o = opts.get(m["multivariate_feature_option"]) or {}
            if (m.get("percentage_allocation") or 0) > 0:
                alloc.append((o.get("key") or o.get("string_value") or m["multivariate_feature_option"], m["percentage_allocation"]))
        said = ", ".join(f"{k} to {p:g}%" for k, p in alloc) or "a variant"
        causes.append(f"experiment {e['id']} ({e.get('status')}) serves {said}: its rollout decides what users get, "
                      f"whatever the flag's own setting says")
        if e.get("status") == "completed":
            fixes.append(f"experiment {e['id']} is completed and Flagsmith refuses to change its rollout: a Flagsmith admin "
                         f"has to delete its segment override, experiment-{e['id']}-rollout (see flagsmith/FINDINGS.md)")
        else:
            fixes.append(f"set {', '.join(k for k, _ in alloc) or 'the variant'} to 0% in experiment {e['id']}: turning the "
                         f"flag off doesn't stop an experiment (Hypocenter's disable_flag fix does exactly this)")
    if not experiments and segment_overrides:
        causes.append(f"{segment_overrides} segment override{'s' if segment_overrides > 1 else ''} decide what some users get")
        fixes.append(f"check the segment overrides on {name} in this environment")
    if not causes:
        causes.append("no experiment or segment override explains it")
        fixes.append(f"check {name}'s identity overrides and the SDK's defaults")
    served_txt = ", ".join(f"{n} on {v}" for v, n in sorted(served.items(), key=lambda x: -x[1]))
    headline = (f"{name} is off, but {sum(n for v, n in served.items() if v != 'off')} of {sample} sampled users still get it"
                if kind == "off_but_served" else
                f"{name}: users get {served_txt} of {sample}, not what its configuration says")
    return {"flag": name, "kind": kind, "headline": headline, "configured": flagsmith.describe_row(row, feature),
            "expected": want, "served": served, "sample": sample, "gaps": gaps, "causes": causes, "fixes": fixes}


def _served_all(env_key: str, sample: int) -> dict[str, dict[str, int]] | None:
    out: dict[str, dict[str, int]] = {}
    for i in range(sample):
        st, r = flagsmith._call("GET", f"/api/v1/identities/?identifier=hypocenter-audit-{i}", auth=False,
                                headers={"X-Environment-Key": env_key})
        if st != 200:
            return None
        for f in (r or {}).get("flags") or []:
            name = (f.get("feature") or {}).get("name")
            v = "off" if not f.get("enabled") else str(f.get("feature_state_value"))
            out.setdefault(name, {})
            out[name][v] = out[name].get(v, 0) + 1
    return out


def _overrides(project: str, env_id: int | None) -> tuple[dict[str, int], str]:
    """Segment overrides per flag in the environment: through Flagsmith's MCP server when configured."""
    from . import flagsmith_mcp
    if flagsmith_mcp.configured() and env_id is not None:
        try:
            r = flagsmith_mcp.call("list_project_features", {"project_pk": int(project), "environment": env_id, "page_size": 999})
            return {f["name"]: f.get("num_segment_overrides") or 0 for f in (r or {}).get("results") or []}, "Flagsmith's MCP server"
        except Exception:   # noqa: BLE001 - fall back to the admin API
            pass
    st, rows = flagsmith._all(f"/api/v1/projects/{project}/features/?environment={env_id}")
    return {f["name"]: f.get("num_segment_overrides") or 0 for f in rows}, "the admin API"


def audit(tenant: str | None = None, sample: int = SAMPLE) -> dict:
    c = flagsmith.cfg()
    tenant = tenant or c["tenant"]
    if not flagsmith.linked(tenant):
        return {"ran": False, "reason": "tenant not linked to Flagsmith"}
    if c["read_only"]:
        return {"ran": False, "reason": "read-only: sampling users would create identities in Flagsmith"}
    env = c["environment"]
    st, states = flagsmith._all(f"/api/v1/environments/{env}/featurestates/")
    if st != 200:
        return {"ran": False, "reason": f"featurestates: HTTP {st}"}
    overrides, via = _overrides(c["project"], flagsmith._env_id())
    _, exps = flagsmith._all(f"/api/v1/environments/{env}/experiments/")
    serving: dict[int, list[dict]] = {}
    for listed in exps:
        if listed.get("status") in ("running", "paused", "completed"):
            e = flagsmith._experiment(listed["id"]) or listed
            if flagsmith.still_serving(e) and any((m.get("percentage_allocation") or 0) > 0 for m in
                                                  (e.get("experiment_rollout") or {}).get("multivariate_feature_state_values") or []):
                serving.setdefault(flagsmith._fid(e["feature"]), []).append(e)
    served = _served_all(env, sample)
    if served is None:
        return {"ran": False, "reason": "the Flags API refused the sample identities"}
    findings, clean = [], []
    for row in states:
        if row.get("identity") is not None or row.get("feature_segment") is not None or row.get("feature") is None:
            continue
        fid = flagsmith._fid(row["feature"])
        feature = flagsmith._feature(fid)
        if not feature:
            continue
        f = compare(feature["name"], row, feature, served.get(feature["name"], {}), sample, serving.get(fid, []),
                    overrides.get(feature["name"], 0))
        (findings.append(f) if f else clean.append(feature["name"]))
    now = int(time.time())
    g = Graph(tenant)
    g.write("MATCH (d:DriftAudit) DETACH DELETE d")
    g.write("CREATE (:DriftAudit {at: $t, sample: $n, flags: $f, clean: $clean, findings: $found, via: $via})",
            {"t": now, "n": sample, "f": len(findings) + len(clean), "clean": clean,
             "found": json.dumps(findings, default=str), "via": via})
    return {"ran": True, "at": now, "sample": sample, "flags": len(findings) + len(clean), "findings": findings,
            "clean": clean, "configuration_via": via}


def latest(tenant: str) -> dict | None:
    g = Graph(tenant)
    r = g.read("MATCH (d:DriftAudit) RETURN d.at AS at, d.sample AS sample, d.flags AS flags, d.clean AS clean, "
               "d.findings AS findings, d.via AS via ORDER BY d.at DESC LIMIT 1") if g.exists() else []
    if not r:
        return None
    x = r[0]
    return {"ran": True, "at": x["at"], "sample": x["sample"], "flags": x["flags"], "clean": x["clean"],
            "findings": json.loads(x["findings"] or "[]"), "configuration_via": x["via"]}

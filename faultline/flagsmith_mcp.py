"""Flagsmith's own MCP server, as a second, independent reading of a flag when Hypocenter checks that a fix landed.

After an approved fix, Hypocenter asks two different Flagsmith interfaces two different questions:
  - the Flags API, through 200 identities: what are users actually served?
  - Flagsmith's MCP server (`flagsmith/flagsmith-mcp`, or https://mcp.flagsmith.com): what does the flag's
    configuration say? With an experiment, `get_experiment` gives the experiment's rollout (the guilty variant should
    be at 0%); without one, `list_project_features` gives the flag's state in the environment (it should be off).

A fix is called landed only when both agree. They can disagree: while an experiment runs, the environment's flag
can read "off" and users still get the variant (the kill switch that doesn't kill). An agent that read the
configuration alone would be fooled; one that sampled users alone couldn't say why.

    FLAGSMITH_MCP_URL   e.g. http://flagsmith-mcp.internal:8000/mcp (self-hosted) or https://mcp.flagsmith.com
                        It authenticates with the same organisation API key (Authorization: Api-Key ...).
"""
from __future__ import annotations

import json
import os

import anyio

TIMEOUT_S = 20


def url() -> str:
    return (os.environ.get("FLAGSMITH_MCP_URL") or "").strip()


def configured() -> bool:
    return bool(url())


async def _session(fn):
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
    key = os.environ.get("FLAGSMITH_API_KEY") or ""
    async with create_mcp_http_client(headers={"Authorization": f"Api-Key {key}"}) as http:
        async with streamable_http_client(url(), http_client=http) as (r, w, *_):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await fn(s)


def _run(fn):
    """Each call opens its own session in its own event loop: Hypocenter's routes are plain threads."""
    return anyio.run(_with_timeout, fn)


async def _with_timeout(fn):
    with anyio.fail_after(TIMEOUT_S):
        return await _session(fn)


def call(tool: str, args: dict):
    """Call one of Flagsmith's MCP tools; its JSON result. Raises RuntimeError when the tool reports an error."""
    async def go(s):
        res = await s.call_tool(tool, args)
        if res.is_error:
            raise RuntimeError(" ".join(getattr(c, "text", "") for c in res.content)[:300])
        if res.structured_content is not None:
            return res.structured_content
        text = "".join(getattr(c, "text", "") for c in res.content)
        return json.loads(text) if text else None
    return _run(go)


def tools() -> list[str]:
    async def go(s):
        return [t.name for t in (await s.list_tools()).tools]
    return _run(go)


def config_check(feature: str, *, project: str, environment_key: str, environment_id: int | None,
                 experiment_id: int | None, arm: str | None) -> dict:
    """What Flagsmith's configuration says about the flag now, read through its MCP server. `ok` is True when it
    says the fix is in place, False when it says it isn't, None when the server couldn't be asked."""
    if not configured():
        return {"via": None, "ok": None, "says": "Flagsmith's MCP server isn't configured (FLAGSMITH_MCP_URL)"}
    try:
        if experiment_id is not None:
            e = call("get_experiment", {"environment_api_key": environment_key, "experiment_id": int(experiment_id)})
            opts = {o["id"]: o for o in (e.get("feature") or {}).get("multivariate_options") or []}
            roll = e.get("experiment_rollout") or {}
            bad = []
            for m in roll.get("multivariate_feature_state_values") or []:
                o = opts.get(m["multivariate_feature_option"]) or {}
                if arm in (None, o.get("key"), o.get("string_value")):
                    bad.append((o.get("key") or o.get("string_value") or m["multivariate_feature_option"],
                                m.get("percentage_allocation") or 0))
            ok = all(pct == 0 for _, pct in bad) or not roll.get("enabled", True)
            says = ", ".join(f"{k} at {pct:g}%" for k, pct in bad) or "no variant allocated"
            return {"via": "get_experiment", "ok": ok, "says": f"experiment {experiment_id} ({e.get('status')}): {says}"}
        r = call("list_project_features", {"project_pk": int(project), "environment": environment_id, "search": feature})
        f = next((x for x in (r or {}).get("results") or [] if x.get("name") == feature), None)
        if not f:
            return {"via": "list_project_features", "ok": None, "says": f"{feature} not found"}
        st = f.get("environment_feature_state") or {}
        return {"via": "list_project_features", "ok": not st.get("enabled"),
                "says": f"{feature} is {'on' if st.get('enabled') else 'off'} in the environment"}
    except Exception as e:      # noqa: BLE001 - a second reading must never stop the first
        return {"via": "get_experiment" if experiment_id is not None else "list_project_features", "ok": None,
                "says": f"couldn't ask Flagsmith's MCP server: {type(e).__name__}: {e}"[:300]}

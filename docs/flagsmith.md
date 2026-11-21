# Hypocenter and Flagsmith, in detail

The [README](../README.md) tells the story. This page is how each piece works. The measured runs, and every
Flagsmith gotcha, are in [`flagsmith/FINDINGS.md`](../flagsmith/FINDINGS.md). The code is
[`faultline/flagsmith.py`](../faultline/flagsmith.py) and [`faultline/watchdog.py`](../faultline/watchdog.py).

## The pieces

| Piece | Where | What it does |
|---|---|---|
| Webhook in | `POST /api/flagsmith/webhook` | Flagsmith's `FLAG_UPDATED`, checked against `X-Flagsmith-Signature` (HMAC-SHA256 of the body). It becomes a `Change {kind: 'flag'}`, with the old and new state (`on: v1` → `on: v1, v2 for 20%`) and who made it. Identity and segment overrides are ignored: they aren't rollouts. |
| Experiment sync | `flagsmith.sync`, run at the start of every investigation | For each experiment that still serves something: its start becomes a flag change, and Flagsmith's results on lower-is-better metrics become `Experiment` verdicts. Results are refreshed first, waiting up to 30 s. When Flagsmith refuses (one refresh every 5 minutes), the latest results it has are used. |
| G9 | `tools.evidence_gate` | the flag's own experiment (below) |
| Feature Health out | `flagsmith.after_verdict` | A confirmed verdict on a flag with Flagsmith's experiment behind it marks the flag *Unhealthy*, with the evidence and a link to the case. This happens once per incident. |
| The fix | `flagsmith.apply_disable`, on approval | Pause the experiment (its results stay as evidence) and set the guilty variant to 0%. Without an experiment, turn the flag off. Then evaluate the flag for 200 identities and record what Flagsmith reports, which `verify_applied` reads. |
| Recovery | `flagsmith.after_recovery` | Mark the flag *Healthy* only when the fix landed (APPLIED) **and** the alerts cleared. |
| The watchdog | `faultline/watchdog.py` | below |
| Guarded rollout | MCP `guarded_rollout`, `POST /api/{tenant}/flagsmith/rollouts` | below |
| Status | MCP `rollout_status`, `GET /api/{tenant}/flagsmith/rollouts/{flag}` | the experiment, what 100 identities are served now, Flagsmith's latest verdict, the watchdog's alerts |
| Case-file card | `GET /api/{tenant}/incidents/{id}/flagsmith` | everything above for one incident, read from the graph alone |

## G9: the flag's own experiment

Flagsmith's verdict is used as Flagsmith states it: "chance to beat control", over 95% winning and under 5% losing,
with at least 50 identities per arm before it says anything.

| Case | G9 |
|---|---|
| The leader is a flag, and its experiment says its users fail more | **passes**, with Flagsmith's numbers; rival flags cleared by their own experiments are named |
| The leader is a flag, and its experiment shows no difference | **fails**: the flag is cleared |
| The leader is a flag with no experiment, or too few users | passes, saying it is "timing and path evidence only" |
| The leader is something else, but an experiment says a flag hurts its users | **fails**: "look at the flag" |
| The leader is something else, and no flag on the path has an experiment saying otherwise | passes |

A rival flag whose experiment shows no difference fails G9 in the competitor sweep, so it can't survive as an
alternative explanation. G9 is a soft check: when it fails, the verdict is *not confident*, never *proven*.

**On the built-in data.** In Kestrel Pay's INC-302 (mobile logins failing), `profile_v2_reads` went to 10% of users
63 minutes before the outage. Its simulated experiment shows no difference (2.0% vs 2.1%), so G9 clears it and the
verdict stays on an auth deploy. Simulated experiments never say "Flagsmith".

## The stamp

| Stamp | When |
|---|---|
| **Flag guilty: turn it off** | the leader is a flag, every check passes, and Flagsmith's experiment says its users fail more |
| **Deploy guilty** / **Config change guilty** | the leader is a deploy or config change, and every check passes (cleared flags are named) |
| **Caution: look at the flag** | the verdict blames something else, but an experiment says a flag hurts its users |
| **Caution: the flag is cleared** | the suspected flag's experiment shows no difference |
| **Caution: leading, not proven** | the leader fails a soft check |
| **Can't prove a cause** | nothing on the call path can be proven |

The judge's confidence chip beside it comes from the ranking score: timing, path and risk. Flagsmith's experiment
doesn't feed into it. So two flags changing in the same minute can show *low confidence* next to *Flag guilty*: the
timing can't separate them, and the experiments do.

## The guardrail watchdog

Every 15 s, for each experiment that still serves something:

1. **When it looks.** It refreshes Flagsmith's results once the experiment has about 45 s of traffic, then at most
   once per experiment every 5 minutes (Flagsmith's limit).
2. **When it raises an alert.** A guardrail metric is lower-is-better and expected not to increase. When one says a
   variant is losing (Flagsmith's under-5% chance to beat control, at least 50 identities per arm), the watchdog
   raises `FlagsmithGuardrail` on the flag's service. It's a critical alert, through the same opening rule,
   investigation, gate and human approval as an Alertmanager page.
3. **When it resolves it.** Once nobody is served that variant (its share is 0%, or the experiment stopped serving),
   the alert resolves, and that verifies the fix.

It never changes a flag. `GET /api/{tenant}/flagsmith/watchdog` shows what it's watching and what it raised;
`POST …/watchdog/tick` looks now. `FAULTLINE_WATCHDOG=0` turns it off.

**One incident, even when the failure climbs.** When the watchdog raises payments first and monitoring then pages
for checkout (which calls payments), the page joins the open incident instead of opening a second one. The
incident's symptom moves up to checkout (`climbed_from: payments`), and Hypocenter investigates again with the fuller
picture. "Who caught it first" is decided by when each alert reached Hypocenter (`received_at`). A page's start time
is when its condition began, about a minute before Alertmanager sends it.

## Guarded rollout

`guarded_rollout(flag, percent, metric="checkout_error", variant=None, hypothesis=None, override_hold=False)`:

1. **Preflight** the flag's service (`preflight.preflight(..., live_only=True)`): blast radius, chokepoints, past
   incidents and lessons, open incidents. Only incidents opened from real alerts count. The built-in demo incidents
   live on the seed's frozen clock and don't hold a live change. *hold* refuses unless `override_hold`.
2. **Refuse** when:
   - `percent` is 0 or more than 50;
   - there's no such flag, no mapped service, or no such variant;
   - the flag has an experiment running or paused (one per flag);
   - the flag has a completed experiment that still serves a variant (Flagsmith strands it);
   - the metric is missing, or isn't lower-is-better.
3. **Start** a Flagsmith experiment: control for everyone else, the variant at `percent`, and `metric` as a guardrail
   (`not_increase`).

## MCP

`python -m faultline.mcp_server` (stdio) or `--http`. Tool annotations tell clients what to ask about:

| Annotation | Tools |
|---|---|
| read-only | the 34 investigation tools, and `rollout_status` |
| proposes (no change to production) | `propose_action` |
| **changes things** (destructive, ask first) | `guarded_rollout` |

With `FAULTLINE_PUBLIC=1` the tools that write aren't registered. The HTTP routes that change things, and the
watchdog tick, need `X-Hypocenter-Token`.

## What Hypocenter keeps in the graph

| Node | From | Used by |
|---|---|---|
| `Change {kind: 'flag', source: 'flagsmith'}` | webhooks; experiment starts (`F-7000000 + experiment id`) | ranking, the gate |
| `Experiment {id, metric, arm}` | Flagsmith's results: verdict, rates, n, lift, interval, chance to beat control, split, status, start | G9, the card |
| `Rollout {source: 'flagsmith'}` | what Flagsmith serves after a fix | `verify_applied` |
| `HealthReport` | each Feature Health report Hypocenter made | the card |
| `Alert.received_at` | when an alert reached Hypocenter | "who caught it first" |

## Configuration

`flagsmith/bootstrap.py` writes all of this for the local stack (`flagsmith/link.env`, gitignored):

| Variable | |
|---|---|
| `FLAGSMITH_URL`, `FLAGSMITH_API_KEY` | Flagsmith's API and an organisation API key |
| `FLAGSMITH_ENVIRONMENT`, `FLAGSMITH_PROJECT` | the environment key and project id |
| `FLAGSMITH_TENANT` | the Hypocenter tenant linked to it (`kestrel`) |
| `FLAGSMITH_WEBHOOK_SECRET` | the environment webhook's secret |
| `FLAGSMITH_SERVICES` | which service each flag belongs to (`new_payment_flow=payments,...`); otherwise `service: <name>` in the flag's description |
| `FLAGSMITH_DASHBOARD_URL` | where the case file's "open in Flagsmith" link points |
| `HYPOCENTER_FOCUS` | focus mode: `flagsmith` on, `off` off; by default on whenever Flagsmith is linked. The front door is then the incident room, with only the linked tenant's live incidents (the full landing page stays at `/hypocenter`). A viewer can leave it with `/app?focus=off` and come back with `/app?focus=on`. |

## Tests

`tests/test_flagsmith.py` uses payloads recorded from a real self-hosted Flagsmith. It covers:
- the signature check, and reading old and new state from a webhook;
- reading Flagsmith's results as its verdict, including a young experiment's null inference;
- G9 clearing the decoy, and failing when a harmful flag is ignored;
- refusing to call a fix healthy that never landed;
- stranded experiments counted as live;
- the watchdog's serving check;
- the guarded rollout's refusals, and a live incident holding it;
- the MCP annotations;
- the case-file card;
- one Feature Health report per incident;
- an investigation surviving a Flagsmith failure.

`tests/test_live.py` covers a failure that climbs, and joins the open incident.

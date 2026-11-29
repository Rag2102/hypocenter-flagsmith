# Hypocenter

**Every percentage rollout is a randomised experiment you're already running. Hypocenter uses it as proof.**

An on-call agent for Flagsmith. When production breaks after a flag change, Hypocenter names the flag that did it from
Flagsmith's own experiment numbers, turns off only the guilty variant once a person approves the exact plan, and asks
Flagsmith what users are actually served before it calls the incident fixed.

Built for **Toggle Wars** (WeMakeDevs × Flagsmith), **Track 02: AI Agents and Feature Flags**.

[![Track 02](https://img.shields.io/badge/Toggle%20Wars-Track%2002%20·%20AI%20Agents%20and%20Feature%20Flags-6f42c1)](#track-02-fit)
[![Flagsmith](https://img.shields.io/badge/Flagsmith-self--hosted%20%26%20cloud%20·%20Experimentation%20·%20Feature%20Health-1c2c5b)](#how-flagsmith-does-the-work)
<img alt="tests" src="https://img.shields.io/badge/tests-396%20passing-2ea44f">
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**[▶ Demo video on YouTube, 2:50](https://youtu.be/Yszbla_KOaY)** · [A recorded run, in your browser](https://rag2102.github.io/hypocenter-flagsmith/replay/) ·
[Try it on your own Flagsmith](docs/try-it.md) · [The full write-up](docs/details.md)

[![Demo video: which flag broke checkout? Hypocenter proves it with Flagsmith's own experiment: new_payment_flow guilty, 42 times as many failures; checkout_copy_v2 cleared](docs/video/thumbnail.png)](https://youtu.be/Yszbla_KOaY)

<img src="docs/img/replay.gif" width="100%" alt="The recorded run played back on the Replay page: new_payment_flow rolls out, checkout_copy_v2 starts five seconds later, payments and checkout alert, the judge is 77% sure on timing alone, Flagsmith's numbers settle it at over 99%, all 9 checks pass, a person approves turning off only v2, 200 of 200 users are served v1, every alert clears.">

## Try it

```bash
# the published image and FalkorDB, no clone: http://localhost:8090
curl -O https://raw.githubusercontent.com/Rag2102/hypocenter-flagsmith/main/docker-compose.quickstart.yml && docker compose -f docker-compose.quickstart.yml up -d

# the whole story live: self-hosted Flagsmith, a small shop with a real bug, Prometheus and Alertmanager, Hypocenter
git clone https://github.com/Rag2102/hypocenter-flagsmith && cd hypocenter-flagsmith && make flagsmith-demo
```

Docker is all you need: no Flagsmith account, no API keys. Watch at http://localhost:8090 (Flagsmith on :8000).
`make flagsmith-diagnostic` and `make flagsmith-canary` play the other two stories; `make flagsmith-down` stops it.

## What it does

1. **Clears the decoy with Flagsmith's numbers.** Two flags change five seconds apart and checkout breaks. On timing,
   the newest change looks guilty (Hypocenter is only 77% sure). But the users in a percentage rollout were picked at
   random: if the ones who got a flag fail more, the flag is the cause. Flagsmith's experiment settles it, over 99%:
   v2 users fail 71× as often, and the label test shows no difference, so it's cleared. That's check G9, on top of
   eight checks over the call graph ("no path, no blame"), <!-- claim:gate.checks -->9<!-- /claim --> in all.
2. **Runs the experiment when there isn't one.** Most flags go out plain. Hypocenter offers a two-minute test beside
   the fix: turn the flag off for a random half of users (a Flagsmith percentage split) and measure the error rate.
   Half the users are safe at once, and if the errors halve the flag is convicted.
3. **A person approves the exact plan,** from a one-tap link in Slack. If the flag changed in Flagsmith since the
   proposal, the approval is refused. Every fix is tried on a copy of the graph first, and every fix can be undone.
4. **Fixes what users get, not what the toggle says.** While an experiment runs, turning its flag off doesn't stop the
   variant: we measured 64 of 300 users still on v2. Hypocenter sets the guilty variant to 0%, then checks what 200
   users are served and reads the configuration through **Flagsmith's MCP server**. It reports to Flagsmith's
   **Feature Health** on the way in and out.
5. **Catches a bad canary before anyone is paged.** At 5% of users a broken variant barely moves overall errors. The
   watchdog reads the experiment's guardrail and raises the alert itself.
6. **Remembers, and prevents the next one.** It tags the guilty flag in Flagsmith (`INC-501 · 29 Nov`), so the next
   rollout starts at 5%; it comments ship, review or hold on pull requests that touch a flag
   ([flag-check](.github/workflows/flag-check.yml)); and it warns when two rollouts on connected services would
   overlap, the way this whole mystery starts.

## Measured

| Run | Result |
|---|---|
| `make flagsmith-demo`, 28 Nov | Rollout to verified recovery in **265 s**. **84** checkouts failed; with everyone on v2, about **441** would have. |
| `make flagsmith-canary` | Monitoring peaked at 3.4% and **never paged**. The watchdog caught it about 55 s in (v2 failing 32% vs 0.5%): **20** failed instead of about **367**. |
| `make flagsmith-diagnostic`, 29 Nov | A plain flag, off for a random half: checkout errors **29.9% → 14.9%** (+101%, 95% CI +79% to +124%). Convicted, fixed, verified **340 s** after the rollout. |
| Flagsmith cloud, a project it had never seen | Linked with `make connect`, 9 of 9 checks, **200 of 200** users served the fix, read-only mode wrote nothing. |
| `make blame-eval`, 26 Nov | On <!-- claim:blame.experiments -->46,800<!-- /claim --> simulated experiments scored by Flagsmith's own `stats.py`, "blame the newest change" blamed the innocent flag <!-- claim:blame.newest_innocent -->50.7%<!-- /claim --> of the time; Hypocenter <!-- claim:blame.g9_innocent -->0.9%<!-- /claim -->. |
| `make versus`, 28 Nov | 12 planted two-flag incidents, judged blind: Hypocenter **11** right, a fresh Claude agent **10** ([results](docs/versus/results.md)). |

Every run is logged step by step in [flagsmith/FINDINGS.md](flagsmith/FINDINGS.md).

## How Flagsmith does the work

| Step | Flagsmith | In Hypocenter |
|---|---|---|
| Rollout | Experiments API | `guarded_rollout` starts one with a guardrail metric (from Claude Code, over MCP) |
| A flag changes | `FLAG_UPDATED` webhook (signed), or the flag states polled every 15 s | a change in the graph |
| Evidence | Experimentation results: lift, interval, chance to beat control | check G9; the watchdog's early alert |
| Verdict | Feature Health | *Unhealthy*, with the evidence and a link to the case |
| Fix | Admin API, or **Flagsmith CLI** commands in read-only mode | the guilty variant to 0%, after a person approves |
| Did it land? | Flags API and **Flagsmith's MCP server** | what 200 users are served, and what the configuration says |
| Did it work? | Feature Health | *Healthy* only once the fix landed and the alerts cleared |

## On your own Flagsmith

```bash
cp services.example.yml services.yml       # your services and who calls whom
make connect FLAGSMITH_URL=https://api.flagsmith.com FLAGSMITH_API_KEY=<organisation API key>
make connect-up                            # http://localhost:8090, linked to your Flagsmith
```

Cloud or self-hosted; a webhook or polling (works behind a firewall); with or without experiments; `READ_ONLY=1` to
start without Hypocenter ever writing to Flagsmith. Alerts come from Alertmanager or Grafana, or as a little JSON from
any tool (Datadog, Sentry, PagerDuty) to `/api/<tenant>/alerts`. Step by step: [docs/try-it.md](docs/try-it.md).

<a id="track-02-fit"></a>
## Track 02 fit

| Track 02 asks for | Here |
|---|---|
| An agent that works with Flagsmith for you | guarded rollouts, watching experiments, judging flags in an outage, Feature Health, stopping the bad variant |
| Flagsmith's CLI, API or MCP server | its MCP server checks every fix; every fix and undo also as CLI commands; Admin, Experiments, Flags, webhook and Feature Health APIs |
| Saves real time | a bad canary stopped before anyone was paged; 20 failed checkouts instead of about 367 |
| A human approves changes | every fix, from Slack, for the exact plan |

## Real, simulated, and limits

Real: Flagsmith (self-hosted and cloud), the official SDK, experiments and Flagsmith's own statistics, the shop's bug
(a units typo in a timeout, behind `new_payment_flow` v2), Prometheus and Alertmanager. Simulated: the shoppers (a
load generator) and the payment provider (a stub). Without an experiment there's no G9 until a diagnostic split runs;
Flagsmith refreshes results at most every 5 minutes; cleanup diffs cover simple Python patterns. All of it, with every
other limit: [the full write-up](docs/details.md#limits).

## Tests

```bash
make test     # <!-- claim:tests -->396<!-- /claim --> tests, in Docker, against a real FalkorDB
make smoke    # every page in a real browser
```

## More

- [docs/details.md](docs/details.md): the full write-up: every run, the story in detail, Flagsmith's dashboard
- [docs/flagsmith.md](docs/flagsmith.md): how each piece works
- [flagsmith/FINDINGS.md](flagsmith/FINDINGS.md): every run and Flagsmith gotcha, as it happened
- [docs/hypocenter.md](docs/hypocenter.md): the engine (FalkorDB graph, four agents, 360 real failures)

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

<div align="center">

<h1><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/hypocenter-logo-light.svg"><img src="docs/img/hypocenter-logo-dark.svg" height="64" align="middle" alt="Hypocenter logo: rings spreading from the point where it started"></picture> Hypocenter</h1>

### Which flag broke production? Hypocenter proves it with Flagsmith's own experiment, then fixes only that.

**Every percentage rollout is a randomised experiment you're already running. Hypocenter uses it as proof.**

<a href="https://3-7-198-198.sslip.io/app?incident=INC-501"><img alt="Open the live demo" src="https://img.shields.io/badge/▶%20Live%20demo-open%20it%20now-c2410c?style=for-the-badge"></a>
<a href="https://youtu.be/Yszbla_KOaY"><img alt="Watch the demo video" src="https://img.shields.io/badge/Demo%20video-2:50-ff0000?style=for-the-badge&logo=youtube&logoColor=white"></a>
<a href="https://rag2102.github.io/hypocenter-flagsmith/replay/"><img alt="Recorded run in the browser" src="https://img.shields.io/badge/Recorded%20run-in%20your%20browser-1c2c5b?style=for-the-badge"></a>
<a href="docs/try-it.md"><img alt="Try it in 10 minutes" src="https://img.shields.io/badge/Try%20it-10%20minutes-2ea44f?style=for-the-badge"></a>

[![Track 02](https://img.shields.io/badge/Toggle%20Wars-Track%2002%20·%20AI%20Agents%20and%20Feature%20Flags-6f42c1)](#track-02-fit)
[![Flagsmith](https://img.shields.io/badge/Flagsmith-self--hosted%20%26%20cloud%20·%20Experimentation%20·%20Feature%20Health-1c2c5b)](#how-flagsmith-does-the-work)
<img alt="tests" src="https://img.shields.io/badge/tests-402%20passing-2ea44f">
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

</div>

An on-call agent for Flagsmith. When production breaks after a flag change, Hypocenter names the flag that did it from
Flagsmith's own experiment numbers, turns off only the guilty variant once a person approves the exact plan, and asks
Flagsmith what users are actually served before it calls the incident fixed.

Built for **Toggle Wars** (WeMakeDevs × Flagsmith), **Track 02: AI Agents and Feature Flags**.

[![Demo video: which flag broke checkout? Hypocenter proves it with Flagsmith's own experiment: new_payment_flow guilty, 42 times as many failures; checkout_copy_v2 cleared](docs/video/thumbnail.png)](https://youtu.be/Yszbla_KOaY)

## For the judges

| Criterion | Where to look |
|---|---|
| **Use of Flagsmith** | [How Flagsmith does the work](#how-flagsmith-does-the-work): Experimentation results as evidence, Feature Health, signed webhooks, segments, Flagsmith's MCP server and the CLI, on cloud and self-hosted. A Flagsmith bug found on the way, reported upstream: [#9188](https://github.com/Flagsmith/flagsmith/issues/9188) |
| **Creativity** | A percentage rollout used as proof of which flag broke production; two flags that break only together, found from live users (both in [What it does](#what-it-does)) |
| **Impact** | 20 failed checkouts instead of about 367; "blame the newest change" hits the innocent flag 50.7% of the time, Hypocenter 0.9%; [verified by 8 external users](#verified-by-external-users), 6 on their own Flagsmith |
| **Technical** | <!-- claim:tests -->402<!-- /claim --> tests in CI, the blame eval, a blind comparison with Claude, the live pair runs ([Proof](#proof)) |
| **Demo** | The [live demo](https://3-7-198-198.sslip.io/app?incident=INC-501) (approve the fix yourself), the [video](https://youtu.be/Yszbla_KOaY), a [recorded run](https://rag2102.github.io/hypocenter-flagsmith/replay/) |

## What it does

| | |
|---|---|
| 🎯 **Names the guilty flag with Flagsmith's own numbers** | Two flags change five seconds apart and checkout breaks. Timing alone points at the newest (77% sure). The users in a rollout were picked at random, so Flagsmith's experiment settles it: v2 users fail **71×** as often, the decoy shows no difference. One of <!-- claim:gate.checks -->9<!-- /claim --> checks every verdict must pass. |
| ✋ **A person approves the exact plan** | In the app or from a one-tap Slack link. Refused if the flag changed in Flagsmith since; every fix can be undone. |
| ✅ **Fixes what users get, not what the toggle says** | Turning off an experiment's flag left **64 of 300** users on v2 (reported upstream: [Flagsmith #9188](https://github.com/Flagsmith/flagsmith/issues/9188)). Hypocenter zeroes the guilty variant, then checks what **200 users** are served and reads it back through **Flagsmith's MCP server**. |
| 🐤 **Catches a bad canary before anyone is paged** | At 5% a broken variant barely moves overall errors. The watchdog reads the experiment's guardrail: **20** failed checkouts instead of about **367**. |
| 🧩 **Finds two flags that break only together** | Users fall into four groups: neither flag, only one, only the other, both. If only "both" fails, turning off one flag is enough, and the other stays on. Judged from live traffic when both flags are partly rolled out (nothing written), or by a four-way split a person approves. |
| 🧪 **Runs the experiment when there isn't one** | The flag off for a random half of users: checkout errors **29.9% → 14.9%**, convicted. |
| 🧠 **Prevents the next one** | Tags the guilty flag in Flagsmith, comments ship, review or hold on pull requests that touch a flag, and warns when two rollouts would overlap. |

## Proof

| Run | Result |
|---|---|
| `make flagsmith-demo`, 28 Nov | Rollout to verified recovery in **265 s**. **84** checkouts failed; with everyone on v2, about **441** would have. |
| `make flagsmith-canary` | Monitoring peaked at 3.4% and **never paged**. The watchdog caught it about 55 s in (v2 failing 32% vs 0.5%): **20** failed instead of about **367**. |
| `make flagsmith-diagnostic`, 29 Nov | A plain flag, off for a random half: checkout errors **29.9% → 14.9%** (+101%, 95% CI +79% to +124%). Convicted, fixed, verified **340 s** after the rollout. |
| Flagsmith cloud, a project it had never seen | Linked with `make connect`, 9 of 9 checks, **200 of 200** users served the fix, read-only mode wrote nothing. |
| `make blame-eval`, 26 Nov | On <!-- claim:blame.experiments -->46,800<!-- /claim --> simulated experiments scored by Flagsmith's own `stats.py`, "blame the newest change" blamed the innocent flag <!-- claim:blame.newest_innocent -->50.7%<!-- /claim --> of the time; Hypocenter <!-- claim:blame.g9_innocent -->0.9%<!-- /claim -->. |
| `make versus`, 28 Nov | 12 planted two-flag incidents, judged blind: Hypocenter **11** right, a fresh Claude agent **10** ([results](docs/versus/results.md)). |
| Two flags that break only together, live, 29 Nov | Both partly rolled out: users with **both** failed **100% of 324**, each flag alone 0.3% (neither 0.6%): "together", fix proposed for the later flag, nothing written to Flagsmith. Both on for everyone: the four-way test split users in Flagsmith, failures fell **100% → 20.6%** while it ran, then "together" and both splits removed ([pair_run.py](flagsmith/pair_run.py)). |
| `make test` | <!-- claim:tests -->402<!-- /claim --> tests in CI, with replay tests from real Flagsmith answers (self-hosted and cloud). |

Every run is logged step by step in [flagsmith/FINDINGS.md](flagsmith/FINDINGS.md).

## Try it

**Nothing to install: [the live demo](https://3-7-198-198.sslip.io/app?incident=INC-501).** Self-hosted Flagsmith, a small
shop with a real bug behind `new_payment_flow`, Prometheus and Alertmanager paging Hypocenter. Open INC-501, read the
verdict, click **Approve fix**, and watch Flagsmith serve the fix and the alerts clear. A fresh incident every 3 hours.

```bash
# the whole story on your machine: Docker only, no account, no key. Watch at http://localhost:8090
git clone https://github.com/Rag2102/hypocenter-flagsmith && cd hypocenter-flagsmith && make flagsmith-demo

# or just the app, from the published image, no clone
curl -O https://raw.githubusercontent.com/Rag2102/hypocenter-flagsmith/main/docker-compose.quickstart.yml && docker compose -f docker-compose.quickstart.yml up -d
```

On your own Flagsmith (cloud or self-hosted): [On your own Flagsmith](#on-your-own-flagsmith), step by step in
[docs/try-it.md](docs/try-it.md).

<img src="docs/img/replay.gif" width="100%" alt="The recorded run played back: new_payment_flow rolls out, checkout_copy_v2 starts five seconds later, payments and checkout alert, the judge is 77% sure on timing alone, Flagsmith's numbers settle it at over 99%, all 9 checks pass, a person approves turning off only v2, 200 of 200 users are served v1, every alert clears.">

## Everything in the box

| | |
|---|---|
| **See it** | the [live demo](https://3-7-198-198.sslip.io/app?incident=INC-501), the [video](https://youtu.be/Yszbla_KOaY), a [recorded run](https://rag2102.github.io/hypocenter-flagsmith/replay/) in the browser |
| **Run it** | one command for the whole story, or the published image with no clone; `make flagsmith-canary` and `make flagsmith-diagnostic` play the other two stories |
| **Every way in** | the web app, an MCP server for Claude Code and other agents, Flagsmith CLI commands for every fix and undo, Slack approvals, a GitHub Action for pull requests ([flag-check](.github/workflows/flag-check.yml)) |
| **Safe to run** | a person approves every write, read-only mode, drift checked before approval, a hard cap on Claude's tokens, a pre-commit check that keeps keys out of git ([SECURITY.md](.github/SECURITY.md)) |
| **Hosted** | the live demo runs from [deploy/flagsmith-server.sh](deploy/flagsmith-server.sh) on one small server ([deploy/DEPLOY.md](deploy/DEPLOY.md)) |

## How Flagsmith does the work

| Step | Flagsmith | In Hypocenter |
|---|---|---|
| Rollout | Experiments API | `guarded_rollout` starts one with a guardrail metric (from Claude Code, over MCP) |
| A flag changes | `FLAG_UPDATED` webhook (signed), or the flag states polled every 15 s | a change in the graph |
| Evidence | Experimentation results: lift, interval, chance to beat control | the check "the flag's own experiment"; the watchdog's early alert |
| Verdict | Feature Health | *Unhealthy*, with the evidence and a link to the case |
| Fix | Admin API, or **Flagsmith CLI** commands in read-only mode | the guilty variant to 0%, after a person approves |
| Did it land? | Flags API and **Flagsmith's MCP server** | what 200 users are served, and what the configuration says |
| Did it work? | Feature Health | *Healthy* only once the fix landed and the alerts cleared |

## On your own Flagsmith

```bash
cp config/services.example.yml services.yml       # your services and who calls whom
make connect FLAGSMITH_URL=https://api.flagsmith.com FLAGSMITH_API_KEY=<organisation API key>
make connect-up                            # http://localhost:8090, linked to your Flagsmith
```

Alerts come from Alertmanager or Grafana, or as a little JSON from any tool (Datadog, Sentry, PagerDuty) to
`/api/<tenant>/alerts`. Step by step: [docs/try-it.md](docs/try-it.md).

<a id="track-02-fit"></a>
## Track 02 fit

| Track 02 asks for | Here |
|---|---|
| An agent that works with Flagsmith for you | guarded rollouts, watching experiments, judging flags in an outage, Feature Health, stopping the bad variant |
| Flagsmith's CLI, API or MCP server | its MCP server checks every fix; every fix and undo also as CLI commands; Admin, Experiments, Flags, webhook and Feature Health APIs |
| Saves real time | a bad canary stopped before anyone was paged; 20 failed checkouts instead of about 367 |
| A human approves changes | every fix, from Slack or the app, for the exact plan |

## Real, simulated, and limits

Real: Flagsmith (self-hosted and cloud), the official SDK, experiments and Flagsmith's own statistics, the shop's bug
(a units typo in a timeout, behind `new_payment_flow` v2), Prometheus and Alertmanager. Simulated: the shoppers (a
load generator) and the payment provider (a stub). Without an experiment there's no G9 until a diagnostic split runs;
Flagsmith refreshes results at most every 5 minutes; cleanup diffs cover simple Python patterns. All of it, with every
other limit: [the full write-up](docs/details.md#limits).

## Verified by external users

All 8 had it working the first time, in 8 to 15 minutes; 6 ran it on their own Flagsmith, with their own flags.

| Who | Role | What they ran | First time? | Time |
|---|---|---|---|---|
| (name withheld) | Software engineer | their own Flagsmith (`make connect`) | yes | 12 min |
| Aditya | Software engineer | their own Flagsmith, custom flags | yes | ~8 min |
| Rohan | Software engineer | their own Flagsmith (`make connect`) | yes | ~15 min |
| Agastya | Software engineer | their own Flagsmith | yes | ~10 min |
| Aishwarya | Startup founder | their own Flagsmith, live flags | yes | ~15 min |
| (anonymous) | Startup founder | their own Flagsmith (`make connect`) | yes | 12 min |
| Pranshu | Engineering student | `make flagsmith-demo` | yes | 12 min |
| Sonali | Engineering student | `make flagsmith-demo` | yes | ~9 min |

> "Catching a bad variant while clearing an unrelated decoy flag automatically solves a real on-call headache. I would
> pitch it to my project manager." **Rohan, software engineer**

> "Seeing it verify what users are actually served instead of just trusting the toggle state is a great touch."
> **Agastya, software engineer**

> "For a small team shipping fast behind feature flags, automated canary guardrails with a human approval gate are
> huge." **Aishwarya, startup founder**

Seven of the eight said they would use it on a real team. Quotes are lightly edited for length.

## What's where

| Folder | What's in it |
|---|---|
| [`faultline/`](faultline) | the agent: the judge and its 9 checks, the Flagsmith client, the watchdog, the API and the MCP server |
| [`flagsmith/`](flagsmith) | the live demo: self-hosted Flagsmith, the shop with its bug, monitoring, and every run's findings |
| [`web/`](web) | the incident room, the Flags page and the replay |
| [`tests/`](tests) | the test suite, with recorded Flagsmith answers (self-hosted and cloud) |
| [`docs/`](docs) | the guide, the walkthrough, the full write-up, the evals, and the recorded run for GitHub Pages |
| [`deploy/`](deploy) | the live demo's server: HTTPS, public mode, a fresh incident every 3 hours |
| [`scripts/`](scripts), [`demo/`](demo) | the judge's no-Docker path, the recorder, the git hooks, the video's tooling |
| [`config/`](config), [`legal/`](legal) | dependencies and an example services file; notices and third-party licences |

## More

- [docs/details.md](docs/details.md): the full write-up: every run, the story in detail, Flagsmith's dashboard
- [docs/walkthrough.md](docs/walkthrough.md): the code, one request at a time
- [docs/flagsmith.md](docs/flagsmith.md): how each piece works
- [flagsmith/FINDINGS.md](flagsmith/FINDINGS.md): every run and Flagsmith gotcha, as it happened
- `make test` runs every test in Docker; `make smoke` opens every page in a real browser

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](legal/NOTICE).

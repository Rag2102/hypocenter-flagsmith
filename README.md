# Hypocenter

**Checkout just broke. Two flags changed in the last minute. Which one did it, and is it safe to turn off?**

Hypocenter is an on-call agent for teams that ship behind [Flagsmith](https://flagsmith.com) flags.
- **Before a rollout,** it starts it small and guarded, from a prompt.
- **During it,** it watches Flagsmith's own experiment numbers, and catches a bad variant while it's still at 5%.
- **When something breaks,** it blames a flag only when Flagsmith's randomised experiment proves that the users who
  got it fail more. A person approves the fix, and Hypocenter checks **what users are actually served** before
  calling it fixed.

Built for **Toggle Wars** (WeMakeDevs × Flagsmith), **Track 02: AI Agents and Feature Flags**.

[![Track 02](https://img.shields.io/badge/Toggle%20Wars-Track%2002%20·%20AI%20Agents%20and%20Feature%20Flags-6f42c1)](#track-02-fit)
[![Flagsmith](https://img.shields.io/badge/Flagsmith-self--hosted%20·%20Experimentation%20·%20Feature%20Health-1c2c5b)](#how-flagsmith-does-the-work)
<img alt="tests" src="https://img.shields.io/badge/tests-274%20passing-2ea44f">
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

<img src="docs/img/toggle-wars-case.png" width="450" align="right" alt="Hypocenter's case file for a live incident. The stamp reads FLAG GUILTY: TURN IT OFF. The Flagsmith card below it shows new_payment_flow guilty (v2 shoppers 32% failing against 0.6% without it) and checkout_copy_v2 cleared (5.8% against 7.2%), then Feature Health unhealthy and healthy, and the fix: 200 of 200 users served v1">

**A real incident** from `make flagsmith-demo`: a real bug behind one flag, a harmless second flag changed seconds
later, and real Prometheus alerts.

On timing and the call graph alone, Hypocenter's judge is only **35% sure**. Two flags changed in the same minute,
and the decoy is the newer one, sitting on the service that's failing.

Flagsmith's experiments settle it:
- **The broken flag:** v2 shoppers fail **55× as often** (32% vs 0.6%, n 303 and 1,207).
- **The decoy, the pay-button label:** **no difference** (5.8% vs 7.2%, n 654 and 705).

The verdict passes all <!-- claim:gate.checks -->9<!-- /claim --> checks. Flagsmith is told the flag is unhealthy.
After a person approves, all 200 sampled users are back on v1, and the flag goes back to healthy.

## Try it

```bash
make flagsmith-demo     # two flags, one guilty: the incident on the right, start to finish
make flagsmith-canary   # a 5% canary that monitoring never notices, caught from Flagsmith's numbers
```

You need Docker and nothing else: no Flagsmith account, no API keys. It starts:
- **self-hosted open-source Flagsmith**, set up from nothing;
- **a small real shop**, `checkout → payments → provider`. Payments reads `new_payment_flow` through the **official
  Flagsmith SDK**, and its v2 code path has a **real bug**: a units typo in the new payment client's timeout,
  `PROVIDER_TIMEOUT_MS / 10000`, so 0.3 s instead of 3 s (`flagsmith/shop/app.py`);
- **shoppers**, about 25 a second. They are the only simulated part;
- **Prometheus and Alertmanager**;
- **Hypocenter**.

The script does what a person would do, the rollout and the approval, and otherwise only watches. You can watch too:
- the incident room at **http://localhost:8090** (it opens in focus mode: only the live incidents, the Flagsmith
  story beside them; *Everything else* in the nav shows the rest of Hypocenter);
- Flagsmith at **http://localhost:8000** (the login is in `flagsmith/local-credentials.env`);
- Prometheus at **:9090**.

`make flagsmith-down` stops it all.

## The story in three beats

### 1. Roll out from a prompt

Add Hypocenter to Claude Code (or any MCP client) and ask for the rollout:

```bash
claude mcp add hypocenter -- docker exec -i faultline-app-1 python -m faultline.mcp_server
```

> *"Roll out new_payment_flow v2 to 5%, guarded."*

The **`guarded_rollout`** tool:
1. **Preflights the flag's service** with Hypocenter's graph: what's downstream, past incidents there, who's on call.
   If a live incident runs through that service, it says *hold* and refuses unless a person overrides.
2. **Refuses rollouts the guardrail can't protect.** That means more than 50%, a flag that already has a live
   experiment, or a metric that isn't lower-is-better.
3. **Starts the Flagsmith experiment** with the error metric as a guardrail that must not increase.

The tool is marked to MCP clients as one that changes things, so the client asks you first. In the canary run its
preflight said *review*: payments is the #2 chokepoint in the call graph, with four services above it, and a past
incident left a lesson.

### 2. Caught at 5%, before anyone pages

A canary is small on purpose, and that's why monitoring misses a bad one. At 5% of shoppers, a variant that fails a
fifth of its users moves the overall error rate by about one point, under every paging threshold. Flagsmith's
experiment sees the split plainly, but Flagsmith only shows it on the experiment page. Guardrail metrics have no
alert and no automatic stop.

Hypocenter's **guardrail watchdog** reads it. It takes a first look about 45 s into a rollout, then checks as often
as Flagsmith allows. When a guardrail says a variant is losing, it raises an alert. That alert goes through the same
investigation and human approval as a page. The watchdog never changes a flag itself.

| `make flagsmith-canary`, 21 Nov 2026 | |
|---|---|
| Monitoring | peaked at **2.4%** errors. **No page** |
| Watchdog | "v2 shoppers fail **21.5% vs 0.5%** without it (n 79 and 1,244)" |
| Hypocenter | confirmed, 9 of 9 checks; Flagsmith Feature Health **Unhealthy** |
| After approval | v2 at 0%, 200 of 200 shoppers on v1, the watchdog's alert resolved, **Healthy** |
| Rollout to verified recovery | **145 s**, while the canary was still at 5% |

If monitoring pages as well, it stays one incident. When checkout pages after payments, the incident climbs up to
what users see, and Hypocenter looks again.

### 3. Two flags look guilty, and Flagsmith's numbers name the right one

A percentage rollout is a **randomised experiment** you're already running. If the users who got a flag fail more
than the users who didn't, the flag is the cause. That's stronger evidence than "it changed right before the
outage". So Hypocenter's evidence gate has a ninth check, **G9: the flag's own experiment**. A flag is blamed only
when Flagsmith says its users fail more, and a flag whose experiment shows no difference is cleared.

| | `checkout_copy_v2` (the decoy) | `new_payment_flow` |
|---|---|---|
| What it changes | the pay button's label, on **checkout** | the payment client, on **payments** |
| When | the **newest** change, 5 s after the other | 5 s earlier |
| On timing alone | looks guiltier: newest, and on the service that's failing | looks less likely |
| The call graph | the failure started below it, in payments | the alerts climb from it: payments, then checkout |
| Flagsmith's experiment | **no difference**: 5.8% vs 7.2% (95% CI −52% to +13%) | **55× as often**: 32% vs 0.6% (chance it's better 0.6%) |
| Verdict | **cleared**: fails G3, G4, G5 and G9 | **guilty**: all 9 checks |

Two independent kinds of evidence agree. The call graph and the alert order are Hypocenter's; the random split is
Flagsmith's. When they disagree, G9 fails and the stamp says *Caution*.

**Then the fix, and a surprise.** While an experiment runs, **turning the flag off doesn't stop users getting the
new variant**. We measured it on self-hosted Flagsmith:

| What we did | What 300 sampled users were served |
|---|---|
| Flag **off** | still 64 on v2 |
| Flag off **and the experiment paused** | still 64 on v2 |
| The experiment's rollout set to **0% for v2** | **300 of 300 on v1** |

An agent that "turns the flag off" would report success while checkout keeps failing. So after a person approves,
Hypocenter pauses the experiment and sets the guilty variant to 0%. Then it **asks Flagsmith what 200 users are
actually served**, and calls the fix applied only when none of them get v2. Flagsmith hears "healthy" only after the
fix landed **and** the alerts cleared.

## What we found in Flagsmith

Building on Flagsmith for real turned up two problems that could leave a broken variant in front of users:
- **The kill switch that doesn't kill** (above).
- **Completing an experiment can strand its variant.** An experiment completed while v2 was still at 20% kept serving
  v2 to about 20% of users. Flagsmith then refused every change to it through the experiment API and the segment
  API, and deleting the experiment didn't stop it either.

Hypocenter handles both: it treats a stranded experiment as still live, and refuses to call a fix done that users
don't see. Both are written up for Flagsmith in
[`flagsmith/upstream-issue-kill-switch.md`](flagsmith/upstream-issue-kill-switch.md). Every API gotcha we hit is in
[`flagsmith/FINDINGS.md`](flagsmith/FINDINGS.md).

## How Flagsmith does the work

Take Flagsmith away and the flag verdict, the early warning, the report and the fix have nothing to stand on.

| Step | Flagsmith feature | In Hypocenter |
|---|---|---|
| A rollout | **Experiments API** | `guarded_rollout` starts it with a guardrail metric |
| A flag changes | **`FLAG_UPDATED` webhook**, HMAC-signed | a change in the graph, with the old and new state |
| Early warning | **Experimentation results** on guardrail metrics | the watchdog's alert, even at 5% |
| The evidence | **Experimentation results**: lift, credible interval, chance to beat control | gate check **G9** |
| The verdict | **Feature Health** | the flag marked *Unhealthy*, with the evidence and a link to the case |
| The fix | **Admin API**, key named `hypocenter` | the guilty variant set to 0%, after a person approves |
| Did it land? | **Flags API** | what 200 identities are actually served |
| Did it work? | **Feature Health** | *Healthy* only after the fix landed and the alerts cleared |

The case file shows all of it in its **Flagsmith card** (on the right, above).

## A person approves every change

- **Every fix is a proposal.** A person approves or rejects it, and exactly one decision wins even if several people
  click at once.
- **Fixes are tested first.** Each one is tried on a copy of the graph before approval, so you can see which alerts
  it should clear.
- **The rollout tool asks first.** `guarded_rollout` is marked as a change, and 35 read tools are marked read-only.
  On a public server, the tools that change things aren't offered.
- **Webhooks are checked.** Flagsmith webhooks without a valid signature are refused.
- **Nothing is called fixed on one signal.** What Flagsmith serves (did it land?) and what monitoring reports (did
  it work?) must both agree.

<a id="track-02-fit"></a>
## Track 02 fit

| Track 02 asks for | Here |
|---|---|
| An agent that works with Flagsmith for you | It starts guarded rollouts, watches their experiments, judges flags in an outage, reports to Feature Health, and stops the bad variant |
| Flagsmith CLI, API or MCP server | Flagsmith's Admin, Experiments, Flags, webhook and Feature Health APIs, driven from Hypocenter's MCP tools |
| Saves real time | It catches a bad canary at 5%, before anyone pages. A page becomes a verdict with evidence and a proposed fix in one investigation |
| A human approves changes | Every fix, and the rollout tool itself |
| Clear output | One stamp, Flagsmith's numbers under it, and each check with the query behind it |

## How it decides

Hypocenter keeps the company in a **FalkorDB graph**: services and who calls whom, owners, changes, alerts and past
incidents. Four agents work through it and hand their work to each other only through the graph:

1. **Investigator:** follows the alerts down the call graph to every change that could explain them.
2. **Judge:** ranks the suspects.
3. **Skeptic:** puts the leader through the gate and tries to knock it over.
4. **Responder:** proposes the fix.

The rule is **no path, no blame**. Claude (`claude-opus-5-5`) can play the agents. Without an API key they run as a
fixed playbook, and everything here still works.

## Run the tests

```bash
make test          # <!-- claim:tests -->274<!-- /claim --> tests, in Docker
make judge-check   # build, start, every test, then the product's own checks
```

The Flagsmith tests use payloads recorded from a real self-hosted Flagsmith, and cover the cases that went wrong in
real runs (`tests/test_flagsmith.py`).

## Limits

- **Two parts are stand-ins.** The shoppers are a load generator, and the payment provider is a stub with a realistic
  latency spread. Everything they touch is real.
- **G9 needs an experiment.** A flag rolled out without one is judged on timing and the call graph only.
- **Flagsmith allows one results refresh every 5 minutes** per experiment. A variant that only starts failing later
  can be seen up to 5 minutes late.
- **Flagsmith's Release Pipelines** (closed beta) aren't used: their API isn't in open-source Flagsmith.
- **The built-in demo company, Kestrel Pay, is synthetic.** Its simulated experiments are labelled that way.

## More

- [`docs/flagsmith.md`](docs/flagsmith.md): how each piece works in detail. It covers the watchdog, the climbing
  incident, `guarded_rollout`'s refusals, every stamp, the MCP annotations, and the data Hypocenter keeps.
- [`flagsmith/FINDINGS.md`](flagsmith/FINDINGS.md): every run, number and Flagsmith gotcha, as it happened.
- [`docs/hypocenter.md`](docs/hypocenter.md): the engine, from Graph Hacks. It covers the graph model, the
  evaluation on 360 real RCAEval failures, and the FalkorDB features.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

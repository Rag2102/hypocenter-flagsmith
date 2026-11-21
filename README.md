# Hypocenter

**Checkout just broke. Did a flag do it, and is it safe to turn it off?**

Hypocenter is an on-call agent for teams that ship behind [Flagsmith](https://flagsmith.com) flags. When production
breaks, it works out which change caused it. It blames a flag only when **Flagsmith's own experiment** shows that the
users who got the flag fail more than the users who didn't. Then it marks the flag unhealthy in Flagsmith and
proposes the fix. After a person approves, it stops the bad variant in Flagsmith and checks **what users are actually
served** before calling it fixed.

Built for **Toggle Wars** (WeMakeDevs × Flagsmith), **Track 02: AI Agents and Feature Flags**.

[![Track 02](https://img.shields.io/badge/Toggle%20Wars-Track%2002%20·%20AI%20Agents%20and%20Feature%20Flags-6f42c1)](#track-02-fit)
[![Flagsmith](https://img.shields.io/badge/Flagsmith-self--hosted%20·%20Experimentation%20·%20Feature%20Health-1c2c5b)](#how-flagsmith-does-the-work)
<img alt="tests" src="https://img.shields.io/badge/tests-271%20passing-2ea44f">
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

![Hypocenter's case file for INC-501: the stamp reads FLAG GUILTY: TURN IT OFF, with Flagsmith's numbers underneath](docs/img/toggle-wars-stamp.png)

*The case file for a real incident (`make flagsmith-demo`): a real bug behind one flag, a harmless second flag changed
in the same minute, real Prometheus alerts. The stamp's numbers come from Flagsmith's experiment on 1,977 shoppers: 28%
of v2 shoppers failed checkout against 0.3% without it, and Flagsmith puts the chance that v2 is better at 1.5%. The
other flag, `checkout_copy_v2`, is cleared by its own experiment. Your run's numbers will differ a little.*

## Try it

```bash
make flagsmith-demo
```

This needs Docker and nothing else: no Flagsmith account, no API keys. It starts:

- **self-hosted open-source Flagsmith**, with Experimentation on, set up from nothing by `flagsmith/bootstrap.py`;
- **a small real shop**, `checkout → payments → provider`, matching the call graph Hypocenter knows. `payments`
  reads `new_payment_flow` through the **official Flagsmith SDK**, and its v2 code path has a **real bug**: a units
  typo in the new payment client's timeout (`PROVIDER_TIMEOUT_MS / 10000`, 0.3 s instead of 3 s;
  `flagsmith/shop/app.py`);
- **shoppers** checking out all the time, about 25 a second. They are the only simulated part;
- **Prometheus** scraping both services, and **Alertmanager** paging Hypocenter and sending recoveries;
- **Hypocenter**, linked to Flagsmith.

Then it does the two things a person would do, the rollout and the approval, and otherwise only watches:

| Step | What happens | Who does it |
|---|---|---|
| 1 | Flagsmith starts an experiment: `new_payment_flow` v2 goes to 20% of shoppers | a person (the script) |
| 1b | 5 s later, a second experiment starts: `checkout_copy_v2`, a new pay-button label on checkout, 50/50. It is harmless, and it's the decoy | a person (the script) |
| 2 | v2 shoppers start failing: every provider call slower than 0.3 s times out | the bug |
| 3 | Prometheus sees the error ratio climb. Alertmanager pages for payments, then checkout | monitoring |
| 4 | Hypocenter opens an incident, refreshes **Flagsmith's results for both experiments**, and investigates | Hypocenter |
| 5 | The verdict is **confirmed, 9 of 9 checks**: `new_payment_flow` did it, and `checkout_copy_v2` is cleared (next section). Flagsmith's dashboard shows `new_payment_flow` as **Unhealthy**, with the evidence and a link to the case | Hypocenter → Flagsmith |
| 6 | A person approves the fix. Hypocenter stops v2 inside Flagsmith, then asks Flagsmith what 200 users are served now: **all of them get v1** | a person, then Hypocenter |
| 7 | The errors stop. Prometheus resolves the alerts, Alertmanager sends the recovery, Hypocenter verifies the fix, and Flagsmith marks the flag **Healthy** again | monitoring → Hypocenter → Flagsmith |

While it runs you can watch it in four places:
- the incident room at **http://localhost:8090/app**;
- the Flagsmith dashboard at **http://localhost:8000** (the local login is in `flagsmith/local-credentials.env`);
- Prometheus at **http://localhost:9090**;
- Alertmanager at **http://localhost:9093**.

`make flagsmith-down` stops it all.

## Catch it at 5%: the guardrail watchdog

```bash
make flagsmith-canary
```

A canary is meant to be small, and that's exactly why monitoring misses it. At **5%** of shoppers, a variant that
fails a quarter of its users moves the overall error rate by about one point: under every paging threshold. Nobody
gets paged until someone ramps it to 100%. Inside Flagsmith's experiment the split is plain, but Flagsmith only shows
it on the experiment page. Guardrail metrics have no automatic stop and no alert.

Hypocenter's watchdog (`faultline/watchdog.py`) reads it:

1. **Asks Flagsmith for fresh results.** For every live experiment, once it has had about 45 s of traffic, and then
   as often as Flagsmith allows (one refresh per experiment every 5 minutes).
2. **Raises an alert when a variant is losing.** When a guardrail metric (lower is better, expected not to increase)
   says a variant is losing, it raises **FlagsmithGuardrail** on the flag's service. That alert goes through the same
   opening rule, investigation, gate and **human approval** as a page from monitoring.
3. **Resolves the alert when the variant is gone.** Once nobody is served that variant any more, it resolves the
   alert, and that is what verifies the fix.

The watchdog never changes a flag.

From the canary run on 21 Nov 2026:

| | |
|---|---|
| Monitoring | highest overall error rate **2.8%**, under every threshold. **No page** |
| Watchdog, about 45 s after the canary started | "Flagsmith guardrail: new_payment_flow v2 shoppers fail **24.1% vs 0.8%** without it (n 54 and 1,055)" |
| Hypocenter | INC-501 opened from that alert: **confirmed, 9 of 9**. Flagsmith Feature Health **Unhealthy** |
| After approval | v2 at 0%, 200 of 200 sampled shoppers served v1. The watchdog resolved its alert; fix verified; **Healthy** |
| Rollout to verified recovery | **154 s**, while the canary was still at 5% |

**If monitoring pages too, it's one incident, not two.** In the 20% demo the watchdog usually catches it first, on
payments, and then checkout pages. A page on a service that calls into an open incident's symptom joins that
incident. The symptom moves up to what users see (checkout), and Hypocenter investigates again with the fuller
picture.

### Roll out from a prompt

The canary in that run was started with Hypocenter's **`guarded_rollout`** tool, the same tool an agent uses. Add
Hypocenter's MCP server to Claude Code (or any MCP client) while the stack runs:

```bash
claude mcp add hypocenter -- docker exec -i faultline-app-1 python -m faultline.mcp_server
```

Then ask: *"Roll out new_payment_flow v2 to 5%, guarded."* The tool:

1. **Preflights** the flag's service with Hypocenter's graph: what's downstream, past incidents there, who's on call.
   A live incident running through it means **hold**, and the tool refuses unless a person overrides.
2. **Refuses what would make the guardrail meaningless.** That means more than 50%, an experiment already live on the
   flag, a variant still stranded by a completed experiment, or a metric that isn't lower-is-better.
3. **Starts the Flagsmith experiment** with the error metric as a guardrail that must not increase. The watchdog
   watches it from then on.

From that run, the preflight said *review*: payments is the #2 chokepoint by betweenness, four services above it,
plus a lesson from a past incident.

`guarded_rollout` is marked to MCP clients as a tool that **changes things**, so the client asks the person before
running it. `rollout_status` and Hypocenter's 34 investigation tools are marked **read-only**. On a public server the
tools that change things aren't registered, and the HTTP route needs a token.

## The surprise: the kill switch that doesn't kill

> While an experiment runs on a flag, **turning the flag off does not stop users getting the new variant.**

We measured this on self-hosted Flagsmith:

| What we did | What 300 sampled users were served |
|---|---|
| Flag **off** in the environment | still 64 on v2 |
| Flag off **and the experiment paused** | still 64 on v2 |
| The experiment's rollout set to **0% for v2** | **300 of 300 on v1** |

During an experiment, the experiment's rollout decides what people get. An agent that "turns the flag off" would report
success while users keep failing.

So Hypocenter doesn't trust a setting it changed. After the fix it **evaluates the flag for a sample of users through
the same flags API the services use**, and it calls the fix *applied* only when none of them still get the bad
variant. Flagsmith is marked healthy again only when the fix landed **and** monitoring shows recovery. An earlier
version of this code got exactly this wrong, and a test now pins it down
(`test_a_fix_that_never_landed_is_not_called_healthy`).

## How Flagsmith does the work

Hypocenter treats Flagsmith as the system of record for flags, in both directions. Take Flagsmith away and the flag
verdict, the report and the fix all have nothing to stand on.

| Step | Flagsmith feature | What it does in Hypocenter |
|---|---|---|
| A flag changes | **Environment webhook `FLAG_UPDATED`**, signed with HMAC-SHA256 | becomes a flag change in the graph, with the old and new state (`on: v1` → `on: v1, v2 for 20%`) and who changed it |
| A split starts | **Experiments API** | the moment some users started getting v2 is recorded as a change |
| The evidence | **Experimentation results**: lift, 95% credible interval, chance to beat control, per variant | gate check **G9** reads Flagsmith's verdict on a lower-is-better metric (errors, latency) |
| Before anyone pages | **Experimentation results**, guardrail metrics | the **watchdog** raises an alert when a variant is losing, even at 5% |
| The verdict | **Feature Health**, webhook provider | a confirmed verdict on a flag marks it *Unhealthy* in Flagsmith, with the evidence text and the case-file link |
| The fix | **Admin API** with an organisation key named `hypocenter` | after approval: pause the experiment (keeping its results) and set the guilty variant to 0% (or turn the flag off when no experiment runs) |
| Did it land? | **Flags API** (identity evaluation) | evaluate the flag for 200 identities: what people are really served |
| Did it work? | **Feature Health** | marked *Healthy* only after the fix landed and the alerts cleared |

The code is `faultline/flagsmith.py`. Everything we learned about Flagsmith's API while building this, including the
gotchas and one upstream bug, is in [`flagsmith/FINDINGS.md`](flagsmith/FINDINGS.md).

## G9: the flag's own experiment

A percentage rollout is a **randomised experiment** you are already running. Users were split at random, so if the
users with the flag fail more than the users without it, the flag is the cause. That is stronger evidence than "it
changed right before the outage". Hypocenter's evidence gate already had eight checks a verdict must pass: the cause is
in the graph, it sits on a call path from the symptom, it changed first, the alerts climb that path, it explains every
alert, no rival survives, every claim checks out, and nothing failing is unlinked. **G9** adds Flagsmith:

- **The suspect is a flag:** it is blamed only if Flagsmith's experiment says its users fail more (chance to beat
  control under 5%, Flagsmith's own "losing" line).
- **A rival is a flag:** it is cleared when its experiment shows no difference.
- **The verdict blames something else:** but an experiment says a flag hurts its users, so G9 fails and the stamp
  says **Caution: look at the flag**.

### Two flags, one guilty (the live demo)

Two experiments start in the same minute, and checkout starts failing:

| | `checkout_copy_v2` | `new_payment_flow` |
|---|---|---|
| What it changes | the pay button's label, on **checkout** | the payment provider client, on **payments** |
| When | the **newest** change: 5 s after the other, just before the outage | 5 s earlier |
| Where | on the very service that's failing | one hop down |
| On timing alone | looks guiltier | looks less likely |
| What the call graph says | the failure started below it, in payments, before checkout alerted | the alerts climb from it: payments, then checkout |
| What Flagsmith's experiment says | **no difference**: 6.2% of its shoppers failed vs 5.4% without it (95% CI −27% to +60%) | **worse**: 28% of its shoppers failed vs 0.3% without it (chance it's better 1.5%) |
| Verdict | **cleared** (fails G3, G4, G5 and G9) | **guilty**, all 9 checks |

*From the run on 21 Nov 2026 (`make flagsmith-demo`): 1,803 shoppers in the label test, 1,977 in the payment
experiment. Your numbers will differ a little.*

The two kinds of evidence come from different places and agree. The call graph and the alert order are Hypocenter's;
the experiment is a random split, so it is Flagsmith's own proof that the label didn't hurt anyone. When they agree,
the verdict is as strong as it gets. When they don't, G9 fails and the stamp says *Caution*.

**The same check on the built-in data.** In Kestrel Pay's INC-302 (mobile logins failing), the flag
`profile_v2_reads` went to 10% of users 63 minutes before the outage. Its experiment shows no difference (2.0% vs
2.1%), so G9 clears it and the verdict stays on an auth deploy. Kestrel is synthetic, so that experiment is labelled
"simulated".

Every verdict goes through <!-- claim:gate.checks -->9<!-- /claim --> named checks, each with the query that decided
it, before it is called proven. The stamp sums them up:

| Stamp | When |
|---|---|
| **Flag guilty: turn it off** | the leader is a flag, every check passes, and Flagsmith's experiment says its users fail more |
| **Deploy guilty** / **Config change guilty** | the leader is a deploy or config change, every check passes (cleared flags are named) |
| **Caution: look at the flag** | the verdict blames something else, but an experiment says a flag hurts its users |
| **Caution: the flag is cleared** | the suspected flag's experiment shows no difference |
| **Caution: leading, not proven** | the leader fails a soft check |
| **Can't prove a cause** | nothing on the call path can be proven |

## A person approves every change

- Hypocenter **proposes** fixes. A person approves or rejects each one, and exactly one decision wins even if several
  people click at once. Turning off a guilty flag automatically is possible only under a *standing approval* a person
  set up, with its own limits.
- Before approval, every fix is **tested on a copy of the graph**, so the case file shows which alerts it should
  clear.
- Flagsmith webhooks are refused without a valid signature. The webhook body size is capped. The organisation API key
  is named `hypocenter`, so every change it makes shows up in Flagsmith's own records as made by it.
- Nothing is called fixed until two separate things agree: what Flagsmith serves (did it land?) and what monitoring
  reports (did it work?).

<a id="track-02-fit"></a>
## Track 02 fit

| Track 02 asks for | Here |
|---|---|
| An agent that works with Flagsmith for you | It reads flag changes and experiment results, judges the flag, reports to Feature Health, and stops the bad variant |
| Flagsmith CLI, API or MCP server | Flagsmith's Admin API, Experiments API, Flags API, webhooks and Feature Health. Hypocenter's MCP server lets an agent start a guarded rollout from a prompt and ask about it; the tool that changes things is marked so the client asks first |
| Saves real time | It catches a bad canary at 5% from Flagsmith's own numbers, before monitoring pages and before anyone ramps it up. From that alert (or a page) to a verdict backed by evidence, a proposed fix, and the flag marked unhealthy where the team already looks, in one investigation |
| A human approves changes | Every fix waits for a person (see above) |
| Clear output | One stamp, Flagsmith's numbers under it, and each check with the query behind it |

## How it decides (short version)

Hypocenter keeps the company in a **FalkorDB graph**: services and who calls whom, owners, deploys, config and flag
changes, pods and nodes, alerts, chat, and past incidents. Four agents work through that graph and hand their work to
each other only through the graph:

1. **Investigator:** follows the alerts down the call graph to every change and failure that could explain them.
2. **Judge:** ranks the suspects.
3. **Skeptic:** puts the leader through the gate's checks and tries to knock it over.
4. **Responder:** proposes the fix, who to page, and the runbook.

The rule: **no path, no blame**. A suspect counts only if a path in the graph connects it to the symptom and the
alerts climb that path in order.

Claude (`claude-opus-5-5`) can play the four agents. Without an API key, the same agents run as a fixed playbook, and
everything in this README works.

The engine was first built for Graph Hacks (WeMakeDevs × FalkorDB), where it is tested against all 360 real failures
of the public RCAEval benchmark. That write-up, with every measured number, is in
[`docs/hypocenter.md`](docs/hypocenter.md).

## Run the tests

```bash
make test          # <!-- claim:tests -->271<!-- /claim --> tests, in Docker
make judge-check   # build, start, every test, then the product's own checks, in about two minutes
```

`tests/test_flagsmith.py` uses payloads recorded from a real self-hosted Flagsmith:
- the signature check;
- reading old and new state from a webhook;
- reading Flagsmith's results as its own verdict;
- G9 clearing the decoy;
- G9 failing when a harmful flag is ignored;
- refusing to call a fix healthy that never landed.

## Limits

- **The shoppers and the payment provider are stand-ins.**
  - The shoppers are a load generator. Everything they touch is real: the services, the bug, the Flagsmith SDK and
    experiment, Prometheus and Alertmanager.
  - The provider is a stub with a realistic latency spread. The bug is real code, but how often it bites depends on
    that spread.
- **G9 needs an experiment.** A flag rolled out without an experiment is judged on timing and the call graph only, and
  G9 says so.
- **Flagsmith lets you refresh results at most every 5 minutes** per experiment.
  - The watchdog's first look comes about 45 s into an experiment.
  - A variant that only starts failing later is seen up to 5 minutes late.
  - A verdict made during an investigation uses the latest results Flagsmith has.
- **One flag-to-service mapping** comes from `FLAGSMITH_SERVICES` or `service: <name>` in the flag's description.
- **Flagsmith's Release Pipelines** (closed beta) are not used: their API isn't in open-source Flagsmith.
- **Kestrel Pay is synthetic.** Its experiments are labelled "simulated" wherever they appear.

## Repository

| Path | What |
|---|---|
| `faultline/flagsmith.py` | the Flagsmith connection: webhooks, experiment sync, Feature Health, the fix |
| `faultline/tools.py` | the graph tools and the evidence gate (G1 to G9) |
| `faultline/agent.py` | the four agents, offline playbook or Claude |
| `flagsmith/` | self-hosted Flagsmith compose, bootstrap, the live demo, the day-one checks, [`FINDINGS.md`](flagsmith/FINDINGS.md) |
| `web/` | the incident room (no build step) |
| `docs/hypocenter.md` | the full write-up: graph model, evaluation, FalkorDB features |

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

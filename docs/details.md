# Hypocenter: the full write-up

The complete account behind the [README](../README.md), as of 29 Nov 2026: every run, how each piece works, what Flagsmith does in it, and the limits. Its tagged numbers are checked against their sources, like the README's.

**[▶ Demo video on YouTube, 2:50](https://youtu.be/Yszbla_KOaY)**

**Every percentage rollout is a randomised experiment you're already running. Hypocenter uses it as proof.**

Checkout breaks, and two flags changed in the last minute. Hypocenter names the flag that did it, using Flagsmith's own
experiment numbers, and clears the one that didn't. A person approves the exact plan, from a link Hypocenter posts to
Slack.
Hypocenter turns off only the guilty variant, then asks Flagsmith what users are actually served before it calls it
fixed.

Built for **Toggle Wars** (WeMakeDevs × Flagsmith), **Track 02: AI Agents and Feature Flags**.

[![Track 02](https://img.shields.io/badge/Toggle%20Wars-Track%2002%20·%20AI%20Agents%20and%20Feature%20Flags-6f42c1)](#track-02-fit)
[![Flagsmith](https://img.shields.io/badge/Flagsmith-self--hosted%20%26%20cloud%20·%20Experimentation%20·%20Feature%20Health-1c2c5b)](#how-flagsmith-does-the-work)
<img alt="tests" src="https://img.shields.io/badge/tests-396%20passing-2ea44f">
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](../LICENSE)

**Try it:** [in your browser, nothing to install](https://rag2102.github.io/hypocenter-flagsmith/replay/) (a recorded
real run, played back) · `make flagsmith-demo` (live, Docker only, no keys) ·
[on your own Flagsmith in 10 minutes](try-it.md) · [▶ the whole recorded run, 78 s](video/replay-run.mp4)

**On your machine, no clone and no build** (the published image and FalkorDB; http://localhost:8090):

```bash
curl -O https://raw.githubusercontent.com/Rag2102/hypocenter-flagsmith/main/docker-compose.quickstart.yml && docker compose -f docker-compose.quickstart.yml up -d
```

Linking it to your own Flagsmith from the same folder is three more commands, in the
[quickstart file](../docker-compose.quickstart.yml)'s header.

**Measured:** on 12 planted two-flag incidents, judged blind, Hypocenter got 11 right and a fresh Claude agent 10
([results](versus/results.md)). On <!-- claim:blame.experiments -->46,800<!-- /claim --> simulated experiments
scored by Flagsmith's own statistics, "blame the newest change" blamed the innocent flag
<!-- claim:blame.newest_innocent -->50.7%<!-- /claim --> of the time; Hypocenter
<!-- claim:blame.g9_innocent -->0.9%<!-- /claim -->. <!-- claim:tests -->396<!-- /claim --> tests.

<img src="img/replay.gif" width="100%" alt="The recorded run played back on the Replay page: new_payment_flow rolls out, checkout_copy_v2 starts five seconds later, payments and checkout alert, the judge is 77% sure on timing alone, Flagsmith's numbers settle it at over 99% (v2 users fail 29.8% against 0.42%; checkout_copy_v2 6.0% against 6.0%, cleared), all 9 checks pass, a person approves turning off only v2, 200 of 200 users are served v1, every alert clears.">

<img src="img/case-28nov.png" width="430" align="right" alt="Hypocenter's case file for the recorded run, INC-501. The stamp reads FLAG GUILTY: TURN IT OFF: v2 users fail 30% vs 0.4%, checkout_copy_v2 cleared by its experiment. new_payment_flow, high confidence over 99%, 9 of 9 checks passed. Flagsmith's card: new_payment_flow guilty, v2 users fail 71 times as often (95% CI 7.6x to 135x); checkout_copy_v2 cleared, 6.0% against 6.0%. 282 users got v2 and 84 failed; with everyone on v2 about 441 would have.">

## The run, in 30 seconds

A real run of `make flagsmith-demo` on self-hosted Flagsmith, 28 Nov 2026. It's the run the browser replay plays.

1. **Two flags change five seconds apart.** `new_payment_flow` v2, which has a real timeout bug, goes to 20% of
   shoppers. Then a harmless pay-button label test, `checkout_copy_v2`, starts on checkout.
2. **Checkout starts failing.** On timing alone the label test looks guiltier: it's the newest change, on the failing
   service. Hypocenter's judge is only **77% sure** which flag did it.
3. **Flagsmith's experiments settle it: over 99% sure.** v2 shoppers fail **71× as often** (29.8% against 0.42%).
   The label test shows **no difference** (6.0% against 6.0%), so it's cleared.
4. **The watchdog read it from Flagsmith 23 s before monitoring paged.** The verdict passes all
   <!-- claim:gate.checks -->9<!-- /claim --> checks; Flagsmith's Feature Health marks the flag unhealthy.
5. **A person approves turning off only v2.** 200 of 200 sampled users are back on v1, and Flagsmith's own MCP server
   confirms v2 is at 0%. The alerts clear and the flag goes back to healthy.
6. **265 s from rollout to a verified recovery.** 84 checkouts failed. With everyone on v2 over the same window,
   about 441 would have.

## What's new here

Kill-switch bots turn off whatever changed last. Hypocenter treats a flag as innocent until Flagsmith's numbers say
otherwise.

- **The decoy, cleared by numbers.** When two flags change together, a percentage rollout already splits users at
  random. If the users who got a flag fail more, the flag is the cause; if they don't, it's cleared. That's check G9,
  on top of eight checks over the call graph ("no path, no blame").
- **The kill switch that doesn't kill.** While a Flagsmith experiment runs, turning its flag off doesn't stop users
  getting the variant. We measured it: flag off, still 64 of 300 users on v2. Hypocenter stops the variant the way
  that works, and a drift audit looks for every flag where the configuration and what users get disagree.
- **The obvious fix, tried first.** Before anyone approves, each fix is applied to a copy of the graph. In this run
  the obvious move, turning off the newest change, cleared nothing; while it stood, about 80 more shoppers a minute
  would have kept failing.
- **A plain flag, proved guilty during the incident.** Most flags go out without an experiment, and then there are
  no numbers to read. So Hypocenter offers a test beside the fix: a person approves turning the flag off for a random
  half of users for two minutes (a Flagsmith percentage split), and Hypocenter measures the error rate before and
  during, from Prometheus. Half the users are out of harm's way at once, and the result convicts or clears the flag.
  In `make flagsmith-diagnostic` (29 Nov) checkout errors went from **29.9% to 14.9%** with the flag off for half:
  **+101%** with it on for everyone (95% CI +79% to +124%), convicted, fixed and verified **340 s** after the rollout.
- **Rollouts that don't collide.** The two-flag mystery is easier to prevent than to solve. Before a rollout,
  Hypocenter checks for another flag rolling out on a connected service in the last 30 minutes. If there is one, the
  rollout, its pull request and the Flags page say so ("timing can't tell the two apart"): wait until it settles, or
  run this one as an experiment so Flagsmith's numbers can separate them.
- **Checking often, without crying wolf.** Reading Flagsmith's 5% afresh at every look paged a person about
  **<!-- claim:blame.paged_flat -->13.8%<!-- /claim -->** of harmless canaries in an hour. The watchdog asks for more
  evidence at each look: **<!-- claim:blame.paged_spent -->2.6%<!-- /claim -->**.

## Why it matters

A flag that does something nobody expected is how small changes become large outages: in 2012 a repurposed flag woke
old code on one of Knight Capital's servers, and the firm lost about $440M in 45 minutes. The questions on call are
always the same: which flag, is it safe to turn off, and did turning it off work?

- **Minutes, not a page.** Caught from Flagsmith's numbers before monitoring paged, approved, fixed and verified in
  under five minutes.
- **It fits how a team already works.** The verdict and a one-tap **Review and approve** link go to Slack. A pull
  request that touches a flag gets a comment saying ship, review or hold, and why
  ([flag-check](../.github/workflows/flag-check.yml)), for example that the flag caused INC-501 and should start at 5%.
  A flag that caused an incident carries a tag in Flagsmith, so the next rollout is refused above 5% unless a person
  overrides.
- **Usable on your Flagsmith.** `make connect` links cloud or self-hosted in about 10 minutes, with a webhook or by
  polling, read-only if you'd rather start that way. Plain on/off flags work too: without an experiment, a flag is
  judged on timing and the call graph, and the stamp says so.
- **Found in Flagsmith while building it:** the kill switch that doesn't kill, and a completed experiment that keeps
  serving its variant. Both are [written up for Flagsmith](../flagsmith/upstream-issue-kill-switch.md).

## Adopt it in three steps

Each step is useful on its own, and none needs the next. One container and FalkorDB; no LLM key (with one, Claude's
spend has a hard cap).

| Step | What you get | What it needs |
|---|---|---|
| **1. Watch** | When something breaks, the flag that did it, and the exact change to make. Read-only: Hypocenter never writes to Flagsmith; it sees you make the change and checks it landed and worked. | `make connect READ_ONLY=1`: an organisation API key, a few lines listing your services, and alerts from your monitoring (Alertmanager, Grafana, or any tool that can post JSON) |
| **2. Guard pull requests** | A comment on every pull request that touches a flag: ship, review or hold, and why (it caused an incident before, its experiment says users fail more, an open incident points at it). A hold fails the check. | the [flag-check](../.github/workflows/flag-check.yml) workflow, pointed at your Hypocenter |
| **3. Approve fixes** | The verdict in Slack with **Review and approve**. Approving turns off only the guilty variant, then checks what users are served and that the alerts cleared; every fix can be undone. | write access for the key, and a Slack incoming webhook |

Plain on/off flags work at every step. Experiments add Flagsmith's own numbers to the verdict, and `guarded_rollout`
starts one at 5%.

**Contents:** [What happened in our runs](#what-happened-in-our-runs) · [Try it](#try-it) ·
[The story in three beats](#the-story-in-three-beats) · [How it fits together](#how-it-fits-together) ·
[In Flagsmith's own dashboard](#in-flagsmiths-own-dashboard) · [On your own Flagsmith](#on-your-own-flagsmith) ·
[What we found in Flagsmith](#what-we-found-in-flagsmith) · [How Flagsmith does the work](#how-flagsmith-does-the-work) ·
[A person approves every change](#a-person-approves-every-change) · [Track 02 fit](#track-02-fit) ·
[How it decides](#how-it-decides) · [Run the tests](#run-the-tests) · [Limits](#limits)

## What happened in our runs

Every run below was on self-hosted Flagsmith except the one on **Flagsmith cloud**, on 22 Nov 2026 unless it says
otherwise, and is logged step by step in
[flagsmith/FINDINGS.md](../flagsmith/FINDINGS.md).

| Run | What happened |
|---|---|
| **Two flags, one guilty**<br>`make flagsmith-demo` | The judge was **77% sure on timing alone** and **over 99%** with Flagsmith's experiments. The decoy was cleared (5.2% vs 6.2%). Rollout to approved fix: **125 s**. With everyone on v2: about **413** failed checkouts. |
| **What the obvious fix would have done**<br>`make flagsmith-demo`, 26 Nov | The obvious move turns off the newest change, the harmless label test. On a copy of the graph it **clears nothing**: checkout and payments keep failing, still explained by `new_payment_flow`. While it stood, v2 would have kept failing about **83 more shoppers a minute**. |
| **One country breaks, fixed for it only**<br>`make flagsmith-segment`, 26 Nov | v2 sent yen charges 100× too large. The whole path stayed near **1.5%** errors; only Japan paged. Of the 400 newest identities in Flagsmith, **86** got v2. The fix was a segment override for `country = JP` alone: **100 of 100** JP identities got v1 and **21 of 100** US ones kept v2. Verified **278 s** after the rollout. |
| **A canary monitoring never noticed**<br>`make flagsmith-canary` | Monitoring peaked at 3.4% errors: **no page**. Caught about 55 s in: v2 shoppers failed **32% vs 0.5%**. **63** shoppers got v2 and **20** failed; with everyone on it, about **367**. |
| **Stopped with no person**<br>`make flagsmith-canary AUTOSTOP=1` | **88 s** from rollout to verified recovery. **57** got v2 and **14** failed; with everyone on it, about **287**. |
| **A clean canary, ramped**<br>`make flagsmith-ramp` | 5% → 20% in one approved step. **20 of 100** sampled users got the new label, and Flagsmith showed 20%. |
| **A plain flag, proved during the incident**<br>`make flagsmith-diagnostic`, 29 Nov | `fast_provider_timeout`, a plain on/off flag with a real bug, went on for everyone with no experiment: errors reached **30%** and G9 had nothing to read. A person approved a **diagnostic split**: **99 of 200** sampled users got it off, and checkout errors fell from **29.9% to 14.9%** (2,600 and 2,363 requests; **+101%** with it on, 95% CI +79% to +124%). Convicted, 9 of 9; the fix turned it off for everyone (**200 of 200**), the split came down by itself, verified **340 s** after the rollout. |
| **A kill switch that didn't kill**<br>`make flagsmith-drift` | The flag read *off*, but **100 of 100** sampled users still got it. The audit named the running 50/50 experiment and the fix. |
| **A flag that remembers**<br>after the canary fix | Flagsmith now shows the tag **INC-501 · 22 Nov** on the flag. The next rollout at 20% was **refused**: 5% or less, unless a person overrides. |
| **A project it had never seen**<br>`make connect`, Northwind | Polling saw the flag change **15 s** later. Confirmed **9 of 9** with no experiment. In read-only mode it **wrote nothing** to Flagsmith. |
| **On Flagsmith cloud**<br>`make northwind-cloud`, 26 Nov | The same project on Flagsmith cloud's free plan, with an organisation API key. Cloud's environments use **feature versioning**, which refuses the usual flag update, so the fix now publishes a new version of the flag. Confirmed **9 of 9**; after approval **200 of 200** users were served off, then verified. The fix for one country worked there too: **100 of 100** JP users off, **100 of 100** US users kept the flag. Flagsmith's hosted MCP server answered with **54** tools. |
| **Experiments on Flagsmith cloud**<br>`make northwind-cloud-experiment`, 27 Nov | Two flags as real Flagsmith experiments on cloud's free plan, **1,132** simulated searchers through the official SDK, Flagsmith's managed warehouse and its engine. The watchdog paged by itself at its first look (v2 **38% vs 0.8%**, chance 1.6%), before monitoring. **9 of 9**: G9 blamed `search_ranker` on Flagsmith's numbers (95% CI +414% to +9121%) and its own experiment cleared the newer decoy (41 of 460 vs 38 of 461). Over 99% sure, against 77% on timing alone. Approved: **200 of 200** users on control in 11 s; verified; Feature Health unhealthy, then healthy. |
| **Blaming an innocent flag**<br>`make blame-eval`, 26 Nov | **<!-- claim:blame.experiments -->46,800<!-- /claim -->** simulated experiments, scored by Flagsmith's own `stats.py`. With two flags changed and one guilty, "blame the newest change" blamed the innocent one **<!-- claim:blame.newest_innocent -->50.7%<!-- /claim -->** of the time; Hypocenter's experiment check **<!-- claim:blame.g9_innocent -->0.9%<!-- /claim -->**, because it calls a flag guilty only once Flagsmith's 95% interval is clear of zero (on Flagsmith's 5% alone: **<!-- claim:blame.g9_innocent_5pct -->2.4%<!-- /claim -->**). Reading Flagsmith's 5% afresh at every look, the watchdog paged a person about **<!-- claim:blame.paged_flat -->13.8%<!-- /claim -->** of harmless canaries in an hour. It now asks for more evidence at each look: **<!-- claim:blame.paged_spent -->2.6%<!-- /claim -->**, still catching **<!-- claim:blame.caught_spent -->89.5%<!-- /claim -->** of buggy canaries within 30 minutes (median **<!-- claim:blame.median_min -->6 min<!-- /claim -->**). A buggy variant whose failing users crash before Flagsmith records them looks healthy: its experiment cleared the guilty flag **<!-- claim:blame.lost_before -->45.9%<!-- /claim -->** of the time. Hypocenter now checks the split first: **<!-- claim:blame.lost_after -->28.3%<!-- /claim -->**. [How](../flagsmith/FINDINGS.md#blaming-an-innocent-flag-26-nov-2026) |
| **Against a fresh Claude agent, blind**<br>`make versus`, 28 Nov | 12 planted incidents: two flags change minutes apart, each a Flagsmith experiment (the harmless change newer, the bug on the user-facing service, thin data, something else broke, a variant with no key, failures hidden from Flagsmith). A fresh Claude agent per case got the evidence an on-call engineer would pull from Flagsmith and monitoring, no tools and no answers. **Hypocenter 11 of 12 right, Claude 10**; neither named an innocent flag. Hypocenter took **0.2 s** from the alerts to a checked verdict; Claude 6 to 14 s with the evidence already gathered for it. [Results](versus/results.md) |
| **Planted faults with decoys**<br>`python -m faultline.eval` | The planted change ranked first in **<!-- claim:planted.range -->94.5–96.8%<!-- /claim -->** of held-out seeds. "Blame the most recent change" gets 50%. |

## Try it

**In your browser, nothing to install:** [the recorded run](https://rag2102.github.io/hypocenter-flagsmith/replay/)
on GitHub Pages: the incident room, the Flags page, and Replay, which plays the whole run back step by step.

**In 10 seconds, with no Docker:** `make judge` (or `python3 scripts/judge.py`) opens the same recorded real run of
`make flagsmith-demo`: the case file, Flagsmith's numbers, the gate, the approved fix and its verification, as the app
answered them, and "Run the four agents" plays their investigation back step by step. It needs Python 3 and nothing
else; approving is off there.

**Live:**

```bash
make flagsmith-demo     # two flags, one guilty: the incident on the right, start to finish
make flagsmith-canary   # a 5% canary that monitoring never notices, caught from Flagsmith's numbers
make flagsmith-canary AUTOSTOP=1   # the same, stopped by a standing approval with no person in the loop
make flagsmith-ramp     # a clean 5% canary taken up to 20%, one approved step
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
- the incident room at **http://localhost:8090**. It opens on the Flagsmith story: the live incidents, and the case
  file beside them. **Guided demo** walks you through it with a pointer on each part. The nav has **Flags** (every
  flag: its experiment, Feature Health, the incidents it caused, and whether its next rollout should ship or hold),
  **Replay** (a recorded run, step by step, with a clean view for screen recording) and **Results**; the
  *Flagsmith view / Everything else* switch opens every company and demo;
- Flagsmith at **http://localhost:8000** (the login is in `flagsmith/local-credentials.env`);
- Prometheus at **:9090**.

`make flagsmith-down` stops it all. To run it on **your own Flagsmith and services**, follow
[Try it on your own Flagsmith in 10 minutes](try-it.md).

<table>
<tr><td width="50%"><img src="img/ui-room.png" alt="The Flagsmith room: the live incident's call graph and its case file, the stamp reading FLAG GUILTY"><br><sub><b>The incident room.</b> The live incident: the path from the flag to what broke, and the case file.</sub></td>
<td width="50%"><img src="img/ui-tour.png" alt="The guided demo: the page dimmed, one part of the case file ringed, a card beside it explaining it"><br><sub><b>Guided demo.</b> A pointer on each part of the room, explained beside it.</sub></td></tr>
<tr><td><img src="img/ui-flags.png" alt="The Flags page: a card per flag with its next-rollout check, its experiment's numbers, the drift audit and the incidents it caused"><br><sub><b>Flags.</b> Every flag in Flagsmith, and whether it's safe to touch.</sub></td>
<td><img src="img/ui-replay.png" alt="Replay: the recorded run's timeline, the system with its flags, and Hypocenter's evidence building up"><br><sub><b>Replay.</b> The recorded run, step by step, ready to screen-record.</sub></td></tr>
</table>

## The story in three beats

### 1. Roll out from a prompt

Add Hypocenter to Claude Code (or any MCP client) and ask for the rollout:

```bash
claude mcp add hypocenter -- docker compose --project-directory "$PWD" exec -T app python -m faultline.mcp_server   # in the repo folder
claude mcp add --transport http flagsmith http://localhost:8001/mcp --header "Authorization: Api-Key <key>"
```

The second line adds **Flagsmith's own MCP server**, which `make flagsmith-up` runs beside Flagsmith. Use
`https://mcp.flagsmith.com` for Flagsmith's cloud. With both, Claude can start the rollout through Hypocenter and
look at the experiment through Flagsmith.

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

**Then up one step at a time.** When the guardrail is clean on fresh numbers, `rollout_status` shows the next step
and **`ramp_rollout`** takes it: 5% → 20% → 50%, with a person approving each step. In `make flagsmith-ramp`:
- the label test's guardrail read 0 of 55 failing against 0.5% of 1,027, so no difference;
- Hypocenter said "ready" 65 s in;
- after approval, 20 of 100 sampled users got the new label, and Flagsmith showed 20%.

### 2. Caught at 5%, before anyone pages

A canary is small on purpose, and that's why monitoring misses a bad one. At 5% of shoppers, a variant that fails a
fifth of its users moves the overall error rate by about one point, under every paging threshold. Flagsmith's
experiment sees the split plainly, but Flagsmith only shows it on the experiment page. Guardrail metrics have no
alert and no automatic stop.

Hypocenter's **guardrail watchdog** reads it. It takes a first look about 45 s into a rollout, then checks as often
as Flagsmith allows. When a guardrail says a variant is losing, it raises an alert. That alert goes through the same
investigation and human approval as a page. The watchdog never changes a flag itself.

| `make flagsmith-canary`, 22 Nov 2026 | |
|---|---|
| Monitoring | peaked at **3.4%** errors. **No page** |
| Watchdog | "v2 shoppers fail **32% vs 0.5%** without it (n 63 and 1,093)", about 55 s in |
| Hypocenter | confirmed, 9 of 9 checks; Flagsmith Feature Health **Unhealthy** |
| After approval | v2 at 0%, 200 of 200 shoppers on v1, the watchdog's alert resolved, **Healthy** |
| Rollout to approved fix | **114 s**, 59 s of it a person reading the case. Verified recovery about 20 s later |
| What it cost | **63 shoppers got v2, and 20 of them failed.** With everyone on v2 over the same window: about **367** failures |

If monitoring pages as well, it stays one incident. When checkout pages after payments, the incident climbs up to
what users see, and Hypocenter looks again.

**Two thresholds, as Spotify's Confidence does it.** Under a 5% chance of beating control, the watchdog alerts a
person. A **standing approval** stops a flag without a person only when three things hold:
- the evidence is overwhelming: **under 1%**;
- it's still a canary: **at most 10% of users**;
- the case is proven.

Anything else waits for a person, with the reason written down. With `AUTOSTOP=1`:
- the standing approval fired on the first look;
- **88 s from rollout to verified recovery, with no one in the loop**;
- 57 shoppers got v2 and 14 failed. With everyone on it, about 287 would have.

Checking this often would be "peeking" if it were picking winners to ship. It only stops canaries, where a false
stop costs little and a missed one costs users: [why that's safe](flagsmith.md#isnt-checking-this-often-peeking).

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
| Flagsmith's experiment | **no difference**: 5.2% vs 6.2% (95% CI −52% to +22%) | **37× as often**: 27% vs 0.7% (chance it's better 0.2%) |
| Verdict | **cleared**: fails G3, G4, G5 and G9 | **guilty**: all 9 checks |

Two independent kinds of evidence agree. The call graph and the alert order are Hypocenter's; the random split is
Flagsmith's. The judge's confidence counts both: **77% (medium) on timing alone, over 99% (high)** with the
experiments. When the two disagree, G9 fails and the stamp says *Caution*.

**Then the fix, and a surprise.** While an experiment runs, **turning the flag off doesn't stop users getting the
new variant**. We measured it on self-hosted Flagsmith:

| What we did | What 300 sampled users were served |
|---|---|
| Flag **off** | still 64 on v2 |
| Flag off **and the experiment paused** | still 64 on v2 |
| The experiment's rollout set to **0% for v2** | **300 of 300 on v1** |

An agent that "turns the flag off" would report success while checkout keeps failing. So after a person approves,
Hypocenter pauses the experiment and sets the guilty variant to 0%. Then it **asks Flagsmith what 200 users are
actually served**. It also reads the flag's configuration through **Flagsmith's MCP server** (`get_experiment`).
It calls the fix applied only when both say v2 is gone. Flagsmith hears "healthy" only after the fix landed **and**
the alerts cleared.

**Then the cleanup.** v2 is now proved broken and turned off, so its code is dead weight someone could switch back
on. Like Uber's Piranha, Hypocenter proposes the diff that deletes it, for the service's owners to review. On the
shop, it removes `NewProviderClient`, the class with the timeout bug, and its `"v2"` entry. It also adds the Flagsmith
step: remove the variant, then archive the flag. Nothing is merged without a person.

## How it fits together

```mermaid
flowchart TB
  cc["Claude Code"] -- "guarded_rollout · ramp_rollout (MCP)" --> roll
  mon["Prometheus + Alertmanager"] -- "pages" --> judge
  subgraph hc["Hypocenter"]
    roll["Guarded rollout"]
    watch["Watchdog<br/>guardrails · drift audit · polling"]
    judge["Judge + evidence gate<br/>G1–G9 on a FalkorDB graph"]
    ok(["A person, or a standing approval"])
    fix["Fix, then two checks"]
    clean["Cleanup diff for the owners"]
  end
  subgraph fs["Flagsmith"]
    exp["Flags and experiments"]
    fh["Feature Health"]
    chk["Flags API · Flagsmith's MCP server"]
  end
  roll -- "starts the experiment" --> exp
  exp -- "results · flag changes" --> watch
  watch -- "guardrail alert" --> judge
  judge -- "unhealthy, with the evidence" --> fh
  judge -- "proposed fix" --> ok --> fix
  fix -- "guilty variant to 0%" --> exp
  fix -- "what users get · what the configuration says" --> chk
  fix -- "healthy, once landed and the alerts cleared" --> fh
  fix --> clean
```

Flagsmith is both the evidence and the place where things change. Hypocenter reads its experiments and flag
changes, reports to its Feature Health, and changes a flag only after a person approves (or a standing approval, on a
small canary with overwhelming evidence). Every fix is then checked twice: through the Flags API and through
Flagsmith's MCP server.

## In Flagsmith's own dashboard

What a team sees in Flagsmith during one run of `make flagsmith-canary`:

**1. The verdict, in Feature Health.** Hypocenter marks the flag *Unhealthy*, with its evidence and a link back to
the case file:

<img src="img/toggle-wars-feature-health.png" width="760" alt="Flagsmith's Feature Health tab for new_payment_flow: an unhealthy event from the webhook provider titled 'Hypocenter: new_payment_flow (v2) caused INC-501', with the evidence (all 9 checks; v2 users 31% vs 0.2% failing, chance it beats control under 0.1%) and a link to the Hypocenter case file">

**2. The fix, in the experiment.** The experiment is paused with v2 at 0%. Flagsmith's own analysis shows v2 failing
30.5% against 0.2%, but still says *Collecting data*, with no verdict. That's why Hypocenter computes the chance from
Flagsmith's counts when Flagsmith gives none:

<img src="img/toggle-wars-experiment-fixed.png" width="760" alt="Flagsmith's experiment page: new_payment_flow v2 at 5% (guarded by Hypocenter), Paused; rollout configuration Control 100%, v2 0%; analysis table with control 1,447 exposures at 0.2% and v2 59 exposures at 30.5%, delta 'Collecting data...'">

**3. The flag remembers.** Once the fix is verified, Hypocenter tags the flag in Flagsmith with the incident
(`INC-501 · 22 Nov`). The tag's description says what happened and how it was fixed: *"new_payment_flow v2 caused
INC-501 on payments: its users failed 31.6% vs 0.3% without it… Fixed: paused experiment 35 and set v2 to 0%,
verified by monitoring. Cleanup proposed."* Anyone opening the flag sees it, even from Flagsmith's own dashboard.
The next `guarded_rollout` reads it and refuses more than 5% unless a person overrides: *"new_payment_flow has
caused 1 incident before: start at 5% or less."*

<img src="img/toggle-wars-flag-memory.png" width="760" alt="Flagsmith's features list: new_payment_flow carries a red tag 'INC-501 · 22 Nov' added by Hypocenter">

**4. The kill switch that doesn't kill, found by the drift audit.** The flag's toggle says *off*, but its 50/50
experiment is still running. On the right, Hypocenter reports all 100 sampled users still on the flag, names the
experiment, and gives the fix (`make flagsmith-drift`):

<img src="img/toggle-wars-drift.png" width="900" alt="Left: Flagsmith's features list with checkout_copy_v2 toggled off, and its 'Pay-button label test' experiment Running with Control 50% and v2 50%. Right: Hypocenter's drift audit: checkout_copy_v2 is off, but 100 of 100 sampled users still get it; experiment 33 (running) serves v2 to 50%; fix: set v2 to 0% in experiment 33">

## What it's worth to a team

- **Fewer users hurt.** In the canary run, a bad variant failed **20** checkouts before it was stopped. With everyone
  on it over the same window it would have been about **367**, from the experiment's own rates. The case file shows
  this for every guilty flag.
- **Minutes, not a page.** From the rollout to an approved fix took **under 2 minutes**, and monitoring never paged.
  Most of that was a person reading the case.
- **The right flag.** When two flags change together, Hypocenter turns off only the one Flagsmith's numbers convict.
  The other stays on.
- **Usable tomorrow.** One command connects it to your own Flagsmith, cloud or self-hosted, with or without
  experiments, and read-only if you'd rather start that way. Below.

<a id="on-your-own-flagsmith"></a>
## On your own Flagsmith

**Step by step, with a test incident:** [Try it on your own Flagsmith in 10 minutes](try-it.md). Without cloning the
repo: [docker-compose.quickstart.yml](../docker-compose.quickstart.yml) runs the published image, and its header has the
three commands that link it to your Flagsmith (read-only if you like).

```bash
cp services.example.yml services.yml       # your services and who calls whom: a few lines
make connect FLAGSMITH_URL=https://api.flagsmith.com FLAGSMITH_API_KEY=<organisation API key>
make connect-up                            # Hypocenter on http://localhost:8090, linked to your Flagsmith
```

`make connect` finds your project and environment, asking when there's more than one. Then it:
- **maps each flag to a service.** It reads `service: <name>` in the flag's description, a `service:<name>` tag, or
  `flags:` in services.yml. Otherwise it asks once and remembers the answer;
- **picks how it hears about flag changes.** It sets up a signed webhook when Flagsmith can reach Hypocenter
  (`PUBLIC_URL=...`). Otherwise it **reads the flags every 15 s**, which works behind a firewall;
- **works without experiments.** A flag is then judged on timing and the call graph, and the stamp says so. An
  experiment adds Flagsmith's numbers, and `guarded_rollout` starts one;
- **offers read-only mode** with `READ_ONLY=1`. Hypocenter never writes to Flagsmith. It tells you exactly what to
  change, sees you change it, and checks the fix landed;
- **prints what it found.** Point Alertmanager (or Grafana) at the address it gives. Any other monitoring tool,
  Datadog, New Relic, Sentry or PagerDuty, posts a little JSON to `/api/<tenant>/alerts` instead
  (`{"service": "checkout", "summary": "...", "severity": "critical"}`; examples in [try-it](try-it.md#5-go-further-optional)).

**Checked on a project it had never seen.** `make northwind` sets up a second Flagsmith organisation with none of the
demo's names: Northwind Search, with flags `search_v3`, `ranking_boost` and `dark_mode`. Then it connects it and runs
an incident:

```
  flags        3 found, 2 mapped to services
                 dark_mode      not mapped: add it under flags: in services.yml, or 'service: <name>' to its description
                 ranking_boost  → ranking  (tag)
                 search_v3      → search-api  (description)
  changes      polling the flags every 15 s (no public URL needed)
  experiments  none yet: verdicts use timing and the call path. An experiment adds Flagsmith's own numbers; ...
```

| Northwind Search, 22 Nov 2026 | read-write | read-only (`READ_ONLY=1`) |
|---|---|---|
| A person turns `search_v3` on in Flagsmith | seen by polling 15 s later | seen 15 s later |
| Alerts on search-api, then web | `search_v3` guilty, **9 of 9** checks, no experiment | the same |
| A person approves | Hypocenter turns it off; **200 of 200** users served off | Hypocenter writes **nothing** and says what to change |
| The fix lands | Flagsmith reports it off | the person turns it off; Hypocenter sees it 9 s later |
| Alerts resolve | verified | verified |

Only the alerts were posted by hand, since there's no Northwind workload. Running it five times on the same project
found two bugs real use would hit:
- the same flag turned on, off and on again left its earlier changes in as rival suspects;
- the last incident's cleared alerts made the service look like it was already failing.

Both are fixed and tested.

## What we found in Flagsmith

Building on Flagsmith for real turned up two problems that could leave a broken variant in front of users:
- **The kill switch that doesn't kill** (above).
- **Completing an experiment can strand its variant.** An experiment completed while v2 was still at 20% kept serving
  v2 to about 20% of users. Flagsmith then refused every change to it through the experiment API and the segment
  API, and deleting the experiment didn't stop it either.

Hypocenter handles both: it treats a stranded experiment as still live, and refuses to call a fix done that users
don't see. And it **looks for them**. Every 10 minutes, the **flag drift audit** compares each flag's configuration,
read through Flagsmith's MCP server, with what 100 sampled users get. It reports every flag where the two disagree,
with the cause and the fix. In `make flagsmith-drift` a person turns a flag off during a 50/50 test. Flagsmith's page
says *off*; the audit finds all 100 users still on the flag, names the running experiment as the cause, and gives the
fix: set v2 to 0% in it. Both are written up for Flagsmith in
[`flagsmith/upstream-issue-kill-switch.md`](../flagsmith/upstream-issue-kill-switch.md). Every API gotcha we hit is in
[`flagsmith/FINDINGS.md`](../flagsmith/FINDINGS.md).

## How Flagsmith does the work

Take Flagsmith away and the flag verdict, the early warning, the report and the fix have nothing to stand on.

| Step | Flagsmith feature | In Hypocenter |
|---|---|---|
| A rollout | **Experiments API** | `guarded_rollout` starts it with a guardrail metric |
| A flag changes | **`FLAG_UPDATED` webhook**, HMAC-signed, or the **Admin API's flag states**, read every 15 s | a change in the graph, with the old and new state |
| Early warning | **Experimentation results** on guardrail metrics | the watchdog's alert, even at 5% |
| The evidence | **Experimentation results**: lift, credible interval, chance to beat control | gate check **G9** |
| The verdict | **Feature Health** | the flag marked *Unhealthy*, with the evidence and a link to the case |
| The fix | **Admin API**, key named `hypocenter` | the guilty variant set to 0%, after a person approves |
| Did it land? | **Flags API** and **Flagsmith's MCP server** | what 200 identities are actually served, and what the configuration says (`get_experiment`, `list_project_features`): both must agree |
| Did it work? | **Feature Health** | *Healthy* only after the fix landed and the alerts cleared |

The case file shows all of it in its **Flagsmith card** (on the right, above).

## A person approves every change

- **Every fix is a proposal.** A person approves or rejects it, and exactly one decision wins even if several people
  click at once.
- **The proposal comes to you in Slack.** Set `HYPOCENTER_SLACK_WEBHOOK` to a Slack incoming webhook (or pass
  `SLACK_WEBHOOK=` to `make connect`). For every live incident Hypocenter posts the verdict, Flagsmith's numbers, the
  exact change and what it was proved to clear, with **Review and approve** opening the case file at that fix's
  approve button. It posts again when a standing approval stops a canary and when monitoring verifies the fix.
  The decision itself stays in Hypocenter, next to the plan, the drift check and the undo. An incoming webhook needs no
  Slack app and no public address, and its address is never logged, returned by the API or written to the graph.
- **Fixes are tested first.** Each one is tried on a copy of the graph before approval, so you can see which alerts
  it should clear.
- **The rollout tool asks first.** `guarded_rollout` is marked as a change, and 35 read tools are marked read-only.
  On a public server, the tools that change things aren't offered.
- **Webhooks are checked.** Flagsmith webhooks without a valid signature are refused.
- **You see the exact change, and the way back.** A flag fix shows what approving does in Flagsmith (for example
  "pause experiment 54; set v2 from 20% to 0%") and its exact undo, on the state it was proposed on, and both as
  **Flagsmith CLI** commands to run by hand (`flagsmith flag disable`, or `flagsmith api` for an experiment), with no
  key written out. Read-only mode hands you those commands.
- **Approval is for the exact plan.** Each fix is proposed on a fingerprint of the flag's state in Flagsmith. If the
  flag changed since the proposal (someone ramped it, or already turned it off), approving is refused, says what
  changed, and the plan is redone.
- **Every flag fix can be undone.** Hypocenter keeps the flag's state from just before the fix; **Undo this fix**
  proposes putting it back (the split, and the experiment started again), and a person approves that too.
- **Your key stays in `connect.env`.** A test runs a whole incident on a connected project with a dummy API key and
  webhook secret, then searches every graph property, API response, MCP tool result (`run_cypher` included) and log
  line for them. It found `make connect`'s report carrying both in plain text (printed nowhere, but one log line
  away); they're masked now.
- **Claude's spend has a hard cap.** With `ANTHROPIC_API_KEY` set, every Claude request is checked before it is sent
  against `HYPOCENTER_CLAUDE_TOKENS` (2 million tokens by default), on one ledger every process shares. Past the cap
  nothing is sent: the offline playbook answers, and the case file says why.
- **No key gets into git.** `make hooks` installs a pre-commit check that refuses credential files (`connect.env`,
  `.env`, the local Flagsmith credentials) and anything that looks like a key.
- **A few noisy users can't convict a flag.** The evidence is Flagsmith's experiment, which counts each identity
  once, not each request, so a handful of users retrying can't turn 0.4% into 30%.
- **An experiment with a broken split is not evidence.** If users weren't split as the experiment says (Flagsmith's
  sample ratio check, or the same test run by Hypocenter while the split holds), it can't blame or clear a flag.
- **Nothing is called fixed on one signal.** What Flagsmith serves (did it land?) and what monitoring reports (did
  it work?) must both agree.

<a id="track-02-fit"></a>
## Track 02 fit

| Track 02 asks for | Here |
|---|---|
| An agent that works with Flagsmith for you | It starts guarded rollouts, watches their experiments, judges flags in an outage, reports to Feature Health, and stops the bad variant |
| Flagsmith CLI, API or MCP server | **Flagsmith's own MCP server** checks every fix, beside Claude Code. Every fix and its undo also come as **Flagsmith CLI** commands, each kind run as generated on cloud and self-hosted. Plus the Admin, Experiments, Flags, webhook and Feature Health APIs, driven from Hypocenter's MCP tools |
| Saves real time | A bad canary caught at 5% and fixed in under 2 minutes, before anyone pages: 20 failed checkouts instead of about 367 |
| Works on your Flagsmith | `make connect`: cloud or self-hosted, any project, a webhook or polling, with or without experiments, read-only if you like |
| A human approves changes | Every fix, and the rollout tool itself; the fix comes to Slack with a one-tap link to its approve button |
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
make test          # <!-- claim:tests -->396<!-- /claim --> tests, in Docker
make judge-check   # build, start, every test, then the product's own checks
make smoke         # every page in a real browser (Playwright's image): no script errors, the tour, Replay, Flags
```

The Flagsmith tests use payloads recorded from a real self-hosted Flagsmith, and cover the cases that went wrong in
real runs (`tests/test_flagsmith.py`). `tests/test_flagsmith_replay.py` replays 46 real answers from self-hosted
Flagsmith and Flagsmith cloud (`make record-flagsmith`, keys removed): Hypocenter's own code reads them, and the fake
Flagsmith the other tests use must answer in the same shape.

## What's real and what's simulated

| Real | Simulated |
|---|---|
| Flagsmith itself: self-hosted (the open-source image, set up from nothing) and Flagsmith cloud's free plan | The shoppers and searchers: a load generator and scripted visitors, no real customers |
| The flags, variants, segments, experiments, exposures and events (the official Python SDK), and the results and statistics (Flagsmith's own engine) | The payment provider: a stub with a realistic latency spread |
| The shop's bug: a real units typo in the new payment client's timeout, behind `new_payment_flow` v2 | The alerts in the Northwind and cloud runs: posted by hand in Alertmanager's format (no Northwind workload) |
| In `make flagsmith-demo`: Prometheus and Alertmanager paging on the shop's real errors | The built-in Kestrel Pay world and its incidents (labelled as such) |
| Every fix: written to Flagsmith, then checked by asking Flagsmith what 200 users are served, and by its MCP server | `make blame-eval` and `make versus`: identities simulated, scored by Flagsmith's own `stats.py` |
| Feature Health events, incident tags, webhooks, the CLI commands (each kind run as generated) | |

## Limits

- **Two parts are stand-ins.** The shoppers are a load generator, and the payment provider is a stub with a realistic
  latency spread. Everything they touch is real.
- **Without an experiment there's no G9 evidence**, until a person approves a diagnostic split. Until then a flag is
  judged on timing and the call graph, and the stamp says so. The split compares the error rate before and during,
  not two groups side by side (the shop's metrics don't say who had the flag), so a change landing during those two
  minutes could blur it; the split is random and short to keep that unlikely, and it needs Prometheus.
- **Cleanup proposals cover Python only, and simple patterns:** variant-keyed dicts and `== "<variant>"` branches.
  Anything else is listed, not changed.
- **Polling doesn't know who made a change.** Flagsmith's flag states don't say; the webhook does.
- **Read-only is Hypocenter's promise, not the key's.** Flagsmith's organisation API keys can write. Hypocenter
  refuses every write itself, at the one place it calls Flagsmith.
- **Flagsmith's engine sometimes returns the counts but no verdict.** Seen live: 60 of 205 failing against 3 of 912,
  and no inference for v2. Hypocenter then computes the chance from the counts (Beta-binomial) and labels it as its own.
- **The watchdog trades a little speed for fewer false pages.** Asking for more evidence at each look means a weak
  bug on a small, quiet canary is caught less often: a variant failing 3× as often, at 5% of 100 users a minute, was
  paged within 30 minutes about 43% of the time, against 75% before (`make blame-eval`). Strong bugs are caught as fast
  as before.
- **A flag is called guilty only once the interval clears zero.** Under Flagsmith's 5% with its 95% interval still
  spanning zero, the case file says "leans worse, not proven: it needs more traffic" and judges on timing and the path.
  So a real bug on thin traffic is named less often (74.2% of incidents, against 78.0% on the 5% alone), and when
  something else broke, a harmless flag changed just before was blamed by its experiment
  **<!-- claim:blame.elsewhere -->1.4%<!-- /claim -->** of the time, against
  **<!-- claim:blame.elsewhere_5pct -->4.3%<!-- /claim -->**. The graph checks (G1 to G8) come on top of both.
- **The split check needs a split that held.** Flagsmith's counts are totals since the experiment started, so after a
  ramp or a change to its rollout Hypocenter skips its own sample ratio check. Flagsmith's own check didn't run on any
  experiment we made: it reads the split from the environment's default, not the experiment's rollout.
- **Flagsmith allows one results refresh every 5 minutes** per experiment. A variant that only starts failing later
  can be seen up to 5 minutes late.
- **Flagsmith's Release Pipelines** (closed beta) aren't used: their API isn't in open-source Flagsmith.
- **The built-in demo company, Kestrel Pay, is synthetic.** Its simulated experiments are labelled that way.

## More

- [`docs/flagsmith.md`](flagsmith.md): how each piece works in detail. It covers the watchdog, the climbing
  incident, `guarded_rollout`'s refusals, every stamp, the MCP annotations, and the data Hypocenter keeps.
- [`flagsmith/FINDINGS.md`](../flagsmith/FINDINGS.md): every run, number and Flagsmith gotcha, as it happened.
- [`docs/hypocenter.md`](hypocenter.md): the engine, from Graph Hacks. It covers the graph model, the
  evaluation on 360 real RCAEval failures, and the FalkorDB features.

## License

Apache-2.0. See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).

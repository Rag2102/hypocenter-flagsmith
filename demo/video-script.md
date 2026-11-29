# Hypocenter: the video

About 3 minutes, for Toggle Wars, Track 02. About 430 words of narration, at a calm pace.
Check the submission page for a length limit. If it's 2 minutes, cut scenes 6 and 7: the 2-minute cut is marked ✂.

Judges score **use of Flagsmith, impact and creativity**. Each scene below says which one it earns, so you know
what can't be cut.

---

## Before you record (about 15 minutes)

1. **A clean stack.** Close other apps; set the screen to 1920×1080 and the browser zoom to 110%. Hide the
   bookmarks bar.
2. **Optional: Slack.** For the one-tap approve shot (scene 7): create an incoming webhook in a Slack workspace of
   your own (api.slack.com/apps → Incoming Webhooks), then in the terminal you'll record from:
   ```bash
   export HYPOCENTER_SLACK_WEBHOOK='https://hooks.slack.com/services/...'
   ```
   Without it, skip the Slack shot. Nothing else changes.
3. **Windows you'll switch between** (put each in its own browser tab, in this order):
   - `http://localhost:8090/app`: Hypocenter, the incident room (Flagsmith view)
   - `http://localhost:8000`: Flagsmith's dashboard, signed in, on the Kestrel Pay project's Features list
   - `http://localhost:8090/flags`: the Flags page
   - `http://localhost:8090/replay`: the Replay page (backup footage if a live take goes wrong)
   - a terminal, font size 16 or bigger, in `~/Desktop/graph-hacks/faultline`
4. **Start the screen recorder** (QuickTime: File → New Screen Recording, or OBS). Record the whole screen; you cut
   later. Record narration separately afterwards: it's easier than talking while clicking.

## The two takes

**Take 1, the main story (about 5 minutes of real time, shown in about 2):**

```bash
make flagsmith-demo MANUAL=1
```

It resets Kestrel Pay, clears earlier runs' experiments in Flagsmith, waits for a quiet baseline, then:
1. rolls `new_payment_flow` v2 out to 20% (it has a real timeout bug), and 5 s later starts the harmless
   `checkout_copy_v2` label test on checkout;
2. errors climb; the watchdog reads Flagsmith's experiment and Alertmanager pages; Hypocenter investigates;
3. **stops and prints `>>> MANUAL: ... click Approve`** (about 2½ minutes in, after Hypocenter's second look once
   checkout pages: click only after this line, so the case file shows the final verdict). That's your cue: in the case file, scroll to **Proposed fixes**
   and click **Approve fix**. Take your time first: show the case file (scenes 3 and 4) while it waits;
4. watches recovery until the fix is verified (about 80 s after your click), and prints the summary: what it
   cost, the obvious fix, the tag it wrote into Flagsmith, Feature Health back to healthy.

Timings from the 29 Nov dry run: the rollout at 0:20, the incident opens and the verdict lands around 2:40, the
prompt at 2:42, the fix lands in Flagsmith seconds after your click, and recovery is verified about 80 s later.

**Take 2, the plain flag (about 9 minutes of real time, shown in about 25 s):**

```bash
make flagsmith-diagnostic MANUAL=1
```

It turns `fast_provider_timeout` on for everyone (no experiment). Hypocenter offers a test beside the fix.
**Wait for the terminal's `>>> MANUAL` line** (it comes about 40 s after the offer, so the measurement has a clean
"before" window), then click **Run the test** in the case file. Two minutes later the result lands; the terminal
asks again: click **Approve fix**.

Timings from the 29 Nov dry run: it first completes take 1's leftover experiments and waits for a quiet baseline
(about 2 minutes), turns the flag on at 2:11, the incident and the offer land about 100 s later, the first prompt at
3:55, the result at 7:37 (checkout errors 30.8% → 15.1%, +105%, convicted), the second prompt straight after, and
recovery verified at 9:20: 429 s from the rollout.

Each take rebuilds Kestrel Pay, so record take 1 completely (including scene 5's Flagsmith shots) before starting
take 2.

If a take goes wrong, run the same command again: it starts clean every time.

---

## Scene by scene

### 1. The hook (0:00–0:15) · impact
**Show:** the incident room's opening line, *"Checkout just broke. Two flags changed in the last minute. Which one
did it, and is it safe to turn off?"*, then cut to the terminal as the two flags roll out.

> Checkout just broke, and two feature flags changed in the last minute. Which one did it, and is it safe to turn
> it off? On call, that's a guess. Hypocenter makes it a measurement, using the experiment Flagsmith is already
> running.

### 2. The trap (0:15–0:40) · use of Flagsmith, creativity
**Show:** Flagsmith's dashboard: the two flags, `new_payment_flow` at 20% and `checkout_copy_v2` at 50/50. Then the
terminal: payments and checkout alerting.

> Payments rolled out a new payment flow to 20% of shoppers. Five seconds later, checkout started testing a new label
> on its pay button. Then checkout started failing. On timing alone, the label test looks guilty: it's the newest
> change, on the service that's failing. That's what a kill-switch bot would turn off.

### 3. The proof (0:40–1:15) · use of Flagsmith, creativity (the heart of it: never cut)
**Show:** the case file. Top: the stamp **Flag guilty: turn it off**, **high confidence · >99%**, **9 of 9 checks
passed**. Then the **Flagsmith** card: two bars per flag. Point at the "fail N× as often" line and at `6.0% vs 6.0%`.

**Say your run's numbers.** They vary a little from run to run: the recorded run said 71×, the 29 Nov dry runs 63×
and 78×. The script below uses 71×; swap in yours.

> But a percentage rollout is a randomised experiment you're already running. The shoppers who got v2 were picked at
> random, so if they fail more, the flag is the cause. Hypocenter reads Flagsmith's own experiment numbers: v2
> shoppers fail 71 times as often. The label test? No difference at all, so it's cleared. Timing alone made Hypocenter
> 77% sure. Flagsmith's numbers make it over 99%.

### 4. Checked, then approved (1:15–1:45) · impact, creativity
**Show:** scroll to **Evidence gate: 9 of 9**, then **What the obvious fix would have done** ("would have fixed
nothing"), then **Proposed fixes**. Click **Approve fix**. (This is the moment the terminal is waiting for.)

> Before anyone approves, the verdict has to pass nine checks over the call graph, and every fix is tried on a copy
> first. Turning off the newest change, the obvious move, would have fixed nothing. A person approves this exact
> plan: if Flagsmith changes before they click, the approval is refused.

### 5. Fixed, and checked in Flagsmith (1:45–2:10) · use of Flagsmith
**Show:** the fix's result in the case file ("200 of 200 on v1", Flagsmith's MCP server). Cut to Flagsmith's dashboard:
`new_payment_flow`'s Feature Health going unhealthy then healthy, and its red **INC-501** tag. End on the terminal
summary (time to recovery, failures with and without).

> Here's something we found building this: while an experiment is running, turning the flag off in Flagsmith doesn't
> stop users getting the variant. So Hypocenter turns off only v2, the way that works, then asks Flagsmith what users
> are really served: 200 out of 200 back on v1. Flagsmith's Feature Health goes back to healthy, and the flag now
> carries a tag saying it caused this incident. Rollout to verified recovery: under five minutes.

(Use the numbers your terminal prints at the end: `what it cost: 309 users got v2, 94 failed; with everyone on it
about 474`, and the time from the rollout line to `[done]`. The 29 Nov dry run: 279 s, 94 failed instead of about
474; the last one, 228 s, 72 failed instead of about 359. The recorded run: 265 s, 84 instead of about 441.)

### 6. ✂ No experiment? Run one, during the incident (2:10–2:35) · creativity, impact
**Show:** take 2's case file: the **Test it first** card, click **Run the test**, jump-cut to the result:
errors from about 30% to about 15%, **convicted**.

> Most flags don't have an experiment. So Hypocenter offers one: turn the flag off for a random half of users for
> two minutes. Half the users are safe straight away, and if the errors halve, the flag is proven guilty. Here they
> went from 31% to 15%. Convicted, with real numbers, mid-incident.

### 7. ✂ It fits how a team works (2:35–2:50) · impact
**Show:** the Slack message with **Review and approve** (if you set it up), then the Flags page: the
`new_payment_flow` card saying **Hold the next rollout**, with its incident history.

> The verdict goes to Slack with a one-tap approve link. And Hypocenter remembers: the next time someone rolls out
> this flag, it says hold, start at 5%, because it broke checkout before.

### 8. Close (2:50–3:00)
**Show:** the README's top: the one-line quickstart, and the Replay link.

> One command to run it, nothing to install to watch it, and it works on your own Flagsmith. Hypocenter: every
> percentage rollout is an experiment, so use it as proof.

---

## Editing notes

- **Speed up the waits** (the baseline, errors climbing, recovery) to 4–8×, with the terminal's clock visible so it's
  honest. Never speed up the case file: that's what judges read.
- **On screen, in text:** "71× as often", "6.0% vs 6.0%: cleared", "9 of 9 checks", "200 / 200 on v1",
  "≈30% → 15% with the flag off for half". Judges often watch muted.
- **One honesty line**, in small text in scene 3 or the description: *"Live run on self-hosted Flagsmith; the shop's
  shoppers are simulated traffic."*
- **Backup footage:** if a live take misbehaves, the Replay page (`/replay`, press **C** for the clean view) plays a
  real recorded run with the same story, and `docs/video/replay-run.mp4` is 78 s of it.
- **Description for YouTube:** the README's first paragraph, the repo link, and "Toggle Wars · Track 02: AI Agents and
  Feature Flags".

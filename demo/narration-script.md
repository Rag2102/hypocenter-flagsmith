# Your narration, second by second

For **[docs/video/hypocenter-picture.mp4](../docs/video/hypocenter-picture.mp4)**: the 2:49.6 cut with no voice, no captions and no
callouts. Timecodes below are `m:ss.s` in that file.

Read each line inside its window. Each window lists what's on screen, second by second, and the moments your words
should land on (**●** = say this as it happens). The word budget assumes a calm 145 words a minute; going a little
over is fine, because once you send your recording **I re-time the shots to your voice**: a shot that ends before your
line does holds its last frame, and one that runs long is trimmed. Rephrase freely, in your own words.

## How to record (pick one)

- **One file per line (easiest to fix):** record lines 1–12 as separate files (`line01.m4a` … `line12.m4a`, any
  format: m4a, wav, mp3). Leave half a second of silence at each end. Re-record any line on its own.
- **One take over the video:** play the picture-only file muted on screen, record your voice in QuickTime (File → New
  Audio Recording), and read each line when its window comes up. Send the one file; I split it at the pauses.

Use a quiet room, phone or laptop microphone about 20 cm away, and the same spot for every line.

---

## 0:00.0 – 0:04.6 · Title card (no line)

| Time | On screen |
|---|---|
| 0:00.0 | Fade in: "Hypocenter. Every percentage rollout is a randomised experiment you're already running. Hypocenter uses it as proof." |
| 0:00.9 | "Toggle Wars · Track 02" pill appears |

Silent. Optional: one short line of your own, under 10 words ("Hi, this is Hypocenter, for Toggle Wars Track 2.").

## Line 1 · 0:04.6 – 0:18.3 (13.7 s, about 32 words) · The hook

| Time | On screen |
|---|---|
| 0:04.6 | Hypocenter's incident room, Flagsmith view: the headline "Checkout just broke. Two flags changed in the last minute. Which one did it, and is it safe to turn off?" |
| 0:06 – 0:15 | Cursor drifts across the page; "Nothing is broken right now" on the right |
| 0:15.4 – 0:18.3 | Same frame held |

> Checkout just broke, and two feature flags changed in the last minute. Which one did it... and is it safe to turn
> off? On call, that's a guess. Hypocenter makes it a measurement.

## Line 2 · 0:18.3 – 0:34.1 (15.8 s, about 37 words) · Two flags roll out

| Time | On screen |
|---|---|
| 0:18.3 | **Flagsmith's own dashboard** (self-hosted), Features: `checkout_copy_v2`, `fast_provider_timeout`, `new_payment_flow`, each experiment flag with its purple experiment badge |
| 0:19 – 0:27 | Cursor moves over `checkout_copy_v2` and `new_payment_flow` |
| 0:27.3 | Cut to the terminal (`make flagsmith-demo`), lines typing in: |
| 0:27.6 | ● `[1] 24s Flagsmith: payments' new_payment_flow v2 goes to 20% of shoppers` |
| 0:28.4 | ● `[1] 29s … 5 s later, checkout's pay-button label test starts, 50/50` |
| 0:30.1 – 0:31.0 | Error rates climbing (payments 1.8%, then 8.6%) |
| 0:31.8 | `INC-501 opened` (in red) |

> This is a live run on self-hosted Flagsmith. ● Payments rolls out a new payment flow to 20% of shoppers. ● Five
> seconds later, checkout starts testing a new label on its pay button. Then things start failing.

## Line 3 · 0:34.1 – 0:43.3 (9.2 s, about 22 words) · The trap

| Time | On screen |
|---|---|
| 0:34.1 – 0:43.3 | The same terminal, all lines shown; the second line ends "(the newest change, on the failing service)" |

> On timing alone, the label test looks guilty: it's the newest change. It's exactly what a kill-switch bot would turn
> off.

## Line 4 · 0:43.3 – 1:06.3 (23.0 s, about 55 words) · The proof (the heart of it)

| Time | On screen |
|---|---|
| 0:43.3 | Case file, INC-501: stamp **"Flag guilty: turn it off"**, `new_payment_flow`, **high confidence · >99%**, **9 of 9 checks passed** |
| 0:50.9 | Scrolls to **"Flagsmith · what the flags' own experiments say"** |
| 0:51 – 0:58 | ● `new_payment_flow` **guilty**: v2 **30.3%** fail vs **0.7%** without it, "fail 42× as often" |
| 0:58 – 1:05 | ● `checkout_copy_v2` **cleared**: **8.0%** vs **5.7%**, "No difference on checkout_error" |
| 1:03.6 – 1:06.3 | Held |

> But a percentage rollout is a randomised experiment you're already running. The shoppers who got v2 were picked at
> random, so if they fail more, the flag is the cause. ● Hypocenter reads Flagsmith's own experiment numbers: v2
> shoppers fail 42 times as often. ● The label test? No difference. Cleared.

Aim to say "42 times" between 0:52 and 0:57, and "cleared" before 1:05.

## Line 5 · 1:06.3 – 1:15.4 (9.2 s, about 21 words) · Checked before anyone approves

| Time | On screen |
|---|---|
| 1:06.3 | **Evidence gate · 9 of 9 checks**, "F-7000072 passes all 9 checks", G1 to G9 listed in green |
| 1:14.0 – 1:15.4 | Held |

> The verdict has to pass nine checks over the call graph, and every fix is tried on a copy of the graph before anyone
> approves it.

## Line 6 · 1:15.4 – 1:25.2 (9.8 s, about 23 words) · The approval

| Time | On screen |
|---|---|
| 1:15.4 | **Proposed fixes**: "Turn off new_payment_flow on payments", what approving will do in Flagsmith, "proved on a copy of the graph: clears it" |
| 1:19.0 | Cursor reaches **Approve fix** |
| 1:19.8 | ● **Click**: the button turns to "Changing it in Flagsmith, then checking what users get…" |
| 1:20 – 1:25.2 | Button pulses while it applies |

> A person ● approves this exact plan. If Flagsmith changes before they click, the approval is refused.

Say "approves" on the click (1:19.8): start the line at about 1:17.5.

## Line 7 · 1:25.2 – 1:49.7 (24.4 s, about 58 words) · Fixed, and checked in Flagsmith

| Time | On screen |
|---|---|
| 1:25.2 | Case file's Flagsmith card after the fix: Feature Health **healthy**; "Fix ACT-…: paused experiment 72 and set v2 to 0% · users served now: **200 of 200 on v1** · Flagsmith's MCP server…: applied, verified" |
| 1:36.2 | **Flagsmith dashboard** again: `new_payment_flow` now carries a red **INC-501 · 29 Nov** tag |
| 1:37 – 1:45 | Cursor moves to the `new_payment_flow` row and its tag |
| 1:45.4 – 1:49.7 | Held |

> Here's something we found while building this: turning a flag off doesn't stop a running experiment. So Hypocenter
> turns off only v2, the way that works, then asks Flagsmith what users are really served: ● 200 out of 200, back on
> v1. ● And the flag now carries a tag in Flagsmith, saying it caused this incident.

"200 out of 200" before 1:36; "carries a tag" after 1:36.2, once the dashboard is on screen.

## Line 8 · 1:49.7 – 2:00.5 (10.9 s, about 26 words) · What it cost

| Time | On screen |
|---|---|
| 1:49.7 | Terminal "after the approval", lines typing in: |
| 1:50.0 | `ACT-…: executed | Flagsmith: paused experiment 72 and set v2 to 0% | served now {'v1': 200}` |
| 1:51.0 | `… verified: … all alerts cleared` |
| 1:52.0 | ● `what it cost: 264 users got v2, 80 failed; with everyone on it about 376` |
| 1:53.0 | `new_payment_flow now remembers in Flagsmith: INC-501 · 29 Nov …` |

> The cost, from Flagsmith's own numbers: ● 80 checkouts failed. With everyone on v2, about 376 would have.

## Line 9 · 2:00.5 – 2:15.7 (15.2 s, about 36 words) · A plain flag: test it during the incident

| Time | On screen |
|---|---|
| 2:00.5 | Take 2. Case file: `fast_provider_timeout`, a plain on/off flag; "no experiment: timing and path evidence only" |
| 2:05.7 | Proposed fixes: **"Test fast_provider_timeout first: turn it off for a random 50% of users for 2 minutes"** |
| 2:07.7 | Cursor reaches **Run the test** |
| 2:08.5 | ● **Click**: "Turning it off for half, in Flagsmith…" |
| 2:10 – 2:15.7 | "Running: of the sampled users, 99 off, 101 on. Measuring until …" |

> Most flags don't have an experiment. So Hypocenter offers one, in the middle of the incident: ● turn the flag off
> for a random half of users, for two minutes. Half the users are safe straight away.

Say "turn the flag off for a random half" on the click (2:08.5).

## Line 10 · 2:15.7 – 2:26.5 (10.8 s, about 25 words) · Convicted

| Time | On screen |
|---|---|
| 2:15.7 | The test card's result: **"Convicted. With fast_provider_timeout off for a random 50% of users, checkout errors went from 31.4% to 14.7%"** (+114%, 95% CI +91% to +139%) |
| 2:22.5 | Proposed fixes, cursor on **Approve fix** |
| 2:25.5 | ● **Click**: "Changing it in Flagsmith…" |

> If the errors halve, the flag is the cause. ● Here, they did: 31% down to 15%. Convicted, with real numbers, ● and
> then fixed.

"and then fixed" on the click (2:25.5).

## Line 11 · 2:26.5 – 2:36.3 (9.7 s, about 23 words) · It remembers

| Time | On screen |
|---|---|
| 2:26.5 | Hypocenter's **Flags** page, read from Flagsmith: `fast_provider_timeout` **"Hold the next rollout"** (convicted by the diagnostic split, 31.4% vs 14.7%); `new_payment_flow` **"Roll out with a reviewer · start at 5% or less"**, because it "has caused 1 incident before (INC-501 · 29 Nov)" |
| 2:29 – 2:36 | Page scrolls slightly; cursor moves from the left card towards the right |

> And Hypocenter remembers. The next time someone rolls out these flags, it says: ● hold, ● or start at 5%.

## Line 12 · 2:36.3 – 2:49.6 (13.3 s, about 31 words) · Close

| Time | On screen |
|---|---|
| 2:36.3 | End card: "Run it with one command. Watch a recorded run with nothing to install.", the two quickstart commands, "In your browser: rag2102.github.io/hypocenter-flagsmith/replay", "Code: github.com/Rag2102/hypocenter-flagsmith", Track 02 pill |
| 2:48.8 – 2:49.6 | Fade to black |

> One command to run it. Nothing to install to watch it. And it works on your own Flagsmith. Hypocenter: every
> percentage rollout is an experiment. Use it as proof.

---

## After you record

Send the file(s). I'll:
1. place each line in its window and re-time the shots to your pacing (holding or trimming frames, never cutting a
   click or a number off screen before you've said it);
2. level the voice (no background music unless you want some);
3. export the MP4 with no captions and no boxes, ready to upload. YouTube can make subtitles from this script.

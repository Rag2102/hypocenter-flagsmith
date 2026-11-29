# How Hypocenter reaches a verdict, step by step

One incident, from the first alert to the undo, with the file and function that does each step. The example is
`make flagsmith-demo`: `new_payment_flow` v2 goes to 20% of shoppers (it has a real timeout bug), and five seconds
later a harmless pay-button label test, `checkout_copy_v2`, starts on checkout.

## 0. Before anything breaks: Hypocenter knows the company and the flags

- **The graph.** Services, who calls whom, owners, past incidents and every change live in a graph database
  (`faultline/db.py`, `faultline/schema.py`). `make connect` builds it for your project from `services.yml`
  (`faultline/connect.py`, `connect()`), maps each flag to a service, and checks the variants have keys.
- **Flag changes arrive** by Flagsmith's signed webhook (`api.py` `/api/flagsmith/webhook`,
  `flagsmith.verify_signature`) or by polling every 15 s (`flagsmith.poll_changes`). Each becomes a `Change` node.
- **Experiments are read** from Flagsmith (`flagsmith.sync` → `_sync_one`): each arm's verdict is worked out by
  `flagsmith.interpret` and stored (`record_experiment`). `interpret` says **worse** only when Flagsmith's chance to
  beat control is under 5% **and** its 95% interval is clear of zero; under 5% with the interval spanning zero is
  `leaning_worse` (not proven). A split that doesn't match the experiment's own rollout (`split_check`) makes it
  `broken_split`: not evidence either way.

## 1. The watchdog can page first (`faultline/watchdog.py`)

Every 15 s `tick()` reads each live experiment's results (one refresh per 5 minutes: Flagsmith's limit). If a
guardrail arm is worse **and** its chance is under this look's bar, it raises a `FlagsmithGuardrail` alert. The bar
is `page_bar(k)` = 5% × 6/(π²k²): 3.0% at the first look, 0.76% at the second..., which adds up to 5% however long
it watches, so a harmless canary isn't paged just because it was looked at many times (`make blame-eval`: 13.8% of
harmless canaries paged before, 2.6% now). In the demo the watchdog caught v2 at 5% before monitoring paged.

## 2. Alerts open an incident (`faultline/ingest.py`, `ingest_alertmanager`)

Alertmanager posts to `/api/<tenant>/alerts/alertmanager`. Each alert is written once (named by its fingerprint and
start time); an incident opens when a user-facing service pages, and alerts below it join it. Then the four agents run.

## 3. Four agents investigate (`faultline/agent.py`, `investigate`)

Triage reads the incident and the changes near it; the investigator ranks suspects; the skeptic attacks the leader;
the responder proposes the fix. Each step is a tool call on the graph (`call_tool`). With no Anthropic key the same
steps run as a fixed playbook (`investigate_offline`). An agent can propose a fix; **no agent can approve one**.

## 4. Suspects are scored (`faultline/tools.py`, `rank_suspects`)

Each change on a path below the failing service gets a score from six factors (`WEIGHTS`): recency 0.20, how the
alerts climbed from it (alert chain) 0.30, risk 0.15, precedent 0.15, footprint 0.15, proximity 0.05. Then
Flagsmith's experiments move the score (`_experiment_evidence`, `EXPERIMENT_W = 0.8`): a flag whose users fail more
goes up, a flag its experiment clears goes down. Confidence comes from the gap to the runner-up (`confidence_from`).
In the demo: **77% on timing alone** (the decoy is newer and sits on the failing service); **over 99%** once
Flagsmith's numbers count.

## 5. Nine checks before anyone is blamed (`tools.evidence_gate`, the list is `GATE`)

| | The check |
|---|---|
| G1 | the blamed change is in the graph |
| G2 | a call path runs from the symptom down to it |
| G3 | it landed before the symptom, and nothing below was failing earlier |
| G4 | the alerts climb the path, deepest first |
| G5 | it explains every alert |
| G6 | every rival fails at least one of G2 to G5 (and G9 for a flag) |
| G7 | every id, service and time in the verdict is backed by the graph |
| G8 | nothing was failing off the graph |
| G9 | **the flag's own experiment** (`_flag_check`): blamed only if Flagsmith shows its users failing more; cleared if it shows no difference |

All nine pass: **confirmed**. In the demo G9 reads "v2 users 28% vs 0.9% without it ... 95% CI +1154% to +4756%",
and clears the label test by its own experiment.

## 6. The fix is proposed, with its exact change and undo (`tools.propose_action`, `flagsmith.prepare_fix`)

The fix is tried on a copy of the graph first (`proof.attach`), so it says which alerts should clear. Then Hypocenter
snapshots the flag in Flagsmith (`flagsmith.snapshot`) and shows what approving does, exactly
(`flagsmith.plan`): "pause experiment 54; set v2 from 20% to 0%", and the undo: "set v2 back to 20%; start it again".
The same change and undo come as Flagsmith CLI commands (`flagsmith.cli`): `flagsmith flag disable <flag>` for a plain
flag, and `flagsmith api .../pause/` plus a PATCH of the rollout for an experiment (the CLI has no experiment command).

## 7. A person approves (`api.py` POST `/actions/<id>` → `tools.decide_action`)

First the drift check (`flagsmith.drift`): if the flag changed in Flagsmith since the proposal, the approval is
refused and the plan is redone. Then one conditional write records the decision, so two people approving at once
still run it once. Then `execute.after_executed` → `flagsmith.apply_disable` → `disable_flag`: with an experiment
it pauses it and sets the guilty arm to 0% (turning the flag off does **not** stop an experiment's variants:
found on self-hosted Flagsmith, written up in `flagsmith/upstream-issue-kill-switch.md`); without one it turns the flag off (a new published version on Flagsmith
cloud's versioned environments).

## 8. Checked twice, then verified (`flagsmith.served`, `tools.verify_applied`, `tools.verify_fix`)

Landed: 200 sample users are asked what Flagsmith serves them now (200 of 200 on v1), and Flagsmith's own MCP
server reads the flag's configuration. Worked: only when monitoring's alerts resolve is the fix **verified**
(`verify_fix`, as predicted on the graph copy). Then Flagsmith hears it: Feature Health unhealthy, then healthy
(`after_verdict`, `after_recovery`), and the flag gets a tag like `INC-501 · 26 Nov` so the next rollout of it is
held to 5% (`flag_history`).

## 9. And if it was the wrong flag: undo (`flagsmith.propose_undo`, `apply_restore`)

The state just before the fix was kept. **Undo this fix** proposes putting it back; once a person approves, the
split returns and the experiment starts again (live: 41 of 200 users on v2 again), and the incident is open again.

## Questions a judge might ask

- **Why not just blame the newest change?** It's wrong half the time with two changes (50.7% in `make blame-eval`);
  the demo's newest change is the harmless one.
- **What if there's no experiment?** G9 has nothing to read; the verdict rests on timing and the call path, and the
  case file says so.
- **Can the agent change things on its own?** No. Agents propose; a person approves (or a standing approval the
  owner granted, only for a small canary on overwhelming evidence). Read-only mode writes nothing at all.
- **How do you know it isn't just lucky?** `make blame-eval`: 46,800 simulated experiments scored by Flagsmith's own
  `stats.py`; an innocent flag was blamed 0.9% of the time.
- **Does it work on Flagsmith cloud?** Yes: `make northwind-cloud-experiment` ran the whole story on the free plan.

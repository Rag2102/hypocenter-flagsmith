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
| Case-file card | `GET /api/{tenant}/incidents/{id}/flagsmith` | everything above for one incident, read from the graph alone, and what the guilty flag cost (below) |
| Polling | `flagsmith.poll_changes`, every watchdog tick | without a webhook: the environment's flag states, compared with the last look; a change is recorded exactly as a webhook's would be |
| Connect | `make connect` (`faultline/connect.py`) | your Flagsmith and your services: below |
| Who changed it | `flagsmith.who_changed`, on the card | the person or API key behind the guilty flag change, from Flagsmith: below |
| Who got it | `GET /api/{tenant}/incidents/{id}/affected` (and `.csv`) | who was served the guilty variant, by trait, read before the fix: below |
| Fix for one segment | `flagsmith.scope_action`, `disable_for_segment` | when every page is for one segment, a segment override for it only: below |
| Before a pull request merges | `scripts/flag_check.py`, `POST /api/{tenant}/flagcheck` | ship, review or hold for each flag a diff touches: below |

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

The judge's confidence chip beside it counts the flags' own experiments. Each flag's score starts from timing, path
and risk. When its experiment says its users fail more, the score moves 80% of the way to 1; when it shows no
difference, 80% of the way to 0 (`tools.EXPERIMENT_W`). Too few users changes nothing. The chip also shows what the
judge would say on timing alone ("77% on timing alone"). The benchmarks have no experiments, so their numbers don't
move; the Break it page's two INC-302 experiments now keep the decoy flag cleared by its own experiment.

**When Flagsmith gives counts but no verdict.** Seen live on 22 Nov 2026: 60 of 205 v2 shoppers failing against 3 of
912, and `inference: {"v2": null}` even after a fresh refresh. With at least 50 users per arm on a 0/1 metric,
Hypocenter computes the chance to beat control itself. It uses Beta(1 + failures, 1 + successes) per arm and 40,000
draws with a fixed seed, plus the lift and its 95% interval. G9 and the card say so ("Hypocenter computed the
chance").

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

## Feature versioning (Flagsmith cloud)

New environments on Flagsmith cloud use v2 feature versioning: a flag changes only by publishing a new version of it,
and the older `PATCH .../featurestates/` and `create-segment-override` calls are refused with 400. Hypocenter reads
`use_v2_feature_versioning` from the environment and, when it's on, makes each fix one published version
(`POST /api/v1/environments/{id}/features/{id}/versions/`, `publish_immediately`): the flag turned off with
`feature_states_to_update`, or a segment override added with `feature_states_to_create`. Checked on Flagsmith cloud
with `make northwind-cloud` ([FINDINGS](../flagsmith/FINDINGS.md#on-flagsmith-cloud-26-nov-2026)).

## Flagsmith's own MCP server

`make flagsmith-up` runs `flagsmith/flagsmith-mcp` beside Flagsmith, on `:8001/mcp` (54 tools on open-source
Flagsmith). `make connect` uses `https://mcp.flagsmith.com` for the cloud, or `MCP_URL=...` for yours. It
authenticates with the same organisation API key. On Flagsmith cloud (26 Nov 2026) the hosted server answered with 54
tools and confirmed the fix: "search_v3 is off in the environment".

Hypocenter uses it for one step, the second check that a fix landed (`faultline/flagsmith_mcp.py`):
- With an experiment, `get_experiment` should show the guilty variant at 0%.
- Without one, `list_project_features` (with the environment) should show the flag off.

The Flags API, through 200 identities, says what users get. The MCP server says what the configuration is. The fix
is applied only when both agree. They can disagree: while an experiment runs, the flag can read *off* and users still
get v2. When the MCP server can't be reached, the identities decide alone, and the card says so.

Claude Code can use both servers:

```bash
claude mcp add hypocenter -- docker compose --project-directory "$PWD" exec -T app python -m faultline.mcp_server   # in the repo folder
claude mcp add --transport http flagsmith http://localhost:8001/mcp --header "Authorization: Api-Key <key>"
```

## Hypocenter's MCP server

`python -m faultline.mcp_server` (stdio) or `--http`. Tool annotations tell clients what to ask about:

| Annotation | Tools |
|---|---|
| read-only | 40 tools: the investigation tools, `rollout_status`, and for flags `obvious_fix`, `who_changed_it`, `who_got_it` and `flag_check` (a coding agent about to open a pull request that touches a flag) |
| proposes (no change to production) | `propose_action` |
| **changes things** (destructive, ask first) | `guarded_rollout`, `ramp_rollout` |

With `FAULTLINE_PUBLIC=1` the tools that write aren't registered. The HTTP routes that change things, and the
watchdog tick, need `X-Hypocenter-Token`.

## Two thresholds, and auto-stop for small canaries

This borrows from Spotify's Confidence. A weaker signal brings in a person; only a much stronger one acts alone.
- **Alert a person:** the watchdog raises its alert when Flagsmith says a variant is losing, under 5% chance to beat
  control.
- **Stop without a person:** only a **standing approval** can do that (`POST /api/{tenant}/standing`, kind
  `disable_flag`, on the flag's service, a set number of uses, an expiry). It fires only when every one of these holds:
  - the evidence gate confirms the flag;
  - the fix was proved on a graph copy;
  - Flagsmith's chance is **under 1%** (`FLAGSMITH_AUTOSTOP_CHANCE`);
  - the variant serves **at most 10%** of users (`FLAGSMITH_AUTOSTOP_MAX_SHARE`): a canary, not a launch.

Anything else goes to a person, and the reason is recorded, for example "chance 1.4%, not under 1%" or "v2 serves
20% of users". The watchdog tries again each time Flagsmith has fresh numbers, so a canary whose evidence grows past
the bar is stopped at the next refresh. The owner gets a notice, not a page. A flag with no experiment keeps the
standing approval's usual terms.

### Isn't checking this often "peeking"?

Yes, and on purpose. Peeking is a problem when you're picking a winner to ship: check often enough, and a variant
that's no better will look like a winner at some point, and you ship it to everyone. The watchdog makes the opposite
call, a stop, and the two mistakes don't cost the same:
- **A false stop** turns off a variant that serves at most 10% of users. They go back to control, which is what
  they had before the rollout, and the rollout can start again.
- **A missed stop** leaves real users failing until someone notices.

So the watchdog checks as often as Flagsmith allows, and keeps the bar for acting alone strict:
- **under 1%**, not the 5% that only alerts a person;
- **never on Flagsmith's number alone:** the evidence gate must also confirm the flag from timing and the call path,
  and the fix must be proved on a graph copy.

Hypocenter never ships a winner on these numbers. Each step of the ramp needs a person, and the check before it
asks only whether the variant's users fail more, not whether the variant is better.

Every approval, by a person or a standing approval, goes through one path (`faultline/execute.py`). That path
changes the flag in Flagsmith, checks it, and waits for monitoring on a real incident. Before this, an approval
under a standing approval was only applied when the incident came in through the API's investigate route.

## The guided ramp-up

This borrows Flagger's steps. After a clean 5%, `rollout_status` shows the next step, and the MCP tool
`ramp_rollout` (or `POST /api/{tenant}/flagsmith/rollouts/{flag}/ramp`) takes it: **5% → 20% → 50%**. Each step needs:
- a running experiment;
- Flagsmith's guardrail verdict on numbers **newer than the last step**, saying the variant's users don't fail more,
  with at least 50 users per arm;
- nothing live failing on the service;
- a person's yes. The tool is marked as a change.

It goes up one step at a time. Above 50%, completing the experiment is a person's call in Flagsmith. Each step is
kept as `(:Ramp)`.

## Cleanup after a verified fix

Once a fix is verified (it landed, and the alerts cleared), the variant is proved broken and turned off. Its code is
now dead weight that someone could turn back on. This borrows from Uber's Piranha: Hypocenter proposes the change
that deletes it, for the service's owners to review (`faultline/cleanup.py`, `(:Cleanup)-[:FOR]->(:Incident)`).

For Python files under `FLAGSMITH_CODE_DIR` that mention the flag, it removes:
- dict entries keyed by the variant;
- `if x == "<variant>"` branches, keeping the else branch;
- then the classes and functions only those used.

Files it can't parse are listed and left alone. Nothing is merged. It adds the Flagsmith step: remove the variant,
then archive the flag once nothing reads it. On the shop, it deletes `NewProviderClient`, the class with the timeout
bug, and its `"v2"` entry. `make connect-up CODE_DIR=../your-repo` mounts your code read-only.

## The flag drift audit

`faultline/drift.py`. For every flag in the environment it compares two things:
- **the configuration:** the flag's state and split, its segment overrides (through Flagsmith's MCP server,
  `list_project_features`), and every experiment still serving;
- **what users get:** 100 sampled identities, each evaluated once for all flags through the Flags API.

A flag is reported when a value's sampled share strays from the configured one by more than chance allows (3
standard errors, at least 8 points). Each finding has a kind, causes and fixes:
- **off_but_served:** the flag is off and users still get it. A running or paused experiment's rollout decides what
  users get: set the variant to 0% in it. A completed experiment can't be changed: a Flagsmith admin deletes its
  `experiment-{id}-rollout` override.
- **split_mismatch:** users don't get the configured split. The cause is an experiment, segment overrides, or neither
  (then check identity overrides).

The watchdog runs it every 10 minutes (`FAULTLINE_DRIFT_S`). `POST /api/{tenant}/flagsmith/drift` runs it now; the GET
returns the latest. The MCP tool is `flag_drift`, and focus mode shows the latest audit. The sample identities are
always the same 100 names. Read-only mode skips it, because evaluating an identity creates it in Flagsmith.
`make flagsmith-drift` turns a flag off during a 50/50 experiment. Flagsmith says off; the audit finds 100 of 100
users still on it.

## Flags that remember their incidents

Once a fix is verified (it landed, and the alerts cleared), `flagsmith.remember_incident` writes the incident into
the flag in Flagsmith. It creates a red project tag, `INC-501 · 22 Nov` (short, because Flagsmith's list truncates
long tags), whose description says what happened, the numbers, the fix and the cleanup proposal. It then adds the
tag to the flag. It runs once per incident and flag, and not in read-only mode.

`flag_history(flag)` reads the tags back from Flagsmith, so any Hypocenter linked to the project sees them, and so
does anyone using Flagsmith's dashboard. `guarded_rollout` refuses more than 5% (`HISTORY_MAX_PCT`) for a flag with
history unless `override_hold`, and returns the history either way.

## What a guilty flag cost

The card turns the guilty flag's experiment into users: how many got the variant, how many of them failed, and how
many of those failures the variant added. It also shows what it would have been with everyone on the variant over the
same window, which is the variant's failure rate applied to every user in the experiment. These are Flagsmith's counts
at its last refresh. `flagsmith.cost` computes them; the card shows them only when Flagsmith says the variant is
losing.

## What the obvious fix would have done

The obvious move in an incident is to undo the newest change before it broke. It's the "blame the most recent
change" baseline, which gets the planted cause first in 50% of the eval's incidents. In the two-flag demo it's the
wrong move, because the harmless label test is the newer change.

The case file tries it like any fix (`proof.obvious_fix`, `GET /api/{tenant}/incidents/{id}/obvious`, MCP tool
`obvious_fix`):
1. Pick the newest change before the incident, and the fix that undoes it: a flag is turned off, a config reverted,
   a deploy rolled back.
2. If it's the change the judge blames, say so. The obvious fix is sometimes right, and the case file doesn't hide
   that.
3. Otherwise, prove it on a `GRAPH.COPY`, the same way as the real fix: what it clears, what keeps failing, and what
   the judge on the copy says explains the rest.
4. If the incident is already fixed, the copy is judged as it stood when the real fix was approved. The alerts that
   cleared after that are firing again in the copy, so the wrong fix isn't credited with the real fix's recovery.
5. When the guilty flag has an experiment, say what each minute of the wrong fix costs. The variant keeps failing its
   users at the rate its experiment measured: failures above control, over the time the experiment had run at
   Flagsmith's last refresh (`flagsmith.wrong_fix_cost`).

Nothing is changed: not the real graph, and not Flagsmith.

## Who changed it

Every incident about a change starts with the same question: who made it? The card answers it for each flag among the
suspects (`flagsmith.who_changed`): the person or the API key, when, where Hypocenter learned it, and for the guilty
flag, "ask them first: they know what the change was meant to do", before the owning team is paged. Flagsmith says it
in three places, and Hypocenter reads the first one available:

1. **The webhook** (every plan). `FLAG_UPDATED` carries `changed_by`: the user's email, or the API key's name. A key
   is shown as a key (a script, CI or Terraform). Hypocenter's own approved fix comes back the same way, and is shown as
   that fix, not as a stranger.
2. **For an experiment, it depends.** The experiment object doesn't record who started it, and starting one sends no
   webhook (checked on 2.293.0). Changing its rollout does: Flagsmith runs an experiment as a segment override named
   `experiment-<id>-rollout`, and the webhook for that segment's state carries `changed_by`. So:
   - started through Hypocenter's `guarded_rollout`: Hypocenter records who asked;
   - otherwise, a rollout webhook says who **changed its rollout**, and the card says exactly that. Hypocenter's own
     fix, which changes the rollout too, isn't counted;
   - who started it is read from the audit log, by the experiment's name.
3. **The audit log**, for changes seen by polling and for experiment starts. Its API shows entries only on plans that
   include the audit log (Scale-Up, Enterprise, a self-hosted licence). On a free plan, cloud or self-hosted, it
   answers 200 with no entries, though the entries are stored (checked on 2.293.0). Hypocenter says that, rather than
   "nobody".

## Who got it

Flagsmith knows who is served what: every identity, its traits (country, platform, plan) and what it gets. When the
verdict lands, `flagsmith.affected` reads a sample (the newest 400 identities, `HYPOCENTER_AFFECTED_SAMPLE`; on
Flagsmith cloud, where identities live at the edge, a sample in no particular order, and it says so): each identity's
traits and the value it's served, through the same flags API the services use. It counts who gets the guilty variant
by trait, keeps it with the incident, and marks the segment monitoring says is failing.

It has to be read then: once the fix lands nobody gets the variant, so afterwards the case file shows what was read
before. The identities that got it are a CSV for support or a status page
(`GET /api/{tenant}/incidents/{id}/affected.csv`). The experiment's own exposure count, when there is one, gives the
total.

Traits come from your services: pass them with the SDK call, as the demo shop does
(`get_experiment_flag(name, identifier=user, traits={"country": "JP", "platform": "ios"})`).

## A fix for only the segment that fails

A bug in a new variant often hits one slice of users: one country's currency, one platform, one plan. Turning the
flag off for everyone stops it, and also takes the new version away from everyone it works for. When the evidence
says the failure is confined to one segment, Hypocenter proposes the fix for that segment only.

**The evidence.** Monitoring labels alerts by the slice it measures: `country=JP`, `platform=ios`. Hypocenter keeps
any label beyond routing (`alertname`, `service`, `severity`, `instance` and the like) as the alert's dimensions
(`ingest.dimensions`). The fix is scoped when all three hold:
1. every alert firing in the incident carries the same dimension (`country = JP`). The guardrail watchdog's alert
   doesn't count either way: it's the experiment across all its users, and says nothing about one segment;
2. the flag's identities in Flagsmith have that trait;
3. the variant also goes to users outside the segment, for whom nothing pages. Otherwise a segment fix is the same as
   the full one.

**The fix** (`flagsmith.disable_for_segment`, on approval): a project segment `hypocenter INC-…: country = JP` and an
override on the flag for it at **priority 0**, serving what those users had before (the experiment's control value,
or the flag off). Flagsmith runs an experiment as a segment override too (`experiment-<id>-rollout`, priority 12 in
our runs). A priority-0 override is evaluated first, so the segment gets the control value while the experiment goes
on for everyone else. We checked this on 2.293.0 before relying on it: with a 50/50 experiment running, 60 of 60
identities with `country = JP` got the control value, and identities elsewhere kept the 50/50 split. Then two
samples through the flags API: 100 identities with the trait must get none of the variant, and 100 outside it still
get it.

**It stays honest.**
- The scope is checked again whenever an alert joins the incident (`flagsmith.rescope`), and again at approval. If not
  every alert is for that segment any more, the fix is widened to everyone, and the action says why.
- A fix first proposed for everyone is narrowed when the per-segment pages arrive, unless a person widened it.
- The person approving sees the scope and why, and can turn it into the fix for everyone with one click
  (`POST /api/{tenant}/actions/{id}/widen`).
- After recovery, the flag is marked healthy and remembers the incident. There is no cleanup proposal: the variant
  still serves everyone else, so its code stays until the bug is fixed.
- In read-only mode, Hypocenter says exactly which segment and override to create.

`make flagsmith-segment` runs it live. v2's provider client has a second bug in that run: it sends every amount in
minor units, as if every currency had cents, so a yen charge is 100 times too large. Japan is 8% of shoppers, so the
whole checkout path stays under the aggregate alerts' thresholds. The per-country alert rules
(`flagsmith/monitoring/segment-alerts.yml`, loaded only in this run) page for Japan alone.

## Before a pull request merges: the flags it touches

`scripts/flag_check.py` reads a pull request's diff and finds the flags in its changed lines:
- the flags Hypocenter knows (from changes, experiments and the linked project's mapping, `GET /api/{tenant}/flags`);
- the ones in `services.yml` or `--flags`;
- any flag read through a Flagsmith SDK call (`get_experiment_flag("x")`, `is_feature_enabled("x")`,
  `getValue("x")` and the like).

For each one it asks Hypocenter (`POST /api/{tenant}/flagcheck`, `faultline/flagcheck.py`):
- the pre-deploy check of the service that reads the flag (blast radius, chokepoints, what's changing on it now);
- the incidents the flag caused before, from the graph and from its `INC-…` tags in Flagsmith;
- whether its running experiment says its users fail more right now;
- whether an open incident's verdict points at it.

The answer is ship, review or hold per flag, plus the first step a guarded rollout should take: 5% for a flag with a
past incident. An unmapped flag is *unknown*, not safe.

`.github/workflows/flag-check.yml` runs it on every pull request. It writes the answer to the job summary, keeps one
comment on the pull request up to date, and fails the check on hold (`STRICT=1` also fails on review). Point it at your
Hypocenter with the secret `HYPOCENTER_URL` and the variable `HYPOCENTER_TENANT`. Without them, the job runs Hypocenter
on its demo graph, so this repository's own pull requests show it working.

## Connect your own Flagsmith

`make connect` runs `python -m faultline.connect` in the app container and writes `connect.env`; `make connect-up`
starts Hypocenter with it. Both files it reads and writes are gitignored.

| Input | |
|---|---|
| `FLAGSMITH_URL` | `https://api.flagsmith.com` (cloud) or your self-hosted address. `localhost` is rewritten to the host from inside the container |
| `FLAGSMITH_API_KEY` | an organisation API key |
| `SERVICES` | services.yml (`config/services.example.yml`): services (team, tier, exposed, kind), calls `a -> b`, optional people on call and `flags:` |
| `PUBLIC_URL` | where Flagsmith can reach Hypocenter: a signed webhook. Without it, polling |
| `READ_ONLY=1` | Hypocenter never writes to Flagsmith |
| `FLAGSMITH_PROJECT_NAME`, `FLAGSMITH_ENVIRONMENT_NAME` | when the key sees more than one |

What it does, in order:
1. **Builds a tenant** from services.yml, `my_<name>`. Running it again updates the graph and keeps incidents,
   changes and memory. A service dropped from the file stays and is listed. If no service is marked `exposed`, the
   ones nothing calls are taken as where users come in, because the opening rule needs a tier-1 or exposed service.
2. **Picks the project and environment.** It uses the only one there is, the one named, or asks.
3. **Maps flags to services**, first match wins: `flags:` in services.yml, then `service: <name>` in the flag's
   description, then a tag `service:<name>` or a tag named after a service, then an answer you gave before (kept in
   connect.env), then it asks. Unmapped flags are listed, and their changes are reported but not recorded.
4. **Changes:** a webhook with a fresh secret if `PUBLIC_URL` is set (and not read-only), otherwise
   `FLAGSMITH_CHANGES=poll`.
5. **Experiments:** counted, with the lower-is-better metrics. None is fine.

**Without experiments.** Flag changes, ranking, the gate, the stamp (*Flag guilty*, "timing and path evidence only")
and the fix all work. The fix turns the flag off for everyone, then checks what 200 identities are served. With an
experiment, G9 and Feature Health join in, and the fix stops only the guilty variant. Flagsmith's pricing page has
been reported to list experiment limits on every plan, Free included (October 2026); check yours.

**Read-only.** `FLAGSMITH_READ_ONLY=1` makes `flagsmith._call` refuse every request except GETs and the two results
refreshes. Those refreshes recompute an experiment's numbers and change nothing users are served. So read-only means:
- no flag changes, no experiments, no Feature Health, no webhook;
- no sampling of what identities are served, since evaluating an identity creates it in Flagsmith.

An approved fix becomes an exact instruction instead: *turn search_v3 off*, or with an experiment, *set v2 to 0% in
experiment 25* (turning the flag off wouldn't stop it). The person makes the change in Flagsmith. Hypocenter sees it
by webhook or polling, or through the watchdog when an experiment's variant stops being served, and marks the fix
landed. Flagsmith's organisation API keys can write, so this guard is the promise.

**Checked live:** `make northwind` (and `make northwind READ_ONLY=1`) on a second organisation, after `make flagsmith-up`.
See [`flagsmith/second_project.py`](../flagsmith/second_project.py) and FINDINGS.md.

## What Hypocenter keeps in the graph

| Node | From | Used by |
|---|---|---|
| `Change {kind: 'flag', source: 'flagsmith'}` | webhooks; experiment starts (`F-7000000 + experiment id`) | ranking, the gate |
| `Experiment {id, metric, arm}` | Flagsmith's results: verdict, rates, n, lift, interval, chance to beat control, split, status, start | G9, the card |
| `Rollout {source: 'flagsmith'}` | what Flagsmith serves after a fix | `verify_applied` |
| `HealthReport` | each Feature Health report Hypocenter made | the card |
| `Alert.received_at` | when an alert reached Hypocenter | "who caught it first" |
| `FlagState {env, feature, state}` | polling: each flag's last seen state | the next poll's comparison |
| `Change.author`, `author_source` | the webhook's `changed_by`, an experiment's rollout segment, or the audit log | "who changed it" |
| `ExperimentAuthor {experiment}` | the first webhook for an experiment's rollout segment | the experiment's change |
| `Affected {incident}` | identities sampled from Flagsmith when the verdict lands | "who got it", the segment fix |
| `Alert.dims` | an alert's labels beyond routing (`country`, `platform`) | which segment is failing |
| `Action.segment` | a fix scoped to one segment, with why | the approval, `disable_for_segment` |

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
| `FLAGSMITH_CHANGES` | `webhook` (the default with a webhook secret) or `poll` |
| `FLAGSMITH_MCP_URL` | Flagsmith's MCP server, for the second check that a fix landed |
| `FLAGSMITH_AUTOSTOP_CHANCE`, `FLAGSMITH_AUTOSTOP_MAX_SHARE` | auto-stop's bar: under 1% chance, at most 10% of users |
| `FLAGSMITH_CODE_DIR` | your code, read-only, for cleanup proposals (`/code` in the containers) |
| `FLAGSMITH_READ_ONLY` | `1`: never write to Flagsmith |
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

`tests/test_connect.py` runs a stateful stub Flagsmith with none of the demo's names (Northwind Search). It covers:
- reading services.yml;
- finding the project, and mapping flags by description, tag, services.yml and a remembered answer;
- the webhook, and polling that records changes like a webhook;
- a verdict and a fix with no experiment;
- read-only end to end, with no writes;
- a flag turned on, off and on again;
- cleared alerts from an earlier incident;
- the cost.

`tests/test_who_changed.py`: the webhook's author, an experiment's author from its rollout segment (either order, and
not overwritten by later changes), and the audit log on a plan that shows it and on one that doesn't.

`tests/test_affected.py`: who got it by trait, kept after the fix; a failure in one country fixed for it only, with the
override at priority 0 and everyone else keeping the flag; no shared dimension, a fix for everyone; a scope widened
when a new alert breaks it, at approval, and by a person; a fix for everyone narrowed when per-country pages arrive;
read-only.

`tests/test_flagcheck.py`: the flags in a diff (known, from services.yml, and read through an SDK call), a flag with a
past incident (review, start at 5%), a flag whose experiment says its users fail now (hold), an unmapped flag
(unknown), and the routes CI calls.

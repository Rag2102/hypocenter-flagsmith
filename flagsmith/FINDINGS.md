# Day-one checks: Flagsmith for Hypocenter (Toggle Wars)

Run on 20 Nov 2026 against **self-hosted open-source Flagsmith** (`flagsmith/flagsmith:latest`, started by
`flagsmith/docker-compose.flagsmith.yml`) and the official Python SDK (`flagsmith` 6.6.0). Every result below was
observed on that instance; the scripts that produced them are in this folder.

| Script | What it checks |
|---|---|
| `discover.py` | which endpoints the running Flagsmith has (from its own OpenAPI document) |
| `spike_e2e.py` | project, multivariate flag, guardrail metric, experiment, 600 users through the SDK, results |
| `spike_health.py` | Feature Health, change webhooks, turning the flag off with the admin API |
| `read_results.py` | refreshes and prints the experiment results |
| `bootstrap.py` | sets the whole thing up from nothing (what `make flagsmith-up` runs) |
| `demo_incident.py` | the live incident, end to end (what `make flagsmith-demo` runs) |

## Works, and how

| Hypocenter step | Flagsmith feature | Result |
|---|---|---|
| A flag changes | **Environment webhook `FLAG_UPDATED`** | ✅ Payload has `previous_state` **and** `new_state` (enabled, value, multivariate % per option), `changed_by` (user or API-key name), timestamp. Signed: `X-Flagsmith-Signature` = HMAC-SHA256 of the body with the webhook secret. Better than the docs suggested: no need to fetch versions for the old value. |
| (also) | Organisation webhook `AUDIT_LOG_CREATED` | ✅ Arrives for every audit entry ("Flag state updated for feature: …", logins). The audit **list** API returned 0 entries on this instance, but the webhook delivers them. |
| Who saw which version | **Experimentation** exposures (`$flag_exposure`, sent by `get_experiment_flag`) | ✅ Users are split by the experiment rollout (20% v2 gave 104 and 133 of 600). Exposure value is the variant **key**. |
| The errors | Custom events (`track_event("checkout_error", identifier=…)`) into metric `checkout_error` (occurrence, lower is better, expected `not_increase`) | ✅ Accepted (`202 {"accepted": n}`) once event storage is on (below). |
| The verdict | **Experiment results** (`GET …/experiments/{id}/results/`, refresh at most every 5 min) | see "Results" below |
| Report it inside Flagsmith | **Feature Health**, Webhook provider | ✅ `POST /projects/{id}/feature-health/providers/ {"name":"Webhook"}` returns a secret `webhook_url`. POSTing `{"feature","environment","status":"unhealthy","reason":{"text_blocks":[…],"url_blocks":[…]}}` creates a `FeatureHealthEvent` (type `UNHEALTHY`) with Hypocenter's text and the case-file link. |
| The fix, after approval | Admin API with an organisation API key (`Authorization: Api-Key …`) | ✅ `PATCH /environments/{key}/featurestates/{id}/ {"enabled": false}` → 200, reads back off, fires `FLAG_UPDATED` with `changed_by: "hypocenter"` (the key's name), so the audit trail shows the agent did it. |
| Check the fix landed | Read the feature state back / the next `FLAG_UPDATED` | ✅ |

## Gotchas found (each cost time; each is handled in the scripts)

1. **Event storage is off by default.** Events return `404 "This environment does not store events in Flagsmith."`
   until the environment has a warehouse connection. The working one is
   `POST /environments/{key}/warehouse-connections/ {"warehouse_type": "postgres", "config": {"source": "flagsmith_database"}}`
   (status `connected`). `warehouse_type: "flagsmith"` is accepted but routes results to ClickHouse, which a
   plain self-host doesn't have (the processor fails with a `clickhouse_driver` error).
2. **Variants need a key.** Exposures carry the variant *key*; an option without one is not attributed
   (`srm.unkeyed_variant` in the processor log, and only the control arm appears). Create options with `"key": "v2"`.
   `control` is reserved.
3. **Flagsmith bug (worth reporting upstream):** `PATCH /projects/{p}/features/{f}/mv-options/{id}/` with only
   `{"key": …}` is a **500**: `MultivariateFeatureOptionSerializer.validate` reads `attrs["feature"]` and
   `attrs["default_percentage_allocation"]` directly, so a partial update crashes. Workaround: `PUT` the whole option.
4. **Webhooks to private addresses are blocked** (`"URLs must not target internal or private network addresses."`).
   Self-hosted fix: `SSRF_ALLOWED_HOSTS=host.docker.internal,app` (set in the compose file).
5. **First boot race:** the task processor and the API both ran migrations and the API crashed. Fixed by making the
   processor wait for the API's health check.
6. **Results refresh is rate-limited** to once per 5 minutes per experiment (`429 … Expected available in N seconds`).
   The demo must plan for it (refresh when the incident opens, again before the verdict).
7. The SDK posts events to `{events_api_url}v1/events` (no trailing slash); self-hosted accepts it. For self-hosting
   set `EventProcessorConfig(events_api_url="http://<flagsmith>/api/")`.
8. While an experiment runs, the split lives in the **experiment rollout**, not in the environment feature state
   (the environment's multivariate allocation stays 0%). Hypocenter must read the split from the experiment.

9. **The kill switch is the experiment rollout, not the flag (most important).** While an experiment runs on a
   flag, what users are served comes from the experiment's rollout. With the environment flag **off** and the
   experiment **paused**, 64 of 300 sampled users were still served v2. Setting the treatment's
   `percentage_allocation` to 0 in `PATCH …/experiments/{id}/rollout/` (whole body: partial bodies are a 400) gave
   300 of 300 on v1. A kill-switch agent that turns the flag off would report success while users keep failing.
   Hypocenter pauses the experiment (keeps its results as evidence), zeroes the guilty arm, and checks the fix by
   evaluating the flag for 200 identities through the flags API: what people are actually served.
10. The experiment **list** returns `feature` as a nested object and leaves `experiment_rollout` out; fetch the
    experiment itself for the rollout. Experiments are `created → running ⇄ paused → completed`, one active per flag.

## Results: Flagsmith's own verdict (works)

`GET /environments/{key}/experiments/1/results/` after a refresh (`as_of 2026-11-20T12:23:36Z`), metric `checkout_error`:

| arm | identities (`n`) | users with an error (`sum`) | rate |
|---|---|---|---|
| control (v1) | 963 | 43 | 4.5% |
| v2 | 133 | 39 | 29.3% |

`inference.v2`: **`lift` 5.57** (+557%, i.e. 6.6× the control rate), 95% credible interval **2.98 to 8.16**,
**`chance_to_win` 0.0000126**. For a lower-is-better metric that means Flagsmith puts the chance that v2 is *better*
at 0.001%, so v2 is worse with >99.99% probability. This is exactly the evidence Hypocenter's 9th gate check needs,
computed by Flagsmith, not by Hypocenter.

Payload shape (for the parser): `payload.metrics[] = {metric_id, variants{arm: {n, sum, sum_squares}},
inference{arm: {lift, ci_low, ci_high, chance_to_win}}, conversions_timeseries}`, plus `srm_p_value` and
`exposures_timeseries`; the exposures endpoint gives `new_identities` per arm and `excluded_identities`.

Notes: control's `n` includes the first 496 users, whose v2 exposures were lost before the variant had a key (gotcha 2),
so the arms are 963/133 rather than ~80/20; `srm_p_value` came back `null`. In the real demo every user is exposed
after the key exists, so the split will match the rollout and the sample-ratio check can be used as a sanity check.

## What this means for the build

- Everything the plan needs exists in open-source self-hosted Flagsmith: change webhooks with old and new state,
  experiments with Bayesian results over a guardrail metric, Feature Health, and the admin API for the fix.
- Ingest: receive `FLAG_UPDATED`, verify `X-Flagsmith-Signature`, write a `Change {kind: 'flag'}` with old/new from
  `previous_state`/`new_state` (enabled, value, % split), author from `changed_by`.
- Evidence (new gate check): for a flag on the incident path with a running experiment, read the results; guilty when
  the error metric's `chance_to_win` for the treatment is below 5% (Flagsmith's own "losing" threshold) and the
  credible interval excludes 0; cleared when the interval includes 0 with enough identities (≥50 per arm).
- Verdict: post a Feature Health `unhealthy` event with the evidence text and case-file link.
- Fix: after approval, `PATCH` the feature state to `enabled: false` with the `hypocenter` API key; verify from the
  next `FLAG_UPDATED` (changed_by `hypocenter`, new_state.enabled false) and from the metric recovering.
- Release Pipelines: the open-source API lists only `/api/v1/admin/dashboard/release-pipelines/` (an admin
  dashboard), no pipeline management or abort endpoints. It is closed beta; leave it out of the build and say so.

## End to end, live (flagsmith/demo_incident.py, 20 Nov 2026)

Self-hosted Flagsmith + Hypocenter (kestrel tenant) linked with `flagsmith/docker-compose.link.yml`. Reproduced from
nothing (fresh Flagsmith volume, no local state) with `make flagsmith-demo` the same day: confirmed 9 of 9, 200 of 200
served v1 after the fix, Feature Health unhealthy then healthy.

| Step | Result |
|---|---|
| Flagsmith: experiment puts `new_payment_flow` v2 in front of 20% of users | experiment 5 running |
| 800 users through the SDK | v2 41/151 errors, v1 28/649 |
| Flagsmith's verdict on `checkout_error` | lift +529%, 95% CI +248% to +811%, chance to beat control 0.011% |
| payments then checkout page (Alertmanager) | INC-501 opened and investigated; leader F-7000005, the experiment start, synced from Flagsmith |
| Evidence gate | **confirmed, 9 of 9**; G9: "v2 users 27% vs 4.3% without it … chance it beats control under 0.1%" |
| Feature Health | Flagsmith shows `new_payment_flow` **UNHEALTHY** with Hypocenter's evidence and the case-file link |
| A person approves `disable_flag` | experiment paused, v2 set to 0%; **200 of 200** sampled users served v1; `verify_applied`: "Flagsmith reports payments new_payment_flow = false" (APPLIED) |
| 300 more users, then monitoring resolves | verified "as predicted on the graph copy"; Flagsmith Feature Health **HEALTHY** |

Earlier runs caught three bugs the final run doesn't have: an ended experiment kept as a live suspect, the rollout
PATCH built from the list response (400, and the fix correctly reported **not** applied), and a recovery report that
marked the flag healthy although the fix had not landed (now refused unless `verify_applied` says APPLIED).

## The real incident (no scripted alerts), 21 Nov 2026

`flagsmith/docker-compose.shop.yml`: `checkout → payments → provider` (`flagsmith/shop/app.py`), a load generator
(about 25 checkouts a second, each a new identity), Prometheus scraping both services, Alertmanager paging Hypocenter
and sending recoveries. `payments` reads `new_payment_flow` per shopper with `get_experiment_flag`; its v2 client has a
real bug, `PROVIDER_TIMEOUT_MS / 10000` (0.3 s instead of 3 s). `checkout` reports `checkout_error` to Flagsmith.
`flagsmith/demo_incident.py` only starts the experiment and approves the fix; the rest happens on its own.

| Time | What happened |
|---|---|
| 0 s | baseline 24.3 checkouts/s, 0.3% errors, nothing firing; experiment 2 starts, v2 at 20% |
| 10–20 s | error ratio climbs to 7–9% (payments and checkout) |
| 25 s | Prometheus fires PaymentsErrors; 35 s CheckoutErrors |
| ~65 s | Alertmanager pages Hypocenter (one group); INC-502 opens; Hypocenter refreshes Flagsmith's results and investigates: **confirmed, 9 of 9**; G9: v2 users 32% vs 0.8% without it (n 302 and 1,261; lift +3,950%, 95% CI +1,362% to +6,538%); Feature Health **UNHEALTHY** |
| ~95 s | approval: experiment paused, v2 at 0%, 200 of 200 sampled identities served v1, APPLIED |
| 95–148 s | error ratio falls to 0; Prometheus resolves both alerts; Alertmanager sends the recovery |
| 155 s | the fix verified "as predicted on the graph copy"; Feature Health **HEALTHY** |

Lessons from the run:
- **Hypocenter must refresh Flagsmith's results itself when it investigates.** Flagsmith computes results on request,
  and with real alerts nothing else asks for them. `sync(refresh=True)` asks, waits up to 30 s for the new results,
  and falls back to the latest ones when Flagsmith refuses (one refresh per experiment every 5 minutes).
- A 20 s alert window flapped (PaymentsErrors resolved and re-fired at 50 s, so its start time came after
  CheckoutErrors). Fixed with a 30 s window and `keep_firing_for: 30s`.
- Alertmanager `group_by: []` puts every alert in one group (`['...']` is the opposite: no grouping), so payments and
  checkout arrive in one page and Hypocenter opens one incident.
- Back-to-back demo runs: Alertmanager's notification log survives a container restart, so the same alerts in the
  same group count as already sent and wait `repeat_interval` (4 h): no page. `make flagsmith-demo` recreates
  Prometheus and Alertmanager for every run. (Real incidents aren't affected: a new failure after a recovery notifies.)
- **A Hypocenter bug only real Alertmanager traffic could show:** alerts were identified by Alertmanager's
  fingerprint, which is a hash of the labels and so the same every time an alert fires. When CheckoutErrors fired
  for a second outage, Hypocenter took it as an update to the first, already cleared, occurrence and ignored it.
  Alerts are now identified by fingerprint plus start time (the resolved post carries the same start time).
  Test: `test_an_alert_that_fires_again_later_is_a_new_occurrence`.
- The demo must wait for the investigation to be saved before reading the gate: Hypocenter opens the incident first
  and investigates it in the same request, so a gate read in between sees no Flagsmith results yet.

## Completing an experiment strands its variant (21 Nov 2026)

An experiment completed while `v2` was still at 20% kept serving `v2` to about 20% of identities (54 and 68 of 300 in
two samples). Its rollout is a system segment override, `experiment-{id}-rollout`:
- the experiment API refuses to change it ("Cannot change the rollout of a completed experiment.");
- the segment API refuses too (409 `system_segment_modification`, "Change this one through experiment instead.");
- deleting the experiment (204) leaves the override live.

Only deleting the `FeatureSegment` in the Django shell cleared it (300 of 300 back on `v1`). Consequences here:
- `flagsmith.still_serving()` treats a completed experiment with a variant still allocated as live, so its change stays
  a suspect and its results stay evidence.
- If Hypocenter blames one, the approved fix reports that Flagsmith won't let it be changed (409, not applied) instead
  of claiming success. The flag stays unhealthy.
- `demo_incident.py` zeroes a rollout before it completes an experiment.

The draft issue in `upstream-issue-kill-switch.md` covers this too.

## Two flags, one guilty (21 Nov 2026, `make flagsmith-demo`)

Two experiments 5 s apart:
- `new_payment_flow`: v2 at 20%, the broken provider client.
- `checkout_copy_v2`: a pay-button label on checkout, 50/50, harmless. Checkout evaluates it with
  `get_experiment_flag`, so its exposures are recorded.

The label test is the newest change, and it's on the failing service.

| Suspect | Gate | Flagsmith's experiment on `checkout_error` |
|---|---|---|
| F-7000008 `new_payment_flow` | **leader, 9 of 9** | v2 28% vs 0.3% (n 379 and 1,598), chance to beat control 1.5% |
| F-7000009 `checkout_copy_v2` | **rejected**: G3 (something below it was failing first), G4 (alert chain 0.5), G5 (doesn't explain payments), G9 | v2 6.2% vs 5.4% (n 850 and 953), 95% CI −27% to +60%: no difference |

Rollout to verified recovery: 210 s. The judge's confidence was medium (77%), lower than with one flag, because two
flags changed in the same minute. The gate still confirmed, since the alert path and both experiments agree.

## The guardrail watchdog (21 Nov 2026)

`faultline/watchdog.py` works within the refresh limit: a first refresh once an experiment has about 45 s of traffic,
then one per experiment every 5 minutes. It raises `FlagsmithGuardrail` on the flag's service when a guardrail metric
says a variant is losing, and resolves it once nobody is served that variant.

- **`make flagsmith-canary`** (v2 at 5%): monitoring peaked at 2.8% errors and never paged. The watchdog raised
  "v2 shoppers fail 24.1% vs 0.8% (n 54 and 1,055)" about 45 s in. Then: confirmed 9 of 9, Unhealthy, approval,
  200 of 200 on v1, watchdog resolved, verified, Healthy. 154 s from rollout to recovery.
- **20% two-flag demo:** the watchdog now usually catches it first, on payments, and checkout pages after that. A
  page on a service that calls into an open incident's symptom joins that incident. The symptom moves up and
  Hypocenter investigates again: INC-501 climbed payments → checkout, the second look still 9 of 9, and the decoy
  rejected on G3, G4, G5 and G9. Before this rule, the checkout page opened a second incident.

## Guarded rollout from a prompt (21 Nov 2026)

`flagsmith.guarded_rollout` is exposed as the MCP tool `guarded_rollout` (marked destructive: it changes what users
are served) and `POST /api/{tenant}/flagsmith/rollouts` (needs the ingest token on a public server). It preflights
the flag's service, refuses unsafe or meaningless setups, then starts the experiment with a guardrail.

- `make flagsmith-canary` now starts the 5% canary this way. Preflight on payments: *review* (#2 by betweenness,
  4 services above it, a lesson from INC-197). Then the same run as before: no page (2.4% peak), the watchdog raised
  "21.5% vs 0.5%", 9 of 9, fixed, verified, healthy, 145 s.
- Checked over MCP stdio with the SDK's client, inside the app container: 37 tools, `guarded_rollout` destructive,
  `rollout_status` read-only, `rollout_status` reading the live experiment, what users are served and Flagsmith's
  verdict.
- **The preflight counted Kestrel's built-in incidents** (INC-301, INC-304, on the seed's frozen clock) as open
  failures on payments and said *hold*. A real rollout now uses `live_only`: only incidents opened from real alerts
  count. Test: `test_a_live_incident_on_the_service_holds_a_guarded_rollout`.


## Bring your own Flagsmith: a second project (22 Nov 2026)

`make connect` on a project Hypocenter had never seen. It ran against the same self-hosted Flagsmith, in a second
organisation, **Northwind**, with project *Northwind Search* (environments prod and staging). The flags were
`search_v3` (`service: search-api` in its description), `ranking_boost` (tagged `service:ranking`) and `dark_mode`
(no service). Hypocenter had no public URL, so it polled. `flagsmith/second_project.py` plays the people. The alerts
were posted by hand in Alertmanager's format, since there's no Northwind workload.

- **Self-hosted Flagsmith allows one project per organisation** on the free plan: creating a second project in
  "Hypocenter Demo" was refused (403, for the dashboard login and an admin API key alike). A new organisation with
  its own API key was allowed. That's closer to the real case anyway: another team.
- **Connect:** 3 flags, 2 mapped (description and tag), `dark_mode` listed as unmapped. Polling every 15 s; no
  experiments, so verdicts rest on timing and the call path.
- **Run 1, read-write:** the flag was turned on, and polling saw it 15 s later. The incident was confirmed 9 of 9,
  with G9 reading "no experiment on search_v3: timing and path evidence only". After approval, Hypocenter turned
  it off; 200 of 200 identities were served off; it landed APPLIED (Flagsmith's report) and was verified.
- **A bug in the script, not the product:** it posted the second alert with a start time 20 s in the future. The
  decision is stamped after the last alert, so the resolved alerts looked earlier than the fix. The verification
  then read "Not what the graph copy predicted … cleared ()". After fixing the times: "As predicted on the graph
  copy".
- **Runs 2 to 4 found two real bugs.** Both scored 8 of 9 (G6, a rival survives):
  - **The same flag changed again.** The earlier runs' `search_v3` on and off survived as rivals. Now a flag or
    config change superseded by a later change to the same key, before the incident started, is ruled out with
    the reason. Test: `test_a_flag_turned_on_off_and_on_again_is_judged_by_its_last_change`.
  - **Cleared alerts from the last incident.** They counted as this one's first alert, so "search-api, no change"
    looked like it was failing before the flag changed. An alert that cleared before an incident started is now
    left out of it. Test: `test_alerts_that_cleared_before_an_incident_are_not_part_of_it`.

  The planted-fault eval was rerun on the three held-out seeds after both fixes, and is unchanged: 94.5%, 96.8% and
  96.5%. The RCAEval runs were not rerun.
- **The decision clock:** a live decision is now stamped at the real time (and after the alerts it answers).
  Before, it was the last alert plus 60 s, which could be in the future, so a person's change made right after
  approving looked older than the approval.
- **Run 5, read-write:** 9 of 9 on the fifth incident in the same tenant. Flag on to approved fix: 21 s.
- **Read-only (`make northwind READ_ONLY=1`):** after approval, Flagsmith still had the flag on. Hypocenter wrote
  nothing and said "turn search_v3 off" with the link. The person turned it off; polling saw it 9 s later; it landed
  APPLIED, and the resolved alerts verified it.

## The canary again, with its cost (22 Nov 2026)

`make flagsmith-canary`:
- Monitoring peaked at 3.4% and never paged.
- The watchdog raised "v2 shoppers fail 31.7% vs 0.5% (n 63 and 1,093)" about 55 s into the 5% experiment.
  Confirmed 9 of 9; Unhealthy.
- After a 59 s read, approved: experiment paused, v2 at 0%, 200 of 200 on v1, APPLIED. Verified; Healthy.
- The new cost line: 63 shoppers got v2 and 20 failed, all 20 because of it. With everyone on v2 over the same
  window: about 367 failures instead of 26. Rollout to approved fix: 114 s.

## Flagsmith's MCP server, and the judge's confidence (22 Nov 2026)

- **Flagsmith's MCP server** (`flagsmith/flagsmith-mcp:latest`) runs against open-source self-hosted Flagsmith with
  an organisation API key: 54 tools. `get_experiment` returned experiment 25's rollout (v2 at 0% after the fix), and
  `list_project_features` with `project_pk` and `environment` (the numeric id, not the key) returned each flag's
  `environment_feature_state`. The Python SDK (mcp 2.3) uses snake_case (`input_schema`, `is_error`,
  `structured_content`) and its own HTTP client (`create_mcp_http_client`).
- **Counts but no inference.** In one two-flag run, Flagsmith returned v2 60 of 205 failing against control 3 of 912
  with `inference: {"v2": null}`, even after a fresh refresh, so nothing judged the flag. Feature Health was never
  told, and the demo gave up waiting. The watchdog's one refresh had landed then too, and Flagsmith allows one every
  5 minutes. Hypocenter now computes the chance from the counts in that case (Beta-binomial) and says so. Test:
  `test_counts_with_no_inference_from_flagsmith_are_judged_from_the_counts`.
- **Two flags, rerun with both changes** (`make flagsmith-demo`): confirmed 9 of 9. The decoy was rejected on G3,
  G4, G5 and G9. Confidence was **high (over 99%)**, against **77% on timing alone**. Fix: experiment 28 paused, v2 at
  0%; 200 of 200 on v1; Flagsmith's MCP server (`get_experiment`): "experiment 28 (paused): v2 at 0%". APPLIED,
  verified, healthy. The cost: 290 shoppers got v2 and 79 failed (77 because of it); with everyone on v2, about 413.

## Auto-stop, the guided ramp-up and cleanup (22 Nov 2026)

- **A gap found while building auto-stop:** a fix approved under a standing approval was only applied when the
  investigation came in through the API's investigate route. The watchdog and Alertmanager routes left it
  "executed" and changed nothing. Every approval now goes through one path, `faultline/execute.py`.
- **`make flagsmith-canary AUTOSTOP=1`:**
  - A standing approval (disable_flag on payments, one use) was granted before the 5% canary.
  - Monitoring peaked at 1.9% and never paged.
  - The watchdog raised "v2 shoppers fail 24.6% vs 0.3% (n 57 and 1,112)". Flagsmith's engine again returned counts
    with no inference; Hypocenter's Beta-binomial on those counts put the chance under 0.1%.
  - Confirmed 9 of 9. The standing approval **fired on the first look**: under 1%, and v2 on 5% of users.
  - Experiment 30 paused, v2 at 0%; 200 of 200 on v1; Flagsmith's MCP server: "experiment 30 (paused): v2 at 0%".
    APPLIED, verified, Healthy.
  - **88 s from the rollout to a verified recovery, with no person in the loop.** Cost: 57 got v2 and 14 failed;
    with everyone on v2 over the same window, about 287.
  - The cleanup was proposed for Payments: it deletes `NewProviderClient` and the `"v2"` entry in
    `flagsmith/shop/app.py`.
- **`make flagsmith-ramp`:** `checkout_copy_v2` (the harmless label) was given a guarded 5%.
  - After 65 s, `rollout_status` said the next step was ready. The guardrail read 0 of 55 failing against 0.5% of
    1,027: no difference. Flagsmith gave counts with no inference again, so this was Hypocenter's chance.
  - `ramp_rollout` took it to 20%. 20 of 100 sampled users got the new label, and Flagsmith's rollout showed 20%.
  - The next step needs results newer than this one.
- **Flagsmith's missing inference was the rule today, not the exception:** three of today's four experiments got
  counts and no inference. Without the fallback, none of them would have been judged.

## The flag drift audit (22 Nov 2026)

`make flagsmith-drift` ran a 50/50 test on `checkout_copy_v2` (experiment 32), then turned the flag off in the
environment.
- **The audit:** 2 flags against 100 sampled users, with the configuration read through Flagsmith's MCP server.
  `checkout_copy_v2` is off, but 100 of 100 users still got it: 50 "Pay now", 50 "Complete secure checkout". Cause:
  experiment 32 (running) serves v2 to 50%. Fix: set v2 to 0% in experiment 32.
- After v2 went to 0%, the experiment was completed and the flag turned back on, the audit was clean.
- Both demo flags carry one segment override each, left by earlier experiments at 0%. The audit doesn't flag them,
  because it compares what users get, not override counts.

## Screenshots, and a race they found (22 Nov 2026)

The README's Flagsmith screenshots come from real runs, captured from the local dashboard (headless Chrome):
- Feature Health: an *Unhealthy* event, "Hypocenter: new_payment_flow (v2) caused INC-501", with the evidence and
  a link back to the case file.
- The experiment after the fix: paused, with v2 at 0%. Flagsmith's own analysis shows v2 at 30.5% against 0.2%,
  and still says "Collecting data…" with no win probability. It's the missing inference, in Flagsmith's own UI.
- The drift audit's case: the flag reads off while its experiment runs at 50/50.

**The race:** in that canary run, the watchdog saw the variant stop being served and verified recovery before the
approval had finished its own checks (sampling 200 users, then asking Flagsmith's MCP server). The approval then:
- overwrote the verification with "waiting for monitoring";
- skipped the recovery steps, because the fix hadn't landed yet: no Healthy report to Flagsmith, and no cleanup.

Now an existing verification is never overwritten, and when a fix lands after recovery was seen, the recovery steps
run then. Test: `test_recovery_seen_before_the_fix_lands_still_tells_flagsmith`.

## Flags that remember their incidents (22 Nov 2026)

- Flagsmith takes a partial PATCH of a feature's `tags` (`{"tags": [ids]}`) and keeps the rest of the feature. Tags
  have a `description`, which is where the incident's story goes.
- `make flagsmith-canary`: after the verified fix, new_payment_flow was tagged with the incident. The description
  read: "new_payment_flow v2 caused INC-501 on payments: its users failed 31.6% vs 0.3% without it on
  checkout_error. Fixed: paused experiment 35 and set v2 to 0%, verified by monitoring. Cleanup proposed:
  CL-4CCBC3. (Hypocenter)".
- Then `POST /flagsmith/rollouts {"flag": "new_payment_flow", "percent": 20}` was refused: "new_payment_flow has
  caused 1 incident before (…): start at 5% or less, or a person overrides".
- Flagsmith's features list truncates a tag to about 12 characters. "incident INC-501 (22 Nov)" showed as "incident
  INC…", so the label is now "INC-501 · 22 Nov".

## What the obvious fix would have done (26 Nov 2026)

`make flagsmith-demo` again, then `GET /api/kestrel/incidents/INC-501/obvious`:
- The run: new_payment_flow v2 at 20%, the label test (checkout_copy_v2, 50/50) 5 s later. Confirmed 9 of 9; the
  label test rejected on G3, G4, G5 and G9. 307 users got v2 and 90 failed (29.3% vs 0.7%); with everyone on it about
  450. Rollout to verified recovery: 204 s.
- **The obvious fix:** turn off checkout_copy_v2, the newest change, 0.9 min before it broke. On a copy of the graph
  it clears nothing; checkout and payments keep failing, still explained by new_payment_flow (F-7000036), the change
  Hypocenter blames.
- **What it would have cost:** at Flagsmith's last refresh the experiment had run 64 s, with 307 users on v2. That is
  about 288 users a minute getting v2, and about 83 a minute failing above control, for as long as the wrong fix stood.
- **A gap found while building it:** asked after the real fix had worked, every alert had cleared, so the wrong fix
  would have seemed to leave nothing failing. The copy is now judged as it stood when the real fix was approved
  (alerts that cleared after that are firing again in the copy). Test:
  `test_after_the_real_fix_worked_it_is_judged_as_of_that_decision`.
- On Kestrel's planted incidents the obvious fix is the right one on INC-301, INC-302 and INC-304, and the case file
  says so. On INC-305 (a failing host) it rolls back D-1059, which clears nothing.

## The 10-minute guide, tried as a newcomer (26 Nov 2026)

`docs/try-it.md` followed word for word: a fresh clone under another folder name, a new organisation (Lumen, project
Lumen Shop, flags `instant_search` with `service: search` in its description and `one_click_pay`), a three-line
services.yml, the local self-hosted Flagsmith.
- `make connect`: 2 of 2 flags mapped (description, services.yml), polling, tenant `my_lumen_shop`.
- `make connect-up`, flag on, alerts sent with the guide's commands: INC-501 opened, `instant_search` confirmed 9 of 9,
  high confidence. Approved in the browser: Flagsmith reported the flag off. Recovery sent: verified. In Flagsmith:
  the flag off, a Healthy Feature Health event, and the tag `INC-501 · 25 Nov` with the story.
- The MCP command (`docker compose --project-directory ... exec`) answered `list_incidents` from the clone.
- `make connect-down` and `docker compose down -v` left nothing running.

**What it found, all fixed:**
- **An alert on a backend service opened nothing, silently.** An incident opens when a user-facing service pages
  (`tier: 1` or `exposed: true`); the guide's first version sent one alert on the flag's service. The reply now says
  why under `waiting`, and the guide sends the flag's service, then the user-facing one above it.
- **A working fix was marked failed for a moment.** The first of two alerts resolving, with the other still firing,
  marked the fix "not what the graph copy predicted" and could reopen the incident. Alertmanager resolves alerts one
  at a time, so this would happen on real incidents. Now, while everything still firing is what the fix was proved to
  clear, it reads "Recovering as predicted on the graph copy". Test:
  `test_alerts_resolving_one_at_a_time_is_recovery_not_failure`.
- **The start page talked about the demo** ("make flagsmith-demo starts one") on someone's own project. On a
  connected project it now says what Hypocenter is watching and how to start a test incident.
- **An executed flag fix read "applied to the simulated system"**; on a linked tenant it now reads "applied in
  Flagsmith".
- **The guide's MCP command named the container `faultline-app-1`**, which only exists when the folder is called
  faultline. It now uses `docker compose --project-directory`.

## Who changed it, who got it, and a fix for one country (26 Nov 2026)

`make flagsmith-segment`: v2's provider client sends every amount in minor units, as if every currency had cents,
so a yen charge is 100 times too large. v2 at 20% in every country; Japan is 8% of shoppers. Shoppers send their
country and platform as Flagsmith traits, and Prometheus has per-country alert rules for this run only.

**Monitoring.** The whole checkout path stayed at about 1.5–2% errors, under the aggregate alerts' thresholds. Japan
failed 10–18%, and only the per-country rules paged, with `country=JP` on every alert.

**Who got it**, read from Flagsmith when the verdict landed: 86 of the 400 newest identities got v2 (US 35, IN 19,
GB 17, DE 8, JP 7), and Japan was marked failing. Flagsmith's experiment counted 146 on v2 in all.

**The fix** was proposed for Japan only: "of the 86 users in Flagsmith's sample who get v2, 79 are outside country =
JP and nothing pages for them". Approved, it created the segment `hypocenter INC-501: country = JP` and an override
at priority 0 serving v1, above the experiment's own segment. Then the checks: 100 of 100 identities with
`country = JP` got v1, and of 100 with `country = US`, 21 still got v2 (the 20% split). Flagsmith reported it, so it
was APPLIED. The guardrail watchdog stood down for v2 18 s after the fix. When Japan's pages resolved, the fix was
verified ("all alerts cleared"), Feature Health went back to Healthy, and the flag's Flagsmith tag `INC-501 · 26 Nov`
says it was fixed for Japan only. No cleanup was proposed: v2 still serves everyone else. 278 s from the rollout to
the verified recovery. The cost card: 146 users got v2 and 12 failed.

**What we learned about Flagsmith, checked before relying on it:**
- **A segment override at priority 0 beats a running experiment.** Flagsmith runs an experiment as a segment
  override (`experiment-<id>-rollout`, priority 12 here). With a 50/50 label experiment running, a priority-0
  override for `country = JP` gave 60 of 60 JP identities the control value, and US identities kept the 50/50 split.
  So a fix can be for one segment while the experiment goes on for everyone else.
- **The audit log is invisible to the API on the free plan.** `GET /api/v1/projects/{id}/audit/` answers 200 with
  `count: 0`, though the entries are in the database: `audit_log_visibility_days` is 0 on the free plan, cloud or
  self-hosted, and unlimited on Scale-Up, Enterprise or with a self-hosted licence. Hypocenter says "not visible on
  this plan", not "nobody".
- **Starting an experiment sends no webhook.** Creating and starting experiment 38 sent no `FLAG_UPDATED`. Changing
  a rollout does send one (zeroing the old label test's rollout did, with `changed_by` the user's email), for the
  `experiment-<id>-rollout` segment state. The experiment object has no creator either. So on a free plan nobody can
  say who started an experiment, except Hypocenter when it started it (`guarded_rollout` records who asked). The case
  file says so in those words.

**What the runs found in Hypocenter, all fixed:**
- **The guardrail watchdog opened the incident first** in one run, with an alert that has no country, so the fix was
  first proposed for everyone. When the per-country pages joined, it was narrowed to Japan. The watchdog's alert no
  longer counts toward "which segment is failing": it's the experiment across all its users.
- **A segment fix could never verify.** Flagsmith's experiment numbers are cumulative, so the guardrail alert kept
  firing on the failures from before the fix. After a segment fix lands, the watchdog stands down for that
  experiment's variant, and the per-country pages watch everyone else. A later experiment on the same flag is watched
  as usual.
- **A climb during a running investigation was dropped.** The watchdog's investigation was still waiting on
  Flagsmith's refresh when checkout paged, so the second look was refused as busy, and the case kept its first, partial
  proof. Now it runs when the first one ends. Test: `test_a_climb_during_a_running_investigation_is_looked_at_again`.
- **A fix proposed again kept its first proof.** The second look found the fix already proposed and kept the proof
  made at the first look, when only payments had paged. So while checkout's page for Japan was still draining, the
  fix read "not what the graph copy predicted" for a moment, until that page resolved too. A fix proposed again is now
  proved again on the incident as it stands.
- **A scope can stop holding.** In the tests, an alert without the country joined after the fix was proposed for
  Japan. The scope is now checked whenever an alert joins and again at approval; if it no longer holds, the fix is
  widened to everyone and says why.
- **The scope box rendered at the top of the page**, because the class name `.scope` was already the graph's
  positioned toggle. It's `.fix-scope` now.

**The CI check** on a real diff (this session's shop change, which reads both flags with traits): it found
`new_payment_flow` and `checkout_copy_v2` through their SDK calls and answered *review* for both:
- `new_payment_flow`: it caused 2 incidents before, read back from its Flagsmith tags (`INC-501 · 22 Nov`,
  `INC-501 · 25 Nov`), so roll it out guarded from 5%; and payments is the #2 chokepoint;
- `checkout_copy_v2`: checkout is the #1 chokepoint.


## On Flagsmith cloud (26 Nov 2026)

The bring-your-own path, on Flagsmith cloud's free plan: a new organisation, an organisation API key, and
`make northwind-cloud`. It creates project *Northwind Search* there (the same flags as the self-hosted Northwind run),
connects it with `make connect FLAGSMITH_URL=https://api.flagsmith.com`, and runs one incident. As before, only the
alerts are posted by hand.

| Step | Result |
|---|---|
| `make connect` | 3 flags found, 2 mapped (one by description, one by tag). Polling, no public URL. Flagsmith's hosted MCP server at `mcp.flagsmith.com` answered with **54 tools** |
| A flag turned on | seen by polling **16 s** later |
| Alerts on search-api, then web | `search_v3` guilty, **9 of 9** checks, no experiment |
| A person approves | Hypocenter publishes a new version of the flag, off; **200 of 200** sampled users served off; the hosted MCP server says "search_v3 is off in the environment" |
| Alerts resolve | verified. Flagsmith shows a Healthy event and a tag per incident, such as `INC-502 · 26 Nov`, with the story |
| Read-only (`READ_ONLY=1`) | Hypocenter wrote nothing; the person turned the flag off, and a poll marked the fix landed |
| The fix for one country (called directly, with the flag on) | a segment and an override at priority 0, as a new version: **100 of 100** `country = JP` users off, **100 of 100** US users kept the flag |

**What cloud found in Hypocenter, all fixed:**
- **Every flag write was refused.** New environments on Flagsmith cloud use v2 feature versioning. There a flag changes
  only by publishing a new version of it (`POST /environments/{id}/features/{id}/versions/` with
  `publish_immediately`); `PATCH .../featurestates/` and `create-segment-override` answer 400, "This environment uses
  v2 feature versioning". Self-hosted environments don't have it on by default, so no local run had met it. Hypocenter
  now reads `use_v2_feature_versioning` and publishes a version for both the fix for everyone and the fix for one
  segment. Tests: `test_on_flagsmith_clouds_versioned_environments_the_fix_publishes_a_new_version` and
  `test_on_a_versioned_environment_the_fix_for_one_segment_is_a_new_version_too`. Experiments on a versioned
  environment weren't tried: on cloud they need a data warehouse connected.
- **Approving took 67 s.** Checking what 200 users are served meant 200 requests to Flagsmith one after another,
  about a third of a second each over the internet. They now run 16 at a time (`HYPOCENTER_SERVED_WORKERS`): **11 s**.
- **A plain on/off flag was counted as served "None"** when on. It's "on" now.

**What the run script got wrong, fixed:** it read the clock before writing the flag, and a cloud write takes a few
seconds. So its first alert was dated 5 s before Flagsmith's own time for the change, and Hypocenter rightly refused
to blame a change that came after the failure began: the first run blamed nothing. The script now dates the alerts
from after the write. (Clock skew against Flagsmith cloud was under 1 s.) The incident from that run was closed with no
cause, and that tenant then remembered search-api failing on its own: the next run there scored 8 of 9, with that as a
rival. A fresh tenant scored 9 of 9, twice.

## Blaming an innocent flag (26 Nov 2026)

Hypocenter blames a flag only when the flag's Flagsmith experiment says its users fail more (G9), and the watchdog
pages a person when a running canary's experiment says so. How often does that go wrong? `make blame-eval` simulates
the experiments and asks, **46,800** times, with Flagsmith's own engine (`experimentation/stats.py`, copied at run time
from the `flagsmith/flagsmith` image, 2.293.0; its results floor and the flip for lower-is-better metrics mirrored from
`_infer_treatment`) and Hypocenter's own code (`flagsmith.interpret`, and the watchdog's timing: a first look 45 s in,
then one refresh every 5 minutes, Flagsmith's limit). Identities arrive at random and fail with their arm's rate. The
grid: rollouts of 5, 20 and 50%; 100, 500 and 1,500 identities a minute; base failure rates of 0.5, 1 and 2%; buggy
variants failing 3, 10 and 40 times as often. Seed 7, 400 experiments per cell; results in
[docs/blame-eval.txt](../docs/blame-eval.txt) and `docs/blame-eval.json`, which `make claims` checks the README against.

| Situation | Rule | Result |
|---|---|---|
| A harmless canary, watched for an hour (10,800) | Flagsmith's 5% read afresh at every look (before) | a person paged about **13.8%**; stopped on a standing approval 2.1% |
| | the 5% spent over the looks (now) | paged **3.3%**; stopped 1.0% |
| | read once, at the end | 3.0% |
| Two flags changed minutes apart, one with a bug (10,800) | blame the newest change | the innocent flag **50.7%** |
| | Hypocenter's experiment check, when the incident is read | right **78.0%**; the innocent flag **2.4%** (1.9% alongside the guilty one, which G9 sends to a person); too early to judge, timing only 11.2%; both cleared 8.4% |
| The buggy canary, watched (same 10,800) | before | caught within 30 minutes **97.9%**, median 6 min |
| | now | caught within 30 minutes **90.0%**, median 6 min |
| Something else broke, two harmless flags changed (3,600) | blame the newest change | an innocent flag **100%** |
| | Hypocenter's experiment check | an innocent flag **4.3%**; too early, timing only 14.5% |
| A buggy variant whose failing users crash before their exposure is recorded (7,200) | without the split check | the guilty flag cleared **45.9%**; blamed 43.5% |
| | with it (now) | cleared **28.3%**; split found broken 60.9%, judged on timing and path; blamed 1.5% |
| Harmless canaries (the 10,800 above) | the split check | called broken **0.1%** |

**What it found, fixed:** the watchdog read Flagsmith's "losing" verdict (chance to beat control under 5%) afresh at
every refresh. Each look is a fresh chance for a harmless canary to look bad by luck, so over an hour's 12 looks it
paged a person about 13.8% of the time, against 3.0% for a single read; up to 27% for a 5% canary on 100 identities a
minute. It's the same trap as stopping an A/B test the first time it crosses 95%. Of the false pages, 58% came from
Hypocenter's own Beta-binomial fallback (Flagsmith gives no inference under 5 failures per arm) and 42% from Flagsmith's
inference. Now the bar at look k is 5% × 6/(π²k²): 3.0% at the first look, 0.76% at the second, 0.34% at the third.
Those add up to 5% over every look there could ever be, so a harmless canary is paged about at most 5% of the time
however long it runs (measured: 3.3%). The autostop's 1% is spent the same way. Looks too early to judge (under 50
identities an arm) spend nothing: the first version counted them too, and caught only 85.5% of buggy canaries within
30 minutes; counting from the first look that could judge, 90.0%. Tests:
`test_the_watchdog_spends_its_5_percent_over_the_looks`, `test_looks_too_early_to_judge_spend_nothing`.

**What it costs:** weak bugs on small, quiet canaries. A variant failing 3 times as often, at 5% of 100 identities a
minute, was paged within 30 minutes 43% of the time, against 75% before. Strong bugs (10 and 40 times) on 500 or more
identities a minute are caught every time, as fast as before.

**A split that lies, found and fixed.** An experiment can only be trusted if users were split as it says. Flagsmith
checks that (sample ratio mismatch, `srm_p_value` in every result), but on every experiment we made it returned
nothing: its check reads the split from the environment's default allocation (a TODO in its code says it should read
the experiment's), and an experiment that sets its split on its own rollout, as Hypocenter's do, gets none. Reported upstream as [#9128](https://github.com/Flagsmith/flagsmith/issues/9128); a fix is parked in
[#8798](https://github.com/Flagsmith/flagsmith/pull/8798). So a
variant whose failing users crash before their exposure is sent looks healthy: they vanish from it, and in the
simulation its experiment cleared the guilty flag 45.9% of the time (90% of the failing users lost, 10 and 40 times the
base rate, read 10 minutes in). Hypocenter now uses Flagsmith's p when there is one, and otherwise runs the same
chi-squared test (checked against Flagsmith's `srm_p_value` to 1e-12) on the identities per variant against the
experiment's own split, when that split hasn't changed since Hypocenter first saw it (no ramp, no change: the counts
are totals since the start) and every variant expects at least 5. Under p 0.001, Flagsmith's threshold, the verdict
is `broken_split`: it can't blame or clear the flag, G9 says so and falls back to timing and the path, the watchdog
doesn't page on it, and a ramp is refused. Cleared went from 45.9% to 28.3%. The cost: the 43.5% the corrupted
experiment had blamed correctly are now judged on timing and the path. Healthy canaries were called broken 0.1% of the
time. Tests: `test_the_sample_ratio_check_is_flagsmiths_test`, `test_a_broken_split_neither_blames_nor_clears`,
`test_the_split_is_only_tested_while_it_stands`.

**Not overselling a result, fixed (26 Nov 2026, evening).** WeMakeDevs' guide to the scorecard says it plainly:
while the 95% credible interval on the difference still spans zero, the data is consistent with the variation being
worse as well as better. Hypocenter called a flag guilty on Flagsmith's 5% alone, so with a chance between about
2.5% and 5% the case file could show GUILTY beside an interval like −3% to +80%. Now "worse" also needs the interval
clear of zero; under 5% with it spanning zero the verdict is `leaning_worse`: G9 says it leans against the flag but
isn't proven yet and needs more traffic, and falls back to timing and the path; the flag is never cleared on it; the
watchdog doesn't page on it; a ramp is refused; the stamp reads "Flag leading, not proven". Measured with
`make blame-eval`:

| | Flagsmith's 5% alone | and the interval clear of zero (now) |
|---|---|---|
| Incident, two flags, one guilty: innocent flag blamed | 2.4% | **0.9%** |
| the same: guilty flag named | 78.0% | 74.2% (the rest judged on timing and the path) |
| Something else broke: a harmless flag blamed | 4.3% | **1.4%** |
| Harmless canary watched for an hour: paged (with the 5% spent over the looks) | 3.3% | **2.6%** |
| Buggy canary caught within 30 minutes | 90.0% | 89.5% |

Test: `test_a_flag_is_guilty_only_once_the_interval_clears_zero`.

**What it doesn't measure:** the graph checks (G1 to G8: timing, the call path, rivals). They come on top of G9 at an
incident and are measured by `python -m faultline.eval`. The 4.3% when something else broke is G9 alone: Flagsmith's own
5%, read once.

## The key and the webhook secret never leave (26 Nov 2026)

`test_the_api_key_and_webhook_secret_never_leave` connects a project with a dummy organisation API key and webhook
secret, runs a whole incident (a flag change seen by polling, alerts, the investigation, an approved fix, a watchdog
tick), then searches all of it for them: every node and edge property in the tenant's graph, 15 API responses (the
case file, the gate, the timeline, the postmortem, the Flagsmith card, the watchdog and drift status), seven MCP tools
an agent can call (`run_cypher` over every node included) and every log line. Only `connect.env` may hold them. It
found one: the report `connect()` returns carried both in plain text. `make connect` prints a summary that leaves them
out, so they were shown nowhere, but one log line or endpoint away. The report now says
`<hidden: N characters, in connect.env>`.

## Experiments on Flagsmith cloud (27 Nov 2026)

`make northwind-cloud-experiment` (flagsmith/cloud_experiment.py): the same Northwind Search project on Flagsmith cloud's
free plan, two multivariate flags this time, each a real Flagsmith experiment with the lower-is-better metric
`search_error`: `search_ranker` (search-api) v2 for 20%, whose searches fail 30% of the time, and `results_grid` (web)
v2 for 50%, harmless and started 20 s after it (the newer change). 1,132 simulated searchers went through the official
Python SDK (`get_experiment_flag` for the exposures, `track_event` for the failures) into Flagsmith's managed warehouse.
Only the searchers and the alerts are made up.

| Step | Result |
|---|---|
| Flagsmith's results, as its engine computed them | `search_ranker` v2 66 of 176 failed vs 5 of 649 (chance it beats control 1.6%, 95% CI +414% to +9121%); `results_grid` v2 41 of 460 vs 38 of 461 (36%) |
| The watchdog | paged by itself at its first look, 142 s before the hand-posted alerts: "v2 shoppers fail 37.5% vs 0.8% ... under 3.04% at look 1" |
| The incident | 9 of 9 checks; G9 blamed `search_ranker` on Flagsmith's numbers and cleared `results_grid` by its own experiment; over 99% sure, 77% on timing alone |
| A person approves | experiment paused, v2 to 0%: 200 of 200 sampled users on control, landed, in 11 s |
| Alerts resolve | verified; Feature Health unhealthy, then healthy |

**What cloud showed, and what changed:**
- **A variant without a key gets no exposures.** The first run's experiments showed control only: Flagsmith dropped
  the key given when the flags were created (as self-hosted does), and a variant without a key has its exposures
  dropped, so the experiment can never see it fail. `guarded_rollout` now refuses such a variant and says why, and
  `make connect` lists every variant without a key (`test_connect_warns_about_a_variant_without_a_key`).
- **Completing an experiment needs a rollout decision on cloud** (`rollout_decision`: control, a variant, or off).
  Hypocenter never completes one (its fix pauses the experiment and sets the guilty arm to 0%), so only the run
  script's cleanup changed.
- **`srm_p_value` is empty on cloud too** (Flagsmith #9128); Hypocenter's own split check covers it.
- **The free plan's warehouse said `pending_connection` while counting events** (3,942 by the second run): it works.
- **A watchdog look takes over 30 s against cloud** (it waits up to 30 s for a results refresh), so an experiment that
  starts mid-look shows a negative age once; it's skipped until it is old enough, as intended.

## The exact change, a drift check, and undo (27 Nov 2026)

Two rivals in the same incident space (Firebreak and FlagRewind) show the exact change before approval, keep the way
back, and FlagRewind refuses a write when Flagsmith moved since the plan. Hypocenter now does all three:
- **The plan.** When a flag fix is proposed, Hypocenter snapshots the flag in Flagsmith (the experiment's status and
  whole rollout, or the flag's own setting) and shows what approving does, exactly, with the exact undo. Live on the
  demo: "pause experiment 54 (its results stay as evidence); set v2 from 20% to 0% in experiment 54's rollout",
  undo "set v2 back to 20% ...; start experiment 54 again".
- **The drift check.** At approval the snapshot is taken again; a different fingerprint refuses the approval, says
  what changed ("it was on, no experiment, now off, no experiment") and redoes the plan, so the person approves the
  change they saw on the state they saw.
- **Undo.** The state just before the fix is kept. **Undo this fix** proposes a `restore_flag` action; once a person
  approves it, the split is put back and a paused experiment is started again (Flagsmith allows paused to running),
  or the flag is turned back on (a published version on a versioned environment). The incident opens again. Live on
  the demo: "put experiment 54's split back (v2 for 20%) and started it again", 41 of 200 sampled users on v2 again.
  A fix for one segment is undone by hand for now (the plan says so).
Tests: `test_a_fix_shows_its_exact_change_and_is_refused_if_flagsmith_changed`,
`test_an_executed_fix_can_be_undone_after_a_person_says_yes`, `test_an_experiment_fix_and_its_undo_are_spelled_out_exactly`.

## Replaying real Flagsmith answers (27 Nov 2026)

`make record-flagsmith` asks a real Flagsmith every GET Hypocenter makes, through Hypocenter's own client, and saves
the answers in `tests/fixtures/flagsmith/` with every environment key, API key, secret, email and name replaced
(checked against the credential files: none survives). 20 from self-hosted 2.293.0 after `make flagsmith-demo`, 26
from Flagsmith cloud after `make northwind-cloud-experiment`. `tests/test_flagsmith_replay.py` (11 tests):
- **Hypocenter reads them.** The cloud incident's own numbers give the same verdicts: `search_ranker` worse on
  Flagsmith's inference (176 and 649 identities), the decoy no difference; self-hosted likewise.
- **The trap, kept.** Cloud experiment 1055, whose variant had no key: Flagsmith's results hold control only, and
  Hypocenter has nothing to judge v2 on. That is the evidence behind `guarded_rollout`'s refusal and `make connect`'s
  warning. (Replay catches what Flagsmith answers, not what it does on create: the dropped key itself was found live.)
- **What Hypocenter reads is where it looks**: environment, experiments, rollout, results, variants, metrics, identity
  flags, on both. It found one difference the fakes never showed: on cloud a completed experiment comes back with
  `experiment_rollout: null` (completing with a rollout decision removes the rollout). Hypocenter already read it as
  serving nobody; now a test says so.
- **The fakes answer in Flagsmith's shape.** The connect tests' fake Flagsmith, asked the same things, says nothing
  Flagsmith wouldn't (no key it lacks, no other type); blame_eval's simulated results have the real results' shape.
- Cloud's experiments also carry `rollout_decision` and `rollout_variant`, which self-hosted 2.293.0 doesn't.

## The Flagsmith CLI (27 Nov 2026)

Every flag fix and its undo now also come as Flagsmith CLI commands (flagsmith 2.0.0), shown under the plan and handed
over in read-only mode: `flagsmith flag disable <flag>` / `enable` for a plain flag, and for an experiment
`flagsmith api .../experiments/<id>/pause/`, a PATCH of its rollout with the exact split, and `.../start/` for the undo
(the CLI has no experiment command; `flagsmith api` calls Flagsmith with the CLI's own credentials). For a fix on one
segment, the undo is `flagsmith flag delete <flag> --segment "<name>"`. No key is written out: the commands read the key,
project and environment from connect.env.

**Each kind run exactly as Hypocenter generated it, and back:**
- Flagsmith cloud (versioned environment), `search_v3`: enabled → `flag disable` → disabled → `flag enable` → enabled.
- Self-hosted 2.293.0, experiment 57 (`checkout_copy_v2`): running, v2 50% → the fix → paused, v2 0% → the undo →
  running, v2 50%.

**Learned on the way:** away from api.flagsmith.com the CLI ignores `FLAGSMITH_API_KEY` and wants it host-scoped,
`FLAGSMITH_API_KEY_localhost_8000`; the generated setup line does that. And `flagsmith api` takes a JSON body on stdin
(`--input -`), so an experiment's whole rollout goes through it. Test: `test_the_fix_and_its_undo_as_flagsmith_cli_commands`.

## Against a fresh Claude agent, blind (28 Nov 2026)

`make versus` (faultline/versus.py): 12 planted incidents on a four-service project. Two flags change a minute apart,
each a Flagsmith experiment whose results come from simulated identities scored by Flagsmith's own `stats.py`; one is
guilty, or neither is. The kinds: the harmless change is the newer one (4); the buggy flag is on the service users see
(2); the data is still thin (2); something else broke while two flags rolled out (2); a variant with no key, so
Flagsmith has control only (1); a variant whose failing users mostly never record their exposure (1).

- **Claude:** a fresh agent per case, no tools, given the prompt in `docs/versus/prompt.md` and only the case's
  evidence (`docs/versus/cases/`): the call graph, the flag change log, the alerts, and each experiment's results as
  Flagsmith's API returns them. Answers: `docs/versus/claude.json`.
- **Hypocenter:** its real pipeline on the same incident, in a fresh tenant: the changes, the verdicts as its sync
  records them, the alerts through Alertmanager's format, its investigation and its nine checks.
- **Scored** against the planted truth, kept apart in `data/versus/truth.json` (`make versus-score`):

| | right | innocent flag named | held back |
|---|---|---|---|
| Hypocenter | **11** | 0 | 1 |
| Claude | **10** | 0 | 2 |

Read it plainly: given Flagsmith's own numbers, a capable model doesn't fall for the timing trap either (c01 to c06
both right), and neither side named an innocent flag. The two differ on thin data (c07: Hypocenter named the flag on
timing and the call path, and said so; Claude held back, reasoning that 1 failure in 22 couldn't explain the errors)
and both held back where the experiment hid the failures (c12). Time: Hypocenter 0.2 s per incident from the alerts
to a checked verdict, a fix proven on a graph copy and an approval waiting; Claude 6 to 14 s (median 7.8 s) with the
evidence gathered for it, and an opinion, not a checked fix. Not measured: an agent gathering that evidence itself
through Flagsmith's MCP server, which is slower still. Case c12 was meant to break the split; at this bug's strength only
~31 failing users went missing, too few for the split check, and the case was left as generated rather than tuned.

## A spend cap, and no key in git (28 Nov 2026)

Two things Darwin (Track 02) does, added after reading it:
- **A hard cap on Claude** (`faultline/budget.py`): with `ANTHROPIC_API_KEY` set, every request is checked before it is
  sent against `HYPOCENTER_CLAUDE_TOKENS` (default 2,000,000 tokens, input, output and cached together), reserving its
  `max_tokens`; the response's usage is added after. One ledger behind a file lock, so the API, the watchdog and
  `make live-run` share the total. Past the cap no request is sent (not even a client made), the offline playbook
  answers, and the case file says why. Tokens rather than dollars, so no prices go stale. Tests: `tests/test_budget.py`.
- **A secrets guard in git** (`scripts/git-hooks/pre-commit`, `make hooks`): a commit is refused if it adds a credential
  file (`connect.env`, any `.env`, local Flagsmith credentials, `*.json.cache`) or a line that looks like a key
  (Flagsmith server keys, Anthropic, GitHub and AWS keys, private keys, a value after `FLAGSMITH_API_KEY=`), and the
  key isn't echoed back. `--all` checks every tracked file: the repo passes. Tests: `tests/test_hooks.py` (git is in
  the image for them).


## A plain flag, proved guilty during the incident (29 Nov 2026)

`make flagsmith-diagnostic`, self-hosted Flagsmith. `fast_provider_timeout` is a plain on/off flag read by payments
(no experiment), with a real bug: the same units typo as v2, a 0.3 s provider timeout.

- Turned on for everyone in Flagsmith at T+0. Errors reached about 30%; PaymentsErrors fired, then CheckoutErrors.
- T+80 s: Hypocenter opened INC-501. Verdict confirmed on timing and the call graph, with G9 saying "no experiment on
  fast_provider_timeout: timing and path evidence only". Offered beside the fix: turn it off for a random 50% of users
  for 2 minutes.
- Approved: a segment with Flagsmith's percentage split and an override at priority 0 serving it off. 99 of 200
  sampled identities got it off, 101 still had it.
- Measured from Prometheus (checkout, 100 s before against 100 s during, after a 20 s settle): 29.9% of 2,600
  requests failed before, 14.9% of 2,363 during. +101% with the flag on for everyone (95% CI +79% to +124%; chance it's
  harmless under 0.1%): convicted. The prediction for a flag behind every failure was about +100%.
- G9 then read the diagnostic, 9 of 9. The fix turned the flag off for everyone (200 of 200 sampled users off) and took
  the diagnostic segment down. All alerts cleared; verified 340 s after the rollout.

Two things the first try against Flagsmith found (`split_off`, probed on a throwaway flag first): a segment override
needs a `feature_state_value` even when it only turns the flag off (HTTP 400 without one), and the percentage-split
condition takes no property. Both are handled.

## Eight outside testers (29 Nov 2026)

Eight people outside the project ran Hypocenter on 29 Nov and reported back (what they ran, whether it worked first
time, how long it took, and a comment). All eight had it working first time, in 8 to 15 minutes.

- Six ran it on their own Flagsmith: four software engineers (three with `make connect`, one with custom flags) and
  two startup founders (one with live flags). Two engineering students ran `make flagsmith-demo`.
- Seven said they would use it on a real team; one didn't answer that question.
- What they singled out: the decoy flag cleared by its own experiment, checking what users are actually served
  rather than the toggle's state, and canary guardrails behind a human approval for a small team.
- Nothing broke and no one reported a confusing step, so there was nothing to fix from this round.
- Names are used with their permission; one asked for theirs to be withheld, one stayed anonymous. They took no
  screenshots, so the README's table is their reports, not captured output.

## Two flags that break only together (29 Nov 2026)

Each flag's own experiment can't see two changes that are harmless alone and fail together. `faultline/interaction.py`
compares four groups of users (neither flag, only one, only the other, both), counted from the app's requests labelled
with the flags they were served (`checkout_flag_requests_total{outcome, flags}` in the shop). Verdicts: together, one
flag alone, both separately, neither, unclear, or too few. "Together" proposes turning off the later flag only.

- When both flags are partly rolled out the groups exist already, and the check writes nothing (`GET
  /api/{tenant}/incidents/{id}/interaction`, MCP `flag_interaction`).
- When a flag is on for everyone, a person approves a four-way test: each flag off for a random half, independently,
  for 3 minutes. The watchdog measures it, takes both splits down, and proposes the fix.
- The four groups are judged whenever two flags changed (read-only): a pair that breaks together also shows in each flag's own experiment, so a convicted flag does not rule it out. The four-way test (a write) is offered only when neither flag is convicted.
- Tests: `tests/test_interaction.py` (statistics, metric parsing, the live-groups path and the four-way test with
  Flagsmith and Prometheus stubbed).
- **Live, on the demo server (29 Nov, real Flagsmith and the shop's real traffic):** with new_payment_flow v2 at 20%
  and checkout_copy_v2 at 50%, `GET /api/kestrel/incidents/INC-501/interaction?window=300` counted 2,503 checkouts:
  both off 0.5% of 1,685 failing; only new_payment_flow 37.1% of 167; only checkout_copy_v2 0.0% of 524; both 32.3% of
  127. Verdict "a": new_payment_flow alone is the cause and checkout_copy_v2 is cleared, which is the demo's truth.
  Nothing was written to Flagsmith. 
- **Found on the way:** the server's 3-hourly reset had been failing since the first one. An unapproved incident leaves
  its experiments running, and Flagsmith 2.295+ (pulled as `latest` on the server) refuses to complete one without a
  `rollout_decision`, so the cleanup failed silently and the new experiment got 409. `demo_incident.py` now retries
  with `rollout_decision: control` and stops loudly if it still can't.
- **A pair that only breaks together, live (29 Nov, `V2_BUG=pair` in the shop):** v2 puts the pay button's label on
  the card statement; "Complete secure checkout" is over the 22 characters card networks allow, "Pay now" fits, and the
  old client sends no label. With v2 at 20% and the new label at 50%, the investigation's pair check counted: both off
  0.6% of 1,354; only new_payment_flow 0.3% of 327; only checkout_copy_v2 0.3% of 1,331; both on **100% of 324**.
  Verdict "together", and the fix proposed: turn off checkout_copy_v2 (the later change), new_payment_flow can stay.
  Nothing was written to Flagsmith to find it.
- **Found on the way:** the first count used the last 10 minutes, which on the server still held the previous run's
  traffic (the timeout bug, where v2 fails alone), and said "new_payment_flow alone". The window is now since the later
  of the two flag changes, when all four groups exist (`interaction.since_both`).
- **The four-way test, live (29 Nov, `flagsmith/pair_test.py` on the demo server):** both flags on for *everyone*
  (new_payment_flow v2 and the new pay button label), no experiment on either, shop in `V2_BUG=pair`: 100% of checkouts
  failing. Hypocenter proposed the four-way test; approved, it put two independent splits in Flagsmith (`hypocenter
  diagnostic: checkout_copy_v2` and `… new_payment_flow`). While it ran, checkout failures fell to **20.6%** (only the
  "both on" quarter still failing). When the window ended the watchdog counted: both off 0.3% of 338; only
  checkout_copy_v2 0.0% of 361; only new_payment_flow 0.9% of 318; both on **100% of 310**. Verdict "together"; both
  segments removed from Flagsmith; fix proposed: turn off checkout_copy_v2. Then both flags were put back.
- **Found on the way:** the incident's first verdict came before the second flag change reached the graph, so there
  was no pair yet and no test on offer; the next look (Run the agents) proposed it. `pair_test.py` asks for that look
  after a minute. Also, with both flags on for everyone and no experiment, the main judge's leader was "payments (no
  change)": the call graph and timing can't tell two simultaneous flags from infrastructure. The four-way test is what
  named the pair.

## Reported upstream (29 Nov 2026)

- **[Flagsmith #9188](https://github.com/Flagsmith/flagsmith/issues/9188):** turning a flag off doesn't stop its running
  experiment; identities keep getting the variant while the toggle reads off (gotcha 9: 64 of 300 on v2). Pausing is
  covered by #9186 (filed the same day by someone else), and the completed-experiment case (#9120) was fixed in 2.295.2,
  where Complete takes a rollout decision, so neither is repeated there.


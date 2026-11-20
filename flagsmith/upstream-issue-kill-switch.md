# Draft issue for github.com/Flagsmith/flagsmith (for you to post; not posted)

**Title:** Turning a flag off (or pausing its experiment) doesn't stop users being served the experiment's variants

**Describe the bug**

While an experiment is running on a multivariate flag, the experiment's rollout decides what identities are served.
Turning the flag off in the environment, or pausing the experiment, does not change what users get. In an incident,
the obvious kill switch looks like it worked while users keep getting the broken variant.

**Steps to reproduce** (self-hosted open source, `flagsmith/flagsmith:latest`, 2026-11-20, Python SDK 6.6.0)

1. Multivariate flag `new_payment_flow`: control value `v1`, option `v2` (key `v2`).
2. Create and start an experiment on it with rollout 100%, `v2` at 20%.
3. `PATCH /api/v1/environments/{key}/featurestates/{id}/ {"enabled": false}` (reads back `enabled: false`).
4. Evaluate the flag for 300 new identities (`get_identity_flags(...)`): **64 are served `v2`, every flag shows enabled.**
5. `POST /api/v1/environments/{key}/experiments/{id}/pause/` → status `paused`. Evaluate again: **still 64 of 300 on `v2`.**
6. `PATCH …/experiments/{id}/rollout/` with the whole rollout and `v2` at 0%: **300 of 300 on `v1`.**

**Expected behaviour**

At least one of:
- the environment flag being off stops experiment variants (a kill switch that kills); or
- pausing an experiment stops serving its variants; or
- the dashboard and API warn, when a flag with a running experiment is turned off, that users will keep getting the
  experiment's variants.

**Also seen**
- `PATCH …/experiments/{id}/rollout/` with a partial body is a 400 (`rollout_percentage`, `feature_state_value`
  required), so the only working stop needs the full rollout.

**Context**

Found while building an on-call agent that stops a guilty variant after a person approves. It now verifies a fix by
evaluating the flag for a sample of identities rather than trusting the setting.

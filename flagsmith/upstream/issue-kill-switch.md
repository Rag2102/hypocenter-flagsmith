**Describe the bug**

While an experiment is running on a multivariate flag, the experiment's rollout decides what identities are served.
Turning the flag off in the environment, or pausing the experiment, does not change what users get. In an incident,
the obvious kill switch looks like it worked while users keep getting the broken variant.

**Steps to reproduce** (self-hosted open source, `flagsmith/flagsmith:latest`, 2026-11-20, Python SDK 6.6.0)

1. Multivariate flag `new_payment_flow`: control value `v1`, option `v2` (key `v2`).
2. Create and start an experiment on it with rollout 100%, `v2` at 20%.
3. `PATCH /api/v1/environments/{key}/featurestates/{id}/ {"enabled": false}`. It reads back `enabled: false`.
4. Evaluate the flag for 300 new identities (`get_identity_flags(...)`): **64 are served `v2`, and every one shows the flag enabled.**
5. `POST /api/v1/environments/{key}/experiments/{id}/pause/`: status `paused`. Evaluate again: **still 64 of 300 on `v2`.**
6. `PATCH /api/v1/environments/{key}/experiments/{id}/rollout/` with the whole rollout and `v2` at 0%: **300 of 300 on `v1`.**

The flag's toggle in the dashboard reads off throughout steps 3 to 5.

**Expected behaviour**

At least one of:
- the environment flag being off stops the experiment's variants (a kill switch that kills); or
- pausing an experiment stops serving its variants; or
- the dashboard and API warn, when a flag with a running experiment is turned off, that users will keep getting the
  experiment's variants, and point to the rollout as the way to stop them.

**Also seen**

- `PATCH …/experiments/{id}/rollout/` with a partial body is a 400 (`rollout_percentage` and `feature_state_value`
  are required), so the only stop that works needs the full rollout in the request.
- Related: once an experiment is completed, its rollout override keeps splitting identities (#9120).

**Context**

Found while building an on-call agent on Flagsmith that turns off a guilty variant after a person approves. It now
checks a fix by evaluating the flag for a sample of identities rather than trusting the toggle, and runs a periodic
audit that compares each flag's configuration with what sampled identities are actually served.

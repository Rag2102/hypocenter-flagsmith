<!-- Posted 29 Nov 2026 as https://github.com/Flagsmith/flagsmith/issues/9188 -->
**Title:** Turning a flag off doesn't stop its running experiment: identities keep getting the variant while the toggle reads off

**Describe the bug**

While an experiment is running on a multivariate flag, its rollout decides what identities are served. Turning the
flag off in the environment does not change that: the dashboard toggle reads off, the API reads back
`enabled: false`, and users keep getting the experiment's variant. In an incident, the obvious kill switch looks like
it worked while users keep hitting the broken variant.

**Steps to reproduce** (self-hosted open source, `flagsmith/flagsmith:latest`, Python SDK 6.6.0)

1. Multivariate flag `new_payment_flow`: control value `v1`, option `v2` (key `v2`).
2. Create and start an experiment on it with rollout 100%, `v2` at 20%.
3. `PATCH /api/v1/environments/{key}/featurestates/{id}/ {"enabled": false}`. It reads back `enabled: false`.
4. Evaluate the flag for 300 new identities (`get_identity_flags(...)`): **64 are served `v2`, and every one shows
   the flag enabled.**
5. `PATCH /api/v1/environments/{key}/experiments/{id}/rollout/` with the whole rollout and `v2` at 0%:
   **300 of 300 on `v1`.** This is the only stop that worked.

Pausing doesn't stop it either; that part is reported in #9186.

**Expected behaviour**

At least one of:
- the environment flag being off stops the experiment's variants (a kill switch that kills); or
- when a flag with a running experiment is turned off, the dashboard and API warn that users will keep getting the
  experiment's variants, and point to the rollout as the way to stop them.

**Also seen**

- `PATCH …/experiments/{id}/rollout/` with a partial body is a 400 (`rollout_percentage` and `feature_state_value`
  are required), so the only stop that works needs the full rollout in the request.

**Context**

Found while building an on-call agent on Flagsmith that turns off a guilty variant after a person approves. It now
checks every fix by evaluating the flag for a sample of identities instead of trusting the toggle, and runs an audit
comparing each flag's configuration with what identities are actually served.

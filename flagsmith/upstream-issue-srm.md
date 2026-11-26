# Draft issue for github.com/Flagsmith/flagsmith (not posted: already filed)

**Already reported:** [Flagsmith/flagsmith#9128](https://github.com/Flagsmith/flagsmith/issues/9128) (26 Nov 2026), with a
parked fix in [#8798](https://github.com/Flagsmith/flagsmith/pull/8798). Don't file this again. If anything, the
"Why it matters" numbers below could go in a comment on #9128.

**Title:** Experiment results never include a sample ratio check when the split is set on the experiment's rollout

**Describe the bug**

Experiment results carry `srm_p_value`, the sample ratio mismatch check that tells you the split is broken and the
results can't be trusted. For experiments whose split is set on the experiment's own rollout, it is always `null`, so
a broken split is never flagged.

`_expected_variant_shares` reads the split from the environment's default feature state (its multivariate
allocations), not from the experiment's rollout; a TODO in the code says as much ("read the split from the
percentage-split segment override feature state once that's implemented"). When the environment default has no
multivariate allocations, the expected shares are empty and `build_results_summary` skips the check.

**Steps to reproduce** (self-hosted open source, `flagsmith/flagsmith:latest` 2.293.0, 2026-11-26)

1. Multivariate flag `new_payment_flow`: control value `v1`, option `v2` (key `v2`), no allocation in the environment.
2. Create and start an experiment on it with its rollout at 100%, `v2` at 5%, and a lower-is-better metric.
3. Send traffic, then `POST …/experiments/{id}/results/refresh/` and `GET …/experiments/{id}/results/`.
4. `results.payload.srm_p_value` is `null`, with thousands of identities in both variants. We saw this on every one of the
   40 experiments we checked, including one with 391 identities in `v2` and 8,188 in control.

**Why it matters**

A variant whose failing users crash before their exposure is recorded loses exactly the users who would show the
bug, so the variant looks healthy. The sample ratio check is the guard for that, and it is silently off. In a
simulation (Flagsmith's own `stats.py`, a 5 to 50% variant failing 10 or 40 times the base rate, 90% of its failing
users never exposed, read 10 minutes in), the experiment cleared the buggy variant 45.9% of the time; testing the
split against the experiment's rollout (same chi-squared test, p < 0.001) found the broken split 60.9% of the time.

**Expected behaviour**

`srm_p_value` computed against the experiment's own rollout split while it holds, or a clear note in the results that
it wasn't computed and why.

**Notes**

After the split changes (a ramp from 5% to 20%), the cumulative counts no longer match any one split; computing SRM
per split period, or skipping it with a note, would both be better than a silent `null`.

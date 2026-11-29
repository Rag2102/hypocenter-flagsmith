# Kill-switch issue: posted 29 Nov 2026 as [Flagsmith #9188](https://github.com/Flagsmith/flagsmith/issues/9188)

The posted version is [upstream/issue-kill-switch.md](upstream/issue-kill-switch.md): the flag-off case only. Pausing is #9186; the
completed-experiment case (#9120) was fixed in 2.295.2. The original draft follows.

**Ready to post, split in two:** the kill switch as a new issue, [upstream/issue-kill-switch.md](upstream/issue-kill-switch.md);
the stranded completed experiment as a comment on the existing
[Flagsmith/flagsmith#9120](https://github.com/Flagsmith/flagsmith/issues/9120), [upstream/comment-9120.md](upstream/comment-9120.md).

**Title:** Experiment variants keep being served after the flag is turned off, the experiment is paused, completed or deleted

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

**Worse: completing an experiment can strand its variant with no way to undo it**

7. Start another experiment with `v2` at 20%, then `POST …/experiments/{id}/complete/` while `v2` is still allocated.
8. Evaluate 300 new identities: **54 are served `v2`.** The experiment still lists `v2` at 20%. The environment flag
   says `v1`, with `v2` at 0%.
9. `PATCH …/experiments/{id}/rollout/` with `v2` at 0% → **400 "Cannot change the rollout of a completed experiment."**
10. `DELETE /api/v1/features/feature-segments/{id}/` on its `experiment-{id}-rollout` override → **409
    `system_segment_modification` "Change this one through experiment instead."**
11. `DELETE …/experiments/{id}/` → 204, but the `experiment-{id}-rollout` override is still there: **68 of 300 still on
    `v2`.**

So completing a running experiment keeps its split live forever, and neither the experiment API nor the segment API
can change it. The only way out we found was deleting the `FeatureSegment` in the Django shell. If a variant is broken,
this leaves it in front of real users.

Expected: completing an experiment either removes its rollout override, or keeps it changeable (for example, the
choice to roll out the winner or go back to control). Deleting an experiment should delete its system segment and
override.

**Also seen**
- `PATCH …/experiments/{id}/rollout/` with a partial body is a 400 (`rollout_percentage`, `feature_state_value`
  required), so the only working stop needs the full rollout.

**Context**

Found while building an on-call agent that stops a guilty variant after a person approves. It now verifies a fix by
evaluating the flag for a sample of identities rather than trusting the setting.

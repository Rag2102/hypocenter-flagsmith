Seen the same on self-hosted open source (`flagsmith/flagsmith:latest`, 2026-11-22), with what we tried to undo it,
in case it helps:

1. Multivariate flag `new_payment_flow` (control `v1`, option `v2`). Start an experiment with `v2` at 20%, then
   `POST …/experiments/{id}/complete/` while `v2` is still allocated.
2. Evaluate 300 new identities: **54 are served `v2`.** The experiment still lists `v2` at 20%; the environment flag
   says `v1`, with `v2` at 0%.
3. `PATCH …/experiments/{id}/rollout/` with `v2` at 0% → **400 "Cannot change the rollout of a completed experiment."**
4. `DELETE /api/v1/features/feature-segments/{id}/` on its `experiment-{id}-rollout` override → **409
   `system_segment_modification`, "Change this one through experiment instead."**
5. `DELETE …/experiments/{id}/` → 204, but the `experiment-{id}-rollout` override is still there: **68 of 300 still on
   `v2`.**

So neither the experiment API nor the segment API can change the split once the experiment is completed, and deleting
the experiment doesn't remove it. The only way out we found was deleting the `FeatureSegment` in the Django shell. If
the variant is broken, that leaves it in front of users.

Two things that would close it: completing an experiment either removes its rollout override or keeps it changeable
(for example the choice to roll out the winner or go back to control), and deleting an experiment deletes its system
segment and override. A workaround that works today: set every variant to 0% on the rollout **before** completing.

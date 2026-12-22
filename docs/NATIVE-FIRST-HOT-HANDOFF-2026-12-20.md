# Staging generator training on the first hot launch

December 20, 2026. Private follow-up to [advisory feedback](NATIVE-ADVISORY-FEEDBACK-2026-12-20.md). [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) remains the verified release.

## Decision

The warm generator monitor knew when a resume had executed 16 times. It wrote a rediscovery marker, discarded its observations and required another full application run to stage feedback. A single dense input followed by a sparse one could lose that training opportunity.

The [candidate](../.cache/publishcost/promote.patch) keeps actual starts and resumes separately per code identity, event and offset. Monitoring stops at the threshold for each site. Short runs never contribute counts to a later process. For a validated empty passthrough or direct layout pack without a retry deadline, the first hot run can now stage feedback at exit. The foreground and warm paths share snapshot construction, dependency handling, layout writing and worker handoff in `recompyler._run_feedback`. The new module is listed for freezing. All imports needed for the watch are bound before application execution.

The monitor first creates the ordinary generation-specific rediscovery marker. It then checks the source, generation, main module, observed roots, layout and absolute dependencies. A validated layout is copied byte for byte to a fresh generation and stamped there. Other cold watches travel through the existing advisory record. Missing or ambiguous roots, a changed source or dependency, a busy lease, competing publication or failed spawn leave the fallback available. A new worker still checks the lease and existing manifest. Trained peers, active Tier-0 monitoring, retries and legacy packs keep full rediscovery. A targeted snapshot of just the watched functions could otherwise displace other useful entries.

## Evidence

A [fresh-process probe](../.cache/publishcost/promotepair.py) exercised sizes 3, 3 and 128 on a fixed script. The parent required 128 a second time to obtain a task. Both versions matched stock and bundled output. In both the factory and reduction probes the new snapshot contained only the hot resume at offset 112. The actual worker admission and generator eligibility checks accepted both snapshots. The reduction kept all 35 layout hits through that launch. The parent collected additional jump and peer observations on the extra discovery run. The changed task contents need validation with the real emitter.

| Script and version | First small, ms | Repeat small, ms | First dense, ms | Additional dense run to stage, ms | Feedback bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Factory parent](../.cache/publishcost/promotepair-factory-stack-665912.log) | 84.834 | 39.694 | 40.600 | 87.061 | 2,026 |
| [Factory candidate](../.cache/publishcost/promotepair-factory-stack-664056.log) | 90.042 | 65.634 | 58.152 | Already staged | 1,854 |
| [Reduction parent](../.cache/publishcost/promotepair-layout-stack-665912.log) | 87.389 | 57.865 | 41.043 | 76.220 | 2,267 |
| [Reduction candidate](../.cache/publishcost/promotepair-layout-stack-664056.log) | 92.165 | 60.187 | 49.213 | Already staged | 1,900 |

Both candidate small repeats and first dense runs took longer in this source overlay. A [separate bytecode-only overlay](../.cache/publishcost/promotebytes.py) precompiled the changed Python modules in private probe directories. Factory repeats took [22.200](../.cache/publishcost/promotebytes-factory-stack-665912.log) and [30.512](../.cache/publishcost/promotebytes-factory-stack-664056.log) ms for parent and candidate. Reduction repeats took [44.364](../.cache/publishcost/promotebytes-layout-stack-665912.log) and [32.785](../.cache/publishcost/promotebytes-layout-stack-664056.log) ms respectively. The candidate staged on the first dense launch in each case. Stock and bundled controls in these sequences ranged from 16.7 to 38.8 ms. These are single observations during gaming, with no basis for an end-to-end speedup claim. Earlier availability of a task saves a discovery cycle only when later native use repays its cost.

A [publication check](../.cache/publishcost/promotionpublish.py) copied the new reduction task to a disposable generation and ran the scheduler with simulated compiler results. [Both results](../.cache/publishcost/promotionpublish.log) kept the 144 layout bytes. On decline the layout remained required. On success it was optional beside the simulated main module. The frozen module list included the shared helper once.

## Limits and checkpoint

The overlay used the existing bundled runtime with JIT off, private caches, one idle-priority core and a proxy intercepting detached launches. Staged feedback and simulated typed publication do not demonstrate actual typed completions, overlapping drain or residency. The additional warm imports and per-site counting may hurt scripts that stay sparse. Measure that cost with the frozen build before adoption.

[Manifest](../.cache/publishcost/promote.json) parent advisory.patch. SHA-256 of promote.patch is `1f82b9f8e5e2c83184b4f1bad2d356b92e4047c48d1abcbcf7f5e77e81c3147b`. [Disposable replay](../.cache/publishcost/promotestack.py) verified seventeen patches, 37 final hashes and Python syntax in stack-664056. [107 focused checks passed and six skipped](../.cache/publishcost/promote-stack-664056-tests.log). Coverage includes start-only heat, multiple watched generators, disabled background work, failed spawn, removed roots, stale layout and dependency stamps, source edits and generation replacement.

After gaming limits lift, reconcile claims and hashes, keep Whole 46 with review, and verify dictionary indexing first. Build matching identities serially. Confirm the frozen helper is present, run real late promotion and CLI, tuning and lease checks, then measure both fixed-length sequences and time to native availability. Include alternating inputs, sustained sparse runs and mixed typed peers. Track actual worker starts, drain, completions and residency separately.

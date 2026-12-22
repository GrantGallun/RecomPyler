# Active Tier-0 generator discovery, December 20

**Decision.** Keep the [patch](../.cache/publishcost/tierwatch.patch) isolated for verification with a matching frozen executable. The [previous monitor change](NATIVE-SHARED-WARM-MONITOR-2026-12-20.md) covered direct layout restoration. When a generation requested active Tier-0 monitoring, it still used one slot for training and a second for the generator watch. Either slot occupied by another client could hide a hot generator indefinitely. [Seven parent failures](../.cache/publishcost/tierwatch-red.log) include missed starts and resumes, plus two checks of slot usage when both were free.

## Change

One tool owns both callbacks on the active route. All three warm routes share generator selection, collision checks, per-site counting and generation-specific markers. A local start or resume stays active when Tier-0 stops global observation to deliver native code or the script returns. A Tier-0 site retired by foreground screening can still reach the generator threshold without restarting the retired sampling work. Re-enabling CALL probes preserves both generator events.

The active route retains full rediscovery. One hot site creates a marker for the validated generation. The next launch captures the peer and generator together. Only the existing empty direct and passthrough routes can stage a targeted job immediately. A disabled background option or two occupied slots leave the generation untouched.

## Process evidence

The [primary script](../.cache/publishcost/tierwatchcase.py) and [filtered variant](../.cache/publishcost/tierholdcase.py) used the TrainReach interpreter with precompiled private overlays, JIT off and recipe caching disabled. The first run published a monitor generation with one watch through the ordinary foreground path. No manifest edits were needed in these probes. External clients claimed the indicated tool on subsequent launches. The sequence used sizes 3, 3, 128 and 128. Each process matched stock and bundled output. Times are individual wall-clock samples in milliseconds.

| Case | First small | Repeat small | First dense | Second dense | Second dense result |
| --- | ---: | ---: | ---: | ---: | --- |
| [Parent, slot 3 held](../.cache/publishcost/tierwatch-stack-665832-layout-3.log) | 34.762 | 29.865 | 29.916 | 44.362 | Still Tier-0, no marker |
| [Candidate, slot 3 held](../.cache/publishcost/tierwatch-stack-664160-layout-3.log) | 56.772 | 48.349 | 46.925 | 44.025 | Staged, resume 112 |
| [Parent, slots free](../.cache/publishcost/tierwatch-stack-665832-layout-free.log) | 54.125 | 52.745 | 46.613 | 41.999 | Staged, resume 112 |
| [Candidate, slots free](../.cache/publishcost/tierwatch-stack-664160-layout-free.log) | 53.948 | 55.249 | 50.446 | 49.983 | Staged, resume 112 |
| [Filtered parent, slot 4 held](../.cache/publishcost/tierhold-stack-665832-layout-4.log) | 51.735 | 42.866 | 48.004 | 44.312 | Still Tier-0, no marker |
| [Filtered candidate, slot 4 held](../.cache/publishcost/tierhold-stack-664160-layout-4.log) | 48.440 | 45.511 | 50.935 | 45.109 | Staged, resume 158 |

The primary case retained 19 stencil hits on each launch. The variant used a different expression, filter and peer count and retained 21. Each staged task contained multiple entries. A [separate check](../.cache/publishcost/tierentrycheck.py) removed every peer and tested the watched resume by itself. [All three candidate observations](../.cache/publishcost/tierentrycheck.log) qualified for entry and worker admission. Jump-only controls failed admission.

All three candidate small-repeat observations were slower. The runs used one idle-priority core during gaming and stock controls varied from about 16 to 345 ms. This evidence supports a coverage fix only. The probe intercepted compiler requests. It cannot demonstrate actual typed emission, native generator completions, worker drain or residency.

## Checkpoint

[Manifest](../.cache/publishcost/tierwatch.json) follows jointwatch.patch. SHA-256 of tierwatch.patch is `01ebc661bde5b4f2b18f8c714b53def7325cde2f1bcc6743f98dbcdfabf46f49`. [Replay](../.cache/publishcost/tierwatchstack.py) checked 20 patches, 40 file hashes and Python syntax in stack-664160. The [focused suite](../.cache/publishcost/watchsetuptests.py) recorded [127 passes and six skips](../.cache/publishcost/tierwatch-stack-664160-tests.log). New cases include work after module return, both slot orders, two occupied tools, independent start and resume thresholds, higher-order call rearming and disabled background work.

Measure the callback and counter cost on sparse, dense and unwatched programs with a matched frozen baseline. Compare the first useful native completion after input growth. Retain foreground screening and the full peer snapshot. Check for duplicate event accounting before considering a shared counter for both consumers.

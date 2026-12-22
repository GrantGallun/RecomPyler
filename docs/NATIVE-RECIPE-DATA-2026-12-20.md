# Sharing serialized stencil data

December 20, 2026. Private experiment after [grouped publication](NATIVE-GROUPED-RECIPES-2026-12-20.md). TrainReach remains the verified release.

## Motivation and implementation

The grouped store removed repeated protection calls but placed two versions of many recipes in the same file. Every alias lookup still reads the file to detect replacement. In seven small scripts all 16 local recipes matched a shared version byte for byte after using the same encoding.

The candidate gives each local entry a separate script-layout key and encodes its row as a single layout using the same format as the shared cache. The encoder also enforces the existing 240 KiB version limit for provisional range records. During publication only identical byte strings share storage in the outer marshal stream. The full logical entry sizes still count toward the 512 KiB and 16-entry group limits. The pool lasts for one group. No version is selected by Python equality of decoded numeric operands.

Each loader still reads the current path, checks the protected record and looks up the expected key. Earlier grouped and individual script entries have their own read paths. Both lookup modes can now use the immutable decoded-layout cache. Installation still validates live bindings and creates a fresh observation buffer. The shared record writer also serves typed profiles and object records. Those consumers need integrated validation before a release.

## Volume and execution

The [parent trace](../.cache/publishcost/dedup/stack-gl39hbk8-trace.json) and [candidate trace](../.cache/publishcost/dedup/stack-49xujukq-trace.json) measured serialized group payload before protection and bytes returned by file reads. These figures describe application I/O. They do not measure physical disk transfers.

| Program | Payload before / after | Repeat bytes before / after | Repeat paths |
| --- | ---: | ---: | ---: |
| One list function | 1,162 / 663 | 1,414 / 918 | 1 |
| Four list functions | 4,843 / 2,721 | 20,376 / 11,928 | 4 |
| Eight list functions | 9,751 / 5,465 | 80,048 / 45,744 | 8 |
| Word counts | 961 / 558 | 1,222 / 806 | 1 |
| Method | 1,469 / 830 | 1,718 / 1,078 | 1 |
| Private list helper | 1,558 / 873 | 1,814 / 1,126 | 1 |
| Deferred range | 799 / 796 | 1,046 / 1,046 | 1 |
| **Total** | **20,543 / 11,906** | **107,638 / 62,646** | **17** |

The total payload fell 42.0% and repeat read volume fell 41.8%. Each build used seven protected writes and seven repeat opens. All 14 launches per build matched stock output, with identical runtime counters apart from timing. The single deferred entry had no duplicate layout.

## Correctness checks

* The [parent](../.cache/publishcost/dedup/red.log) failed two structural reference-sharing tests. [47 focused checks](../.cache/publishcost/dedup/test-stack-49xujukq.log) passed on the candidate. They cover version order, independent observations, fallback storage, original group reads, logical size limits and distinct encodings for signed zero, bool, integer and float operands.
* [Twelve recovery launches](../.cache/publishcost/dedup/recovery.json) included both old formats with the shared path removed. Truncation and a record from a different script forced misses and repair. Removing a local entry left shared lookup available.
* [24 launches across both versions](../.cache/publishcost/dedup/guards.json) matched stock output and retained the same runtime counters. The cases change descriptor precedence, replace an operator helper, shadow builtins and feed float and wide integer values to existing layouts. Replacing a field with a property produced the new result with zero native hits despite a restored stencil.

## Whole-process smoke checks

Milliseconds per launch, first / repeat with the same private cache. [Two alternating orders](../.cache/publishcost/dedup/pairs.json) per overlay and one direct observation per position for each Python control. The [bundled runner harness](../.cache/publishcost/dedup/inside.py) includes statistics and private bytecode overlays. Timer and compiler requests were intercepted. The checks used idle priority and one core while gaming.

| Program | Stock Python | Bundled Python | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| One list function | 131.73 / 29.58 | 29.50 / 46.40 | 64.59 / 56.55 | 61.00 / 59.48 |
| Mixed functions | 31.63 / 59.36 | 41.45 / 27.17 | 60.34 / 65.29 | 60.81 / 65.80 |
| Eight list functions | 28.38 / 28.96 | 45.02 / 27.74 | 67.43 / 68.60 | 65.95 / 54.18 |

The eight-function repeat interval inside the runner moved from 10.40 to 9.96 ms. The larger whole-process difference is sensitive to scheduling. One-function repeat and both mixed positions regressed. Direct Python won all repeat comparisons. These observations do not support a release speed claim, worker completion or standalone residency.

## Replay and next checks

[dedup.patch](../.cache/publishcost/dedup.patch) SHA-256 `544761fcda78d0f04f54fcc23993a993371b8612e934f03cc24543979372682d` follows group.patch, stack-gl39hbk8. [File manifest](../.cache/publishcost/dedup.json) and [replay script](../.cache/publishcost/dedupstack.py) cover the training writer, stencil cache and grouped stencil tests. [37 patches and 61 paths](../.cache/publishcost/dedup/replay.log) matched in stack-49xujukq. Cache artifacts remain local.

Use the replay name with [tests.py](../.cache/publishcost/dedup/tests.py), [trace.py](../.cache/publishcost/dedup/trace.py), [recovery.py](../.cache/publishcost/dedup/recovery.py), [guards.py](../.cache/publishcost/dedup/guards.py) and [pairs.py](../.cache/publishcost/dedup/pairs.py) serially. Retain the previous two stacks for format tests.

Recheck the shared claims and source hashes. Verify the corrected dictionary operations first when resource limits lift. Run real typed profile and object publication and reuse, launcher recovery and promotion, cross-process script and dependency changes, cold and repeat process comparisons and separate worker drain measurements. A remaining cost is serializing the same single layout at installation and at exit. Measure this before changing record lifetimes or capturing additional state.

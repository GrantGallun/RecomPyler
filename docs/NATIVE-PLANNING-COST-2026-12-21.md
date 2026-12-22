# Plan73 · Sharing analysis across native lowering attempts

December 21, 2026 · Windows x64 · reference [Sequence72](NATIVE-SEQUENCES-2026-12-21.md)

The new [portable ZIP](../.cache/plan73/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `872198059b68ff8ac5b95940e6b91068a6f90e08a13870bb582b476b50802e99`. The target is the time before the first native execution. A populated cache already skips this planning work.

## Diagnosis and implementation

The [initial diagnostic](../.cache/plan73/base.log) used an already-running interpreter and timed the direct planner without profiling hooks. DeltaBlue took 38.68 ms and an independent nested simulation took 14.80 ms. A separate instrumented run identified repeated tree walks, conflict construction and scanning every conflicting virtual value to choose a physical slot. It counted 71,826 entries into the bit iterator on DeltaBlue, including generator resumes. These are Python profiler events, not hardware instruction counts.

The [breadth-first walk](../src/recompyler/_native_tree.py) now enqueues children directly in field order. It reads fields after yielding each parent, preserving edits made by transforms. It skips unset optional fields and non-node list entries. The [record analysis](../src/recompyler/_native_records.py) inventories assigned fields, global writes, removals, callees, assignment order and possible integer shadowing on a single walk. [Graph lowering](../src/recompyler/_native_graphs.py) uses that inventory across direct, tagged, nested and outlined attempts. The [dispatcher](../tools/_native_run.py) lets a later record attempt reuse these syntax facts only if that attempt was already eligible. Mutable layouts, code buffers and provisional field kinds remain private. A subsequent plan builds a new inventory even for the same tree.

The [shared allocator](../src/recompyler/_native_nested.py) still computes live values across calls and constructs symmetric interference sets. It skips empty conflict pairs and uses a bit mask per physical slot for its occupants. A location is free for the next value exactly when the occupant mask and that value's conflict mask have an empty intersection. Fixed locations stay unavailable. Degree order, move preferences and first-fit tie breaks are unchanged. The [tests](../tests/test_native_planning_cost.py) compare assignments against independent set operations, exercise exhaustion, edit a yielded tree and verify that a failed lowering cannot contaminate a retry.

## Whole-process measurements

[Eight rotating orders](../.cache/plan73/timing.json) per program, fresh and populated cache foreground medians in milliseconds. The release columns use `run --native`. The penultimate column includes descendant drain for both processes. Wins count strictly faster foreground launches against Sequence72 out of eight per phase.

| Input | Stock | Bundled | Sequence72 | Plan73 | Pair with drain, old → new | Fresh / repeat wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| DeltaBlue | 26.44 / 25.86 | 25.29 / 25.22 | 62.30 / 7.18 | 50.22 / 7.21 | 69.78 → 57.48 | 8 / 4 |
| Richards | 38.56 / 38.24 | 37.64 / 37.65 | 31.54 / 7.25 | 30.21 / 7.28 | 38.89 → 37.61 | 8 / 4 |
| Barnes-Hut | 34.88 / 34.81 | 33.68 / 33.33 | 43.67 / 13.48 | 42.17 / 13.49 | 57.25 → 55.74 | 8 / 3 |
| ref_sparse | 16.54 / 16.14 | 14.56 / 14.45 | 25.80 / 4.29 | 24.98 / 4.24 | 30.29 → 29.27 | 8 / 5 |
| ref_fallback | 14.61 / 14.30 | 12.87 / 12.78 | 22.19 / 4.22 | 22.20 / 4.18 | 26.50 → 26.48 | 5 / 5 |
| escaping_windows | 16.56 / 16.26 | 14.76 / 14.54 | 22.39 / 5.69 | 22.10 / 5.52 | 28.13 → 27.65 | 7 / 6 |
| 10_ray_oop | 21.12 / 20.74 | 19.42 / 19.11 | 23.43 / 4.58 | 22.87 / 4.58 | 28.10 → 27.55 | 8 / 5 |
| Widgets | 54.11 / 53.79 | 45.81 / 45.63 | 36.60 / 7.04 | 35.09 / 7.06 | 43.89 → 42.26 | 8 / 3 |
| Meteor | 79.76 / 79.78 | 79.03 / 78.87 | 43.07 / 15.76 | 40.72 / 15.73 | 58.77 → 56.86 | 8 / 4 |
| Independent simulation | 61.87 / 61.05 | 61.37 / 61.51 | 36.32 / 6.77 | 31.32 / 6.87 | 43.16 → 38.20 | 8 / 4 |
| Short simulation | 15.22 / 14.56 | 13.24 / 12.99 | 35.15 / 5.56 | 31.07 / 5.53 | 40.76 → 36.74 | 8 / 4 |
| Ordered strings | 14.86 / 14.46 | 12.76 / 12.62 | 20.25 / 5.14 | 19.89 / 5.20 | 25.53 → 25.21 | 8 / 3 |
| Scalar control | 14.00 / 13.72 | 12.22 / 12.02 | 17.05 / 4.20 | 17.07 / 4.20 | 21.25 → 21.46 | 4 / 4 |

Ten of the thirteen programs won all eight fresh comparisons. Cached results were mixed. [Four additional post-integration orders](../.cache/plan73/post.json) confirmed first-launch improvements on DeltaBlue (62.42 to 49.52 ms), the simulation (36.14 to 32.13 ms) and its short form (35.45 to 30.45 ms). Their cached medians increased by 0.16, 0.19 and 0.16 ms. Stock still wins DeltaBlue and the short simulation on first launch. The [worker comparison](../.cache/plan73/post.log) put DeltaBlue's child request at 76.89 to 64.77 ms, second request at 4.62 to 4.57 ms and steady reuse at 2.52 to 2.48 ms. Each request reruns the application.

[Timed scopes](../.cache/plan73/split.json) in six alternating pairs of bundled Python processes show where the first-launch savings came from. Each process imported the modules, planned once and then measured three more plans per input. Timers are nested. Do not sum these columns.

| Input | Full direct plan, ms | Graph lowering, ms | Slot assignment, ms | Liveness within assignment, ms |
| --- | ---: | ---: | ---: | ---: |
| DeltaBlue | 38.99 → 26.23 | 33.61 → 21.58 | 15.22 → 8.40 | 9.79 → 7.60 |
| Simulation | 15.15 → 10.56 | 12.39 → 8.32 | 4.93 → 2.61 | 2.90 → 2.30 |
| Short simulation | 13.80 → 9.48 | 11.58 → 7.43 | 4.25 → 2.42 | 2.62 → 2.13 |

The diagnostic imports changed from 3.26 to 3.29 ms for the planner and 5.09 to 5.08 ms for the graph modules. This uses packaged Python modules separately from the frozen launcher. It provides no evidence of a faster interpreter startup.

## Coverage and limits

The [integrated launch comparison](../.cache/plan73/both.py) used all 159 pinned files, two opposite release orders and fresh and populated caches, with statistics enabled on both sides. Each [pair](../.cache/plan73/reach.json) checked source and output hashes, the native-cold and native-run modes and identical instruction counts. All 1,272 launches passed. [Total foreground times](../.cache/plan73/both.log) across the two rounds changed from 8,409.06 to 8,363.43 ms fresh, a 0.54% saving, and from 2,499.19 to 2,508.27 ms on repeat, a 0.36% increase. Drain changed from 19.56 to 19.89 ms. This is primarily a planning improvement for programs with substantial analysis, with no demonstrated repeat improvement.

The [direct recipe comparison](../.cache/plan73/payloads.json) matched all 150 payload digests and nine declines. The direct API lacks some inputs used by environment-dependent planning. The [independent comparisons](../.cache/plan73/positive.json) matched stock output on 280 variants, both fresh and cached with the isolated launcher. [Six shadow checks](../.cache/plan73/shadow.json) and [programs without reference data](../.cache/plan73/oracle.log) still passed. A newly generated fourteen-level call chain declined on both [Sequence72](../.cache/plan73/limit-base.log) and [Plan73](../.cache/plan73/limit-stage.log). The regression case verifies Python replay at that depth and native execution at twelve and thirteen.

## Release and integration

The [worker audit](../.cache/plan73/audit.log) matched all 477 outputs. All 159 applications still use a child, then a native execution, then a resident image. The 168 function records were unchanged. All 114 checks passed and [37 opcode cases](../.cache/plan73/opcodes.json) retained reuse. The [source and archive checks](../.cache/plan73/verify.log) matched 2,305 extracted files and [the member comparison](../.cache/plan73/members.log) found no added or missing members.

The [staged](../.cache/plan73/stage.log) and [shared](../.cache/plan73/shared.log) runs each passed 1,372 selected tests. The [patch](../.cache/plan73/planner.patch) has SHA-256 `6323ca5ab1b5365ad1174816225a83b82fc6e501ab07f28ff2da5580df43c890`. Integration saved the previous five source files in [previous.zip](../.cache/plan73/previous.zip), verified all 316 release inputs plus the new test and rechecked the [launcher ABI](../.cache/plan73/shared-identity.log). The existing Frame69 generated files in the checkout remain unchanged.

## Ordinary launch costs

[Four pairs per build](../.cache/plan73/ordinary.json) exercised ordinary invocation without the native flag. The same inputs still spent substantial time compiling in the background.

| Program | Sequence72 foreground, ms | Plan73 foreground, ms | Both process trees, ms, old → new |
| --- | ---: | ---: | ---: |
| DeltaBlue | 41.81 / 29.09 | 41.71 / 29.60 | 2839.23 → 2825.89 |
| Short simulation | 21.32 / 19.07 | 21.22 / 20.22 | 1691.48 → 1692.40 |
| Simulation | 71.54 / 122.97 | 70.97 / 121.95 | 2094.28 → 2078.79 |
| Scalar control | 14.34 / 13.77 | 13.98 / 13.58 | 28.23 → 27.58 |

The two releases have similar ordinary costs. The simulation takes about twice as long on the ordinary repeat as on stock Python. The short simulation pays for more than a second of background work, even though ordinary foreground execution takes about 20 ms.

In a [separate diagnostic](../.cache/plan73/training.json) each configuration used one fresh launch, five timed repeats and a separate statistics launch. The simulation repeat median was 61.93 ms stock, 61.72 ms bundled, 117.31 ms ordinary, 118.95 ms with `--no-jit` and 6.81 ms explicit native. Both ordinary variants trained a 244,276-byte module set. Their 16 reported warm entry counters agreed. In the instrumented repeat, thirteen successive stages each had 32,009 attempts and zero deoptimizations. Stage zero retired after 40 deoptimizations in 80 attempts. These are entry counts, not proof of profitable native work. The ordinary path's measured delivery and mapping each cost less than a millisecond. The earlier [38 historical failures](../.cache/plan73/historical.log) reran with 27 passes and the same 11 failures as Sequence72.

## Next experiment

Measure the cost of the warm function chain independently from training and cache delivery. Use a controlled set of warm entries on the same input. Compare untrained Python, callee-only, caller-only and full delivery. Vary call depth, data, mutable state and later large inputs. A high hit count alone does not establish savings. Require evidence before changing admission or suppressing a later promotion. Separate native work from interpreter callbacks, deoptimizations and background compilation. Keep the full 159 as a regression check.

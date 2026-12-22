# Frame75 · Sharing verified bytecode graphs across planning

December 21, 2026 · Windows x64 · [Chain74 reference](NATIVE-ENTRY-PATHS-2026-12-21.md)

## Why this was worth doing

The seven-iteration simulation installed one method wrapper after [Chain74](NATIVE-ENTRY-PATHS-2026-12-21.md). Background work still took about 360 ms. [Emission timing](../.cache/frame75/baseline.log) accounted for only 50 ms. A [shorter optimization pipeline](../.cache/frame75/probe.log) reduced that to 38 ms at the cost of 1,480 more object bytes. That experiment was discarded. A [profile of the original compiler](../.cache/frame75/comp.log) found 227 graph builds and verifications across 13 root solves. Reconsidering an inline call during type inference rebuilt the same callee, sometimes repeatedly at several levels.

## Change

The [builder](../src/recompyler/ir/builder.py) lifts original, non-adaptive bytecode into a verified control-flow graph. [Typed plans](../src/recompyler/ir/typed.py) now reuse this result when the function and its current code object both match by identity. A graph enters the table only after a successful build. A different function sharing a code object gets its own graph. Even an equal replacement code object triggers a rebuild. An explicitly supplied nested graph bypasses the table.

A direct plan shares graphs with its callee plans. For training, [the publication's existing object collection](../src/recompyler/ir/typed_cache.py) holds one table across roots. No graph is serialized or reused by another publication. All three inline planning sites use the same callee constructor. Each solve still has its own call chain, value kinds and unsupported operations. Feedback selection, promotion, cache validation, reference operations and LLVM settings are unchanged.

[Five tests](../tests/test_ir_graph_reuse.py) cover independent state, distinct owners, equal replacement code, nested graph isolation, build errors, and a callee used by two roots over two publications. An initial candidate changed the arguments passed to the direct planning hook and failed the existing code replacement test. The final build restores that calling convention and passes the original test without changes.

## Compiler evidence

[Replay driver](../.cache/frame75r/compare.py) and [comparison](../.cache/frame75r/proof.py) for the same nine captured feedback snapshots. The number of type solves stayed fixed in every row. All 72 emission attempts matched, including 61 emitted objects totaling 1,174,184 bytes. The LLVM source and raw object hashes matched for every emitted body. Emission does not imply installation or a completed native call.

| Input | Chain74 builds | Frame75 builds |
| --- | ---: | ---: |
| Barnes–Hut | 61 | 14 |
| DeltaBlue | 380 | 54 |
| Three-arm callback | 18 | 3 |
| Long alternative | 124 | 9 |
| Meteor | 9 | 6 |
| FFT | 5 | 5 |
| Simulation | 276 | 17 |
| Seven iterations | 227 | 14 |
| Widgets | 7 | 4 |
| **Total** | **1,107** | **126** |

[Separate compiler processes](../.cache/frame75r/memory.json) in both orders, mean of two per release. Snapshot compilation includes compiler imports after reading the input. Peak working set covers the process up to publication. This small sample estimates the possible retention cost without establishing a bound.

| Input | Compilation ms, prior → new | Peak MiB, prior → new |
| --- | ---: | ---: |
| Seven iterations | 247.22 → 180.76 | 56.95 → 57.73 |
| Simulation | 360.09 → 265.99 | 59.73 → 60.16 |
| DeltaBlue | 2,344.67 → 2,309.13 | 128.19 → 134.99 |
| Barnes–Hut | 1,837.04 → 1,841.13 | 132.84 → 127.96 |

When performance is dominated by LLVM, reducing graph construction can have little effect. Graphs also remain live longer during compilation. DeltaBlue showed the largest increase in this sample.

## Ordinary application launches

[Sixteen programs](../.cache/frame75r/times.json) each ran in a fresh cache followed by eight rotating repeat orders and a separate instrumented probe. All results matched stock Python. All 88 entry records, including program counters, attempts, deoptimizations and retirements, matched Chain74. Example foreground times in milliseconds, fresh / median repeat. Each fresh cell here is a single observation.

| Program | Stock | Bundled | Chain74 | Frame75 |
| --- | ---: | ---: | ---: | ---: |
| Seven iterations | 16.94 / 14.49 | 16.06 / 12.92 | 22.19 / 14.50 | 22.06 / 14.24 |
| Simulation | 63.07 / 61.18 | 65.89 / 61.30 | 76.34 / 63.60 | 71.35 / 62.93 |
| Longer alternative | 27.45 / 25.86 | 27.98 / 24.55 | 32.69 / 35.75 | 32.56 / 35.82 |
| Two callers with a shared callee | 25.91 / 23.63 | 26.37 / 23.18 | 32.89 / 13.87 | 32.71 / 13.78 |
| Replace code during repeat | 17.42 / 16.15 | 17.49 / 14.66 | 23.16 / 16.21 | 24.59 / 15.85 |
| DeltaBlue | 27.78 / 26.04 | 28.35 / 24.91 | 42.35 / 25.54 | 42.91 / 25.40 |
| Barnes–Hut | 36.88 / 34.37 | 37.30 / 33.20 | 45.46 / 35.06 | 44.79 / 34.89 |
| FFT | 68.00 / 65.90 | 67.07 / 63.97 | 38.56 / 27.72 | 38.56 / 27.70 |

[Shared arithmetic](../.cache/frame75r/diamond.py) exercises repeated targets across different callers. [Code replacement](../.cache/frame75r/rebind.py) raises and catches exceptions during the changed phase, then restores the target. [Independent controls](../.cache/frame75r/semantics.py) cover method replacement, mutation before failure and a loop changing from zero to 90,000 trips. The larger loop kept its trained start and backedge.

## Paired checks after integration

[Four alternating pairs per input](../.cache/frame75r/post.json) used one fresh process and three populated launches per release. Every process waited for descendants before the next launch. All hashes matched stock including each input change. The separate statistics probes matched between releases. Medians in ms, Chain74 → Frame75. Total includes foreground time plus drain on all four launches. The last column counts pairs with shorter fresh drain.

| Input | Fresh foreground | Fresh drain | Repeat foreground | Total | Drain wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| Seven iterations | 21.77 → 20.98 | 357 → 264 | 14.58 → 14.52 | 422 → 329 | 4/4 |
| Simulation | 71.56 → 70.56 | 472 → 362 | 63.71 → 63.66 | 737 → 627 | 4/4 |
| Four callers | 33.82 → 34.00 | 373 → 341 | 27.30 → 27.00 | 492 → 459 | 4/4 |
| Longer alternative | 32.98 → 32.29 | 913 → 880 | 37.15 → 36.05 | 1,059 → 1,025 | 4/4 |
| Two callers, same callee | 32.60 → 32.47 | 483 → 484 | 13.94 → 14.01 | 561 → 562 | 2/4 |
| Code replacement | 22.92 → 23.20 | 412 → 407 | 16.34 → 16.69 | 489 → 483 | 3/4 |
| DeltaBlue | 42.16 → 41.38 | 2,576 → 2,518 | 25.52 → 26.14 | 2,698 → 2,640 | 4/4 |
| Barnes–Hut | 44.62 → 44.96 | 2,017 → 1,991 | 35.13 → 35.18 | 2,175 → 2,145 | 4/4 |
| FFT | 37.10 → 37.55 | 874 → 885 | 27.96 → 27.98 | 1,000 → 1,010 | 2/4 |
| Seven then 13,000 | 20.06 → 20.88 | 296 → 247 | 36.34 → 35.99 | 427 → 377 | 4/4 |

[Summed across the 40 paired runs](../.cache/frame75r/results.log), fresh foreground moved from 1,437.52 to 1,434.60 ms and the 120 repeat launches from 3,695.57 to 3,693.33 ms. Neither supports a general foreground speedup. Fresh drain improved in 35 of 40 comparisons and fell from 35.136 to 33.570 seconds. The four-launch totals fell from 40.273 to 38.702 seconds, a 3.90% reduction. This is a selected panel, with the largest savings on programs that repeatedly considered the same callees.

[Explicit native launches](../.cache/frame75r/explicit.log) used four rotating orders and a separate worker comparison. The simulation moved from 31.40 / 6.77 to 31.41 / 6.82 ms fresh / repeat. DeltaBlue moved from 50.81 / 7.29 to 49.73 / 7.32. The four repeat medians were slightly slower. No explicit native speedup is claimed.

## Integration and release

[Frame75 archive](../.cache/frame75r/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `7a729da2de72dc25b6d382913a0de5a4288ed7cb44fce83322e0f6870683a3fa`. Use the corrected `.cache/frame75r` build. The earlier `.cache/frame75` is retained for diagnosis only. The [patch](../.cache/frame75r/frame.patch) SHA-256 is `264931734f751a5a315c644c78d769adaa8feed8045f15bc57f194e2e3b1a9be`. Two implementation files, the new test, two generated adapters and a compiler stamp were integrated. The prior files are backed up in `previous.zip` and `previous-adapter.zip` beside the patch.

- The [serial release audit](../.cache/frame75r/audit.log) matched all 477 outputs, unchanged histories for 159 applications, unchanged records for 168 functions and 114 checks. Each worker history starts with a child, then a native execution, then a resident image. [All 37 opcode cases](../.cache/frame75r/opcodes.json) kept reuse.
- [Planner comparisons](../.cache/frame75r/payloads.json) preserved the 159 results including declines. [280 independent programs](../.cache/frame75r/positive.log) matched stock on fresh and isolated repeat launches. Six standalone dependency checks, an independent permutation oracle and two inverted assertions passed.
- [Archive verification](../.cache/frame75r/verify.log) matched 2,305 members. [Member comparison](../.cache/frame75r/members.log) showed changes to the two compiler sources and bytecode, rebuilt launcher and extension artifacts, and compiler stamp. Runtime and launcher recipe ABI stayed fixed.
- Both trees passed 1,372 launcher tests ([stage](../.cache/frame75r/stage.log), [shared](../.cache/frame75r/shared.log)), 99 backend tests ([stage](../.cache/frame75r/stage-backend.log), [shared](../.cache/frame75r/shared-backend.log)) and 32 admission tests per tree. A [separate rerun](../.cache/frame75r/historical.log) passed 27 of 38 with the same 11 failure IDs as Chain74. All 316 inputs, new test, three generated files and compiler stamp were rechecked after integration.

## Where the time remains

A [diagnostic replay](../.cache/frame75r/solve_cost.log) measured time in type solving exclusive of nested solves. The seven-iteration simulation spent 17.48 ms in inline solves, the larger simulation 25.60 ms and DeltaBlue 14.42 ms. Of 214 inline solves for seven iterations, 198 declined. Similar call-chain labels alone cannot prove an identical result across mutable feedback or globals. Even eliminating these solves entirely would leave most of the wait.

The [final compiler replay](../.cache/frame75r/new.log) attributes 1,168 ms of DeltaBlue emission to machine code generation and 342 ms to LLVM optimization. Prioritize reducing repeated generated frame code and expensive object generation. Compare identical observed sites, object size, memory and warm execution. The longer alternative still loses to stock. Separate targets that return to Python on most calls from those whose compiled work offsets their cost. Keep worker reuse as a regression check.

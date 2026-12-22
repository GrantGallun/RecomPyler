# Numeric returns and Python fallthrough

December 22, 2026 · Returns90 · [Streams89 baseline](NATIVE-STREAM-CALLS-2026-12-22.md)

[Windows release](../.cache/returns90b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `ef332d64efa71df9ff57374336164e814f0de02e6061520b6bea7d971a48be3c`. [Source state](../.cache/returns90b/source-state.json) and [patch](../.cache/returns90b/returns.patch) SHA-256 `81f865e15c632fbb28952ea852ff35518bdb15f018b3e0b91db00f2e2795ad35`. The shared working tree includes earlier uncommitted work beyond `9e14059ab316e4c38e80641c87c687e642a62602`. The accepted experiment directory ends in b.

## Finding the refusal

The [Streams89 observation](../.cache/streams89b/patterns.log) was that a final explicit integer return could enable a private pattern helper even when the Python program never used that return. The [failure trace](../.cache/returns90/before.log) identified the point where an inlined function tried to merge a numeric return with the implicit None after a match. Earlier pattern operations already handled integer and string mapping keys on this path. A separate closed-frame compiler has stricter rules. Relaxing those restrictions would have missed the actual failure.

A [second trace](../.cache/returns90/join.log) admitted the tuple and mapping cases but still stopped before a one-element list match. A single element had taken a special list representation intended for other uses. Routing a literal immediately consumed by MATCH_SEQUENCE or MATCH_MAPPING through the ordinary list constructor [resolved that refusal](../.cache/returns90/list.log).

The first build passed the pattern comparison but [three independent programs](../.cache/returns90/comparison.log) still fell back. [Changing only the position of module input setup](../.cache/returns90/holdouts.log) made all three compile. The declaration pass had rejected every match statement. After checking its capture bindings the [same six inputs](../.cache/returns90b/stage_holdouts.log) compiled in either order.

## Shared semantics

* [Return handling](../src/recompyler/_stencil_compile.py) specializes inlined numeric helpers in the standalone compiler. Ordinary integer, float, boolean and tagged numeric joins still use the existing result slots. An actual None on a mixed path terminates the attempt with the existing replay instruction. It cannot forward a previous iteration's result. If None appears first, only unresolved jumps belonging to those returns can be redirected. Uniform None helpers keep their existing behavior. Hosted compilation retains its previous restrictions.
* The fallback reruns the script before publishing a result. Python still determines the value of an actual nonmatch, an explicit bare return, a truth test or an invalid arithmetic use. The compiler never supplies an invented default. Replaying late in a long calculation can be expensive.
* The [declaration pass](../src/recompyler/_native_order.py) checks captures in MatchAs, MatchStar and MatchMapping. Their targets are strings in the AST, so an ordinary store walk misses them. Reordering is limited to a function body whose captured names do not collide with protected bindings. Driver-level matches still decline this transformation. The ordinary compiler remains responsible for the subject and all match operations.

## Correctness checks

The [132-program comparison](../.cache/returns90b/patterncheck.log) varied pattern shapes, setup, drivers and explicit defaults. Worker reuse rose from 48 to 85. All 396 responses per release matched the independent arithmetic oracle. The [changing-input check](../.cache/returns90b/recovery.log) used 112 programs with ten requests each. It compared status, stdout and the last diagnostic line against stock, including missing keys, mismatched lengths, guards, empty iterations, nested loop returns, tagged results and visible side effects.

| Release | Child requests | Native | Reused | Mismatches |
|---|---:|---:|---:|---:|
| Streams89 | 1,084 | 4 | 32 | 0 |
| Returns90 | 642 | 50 | 428 | 0 |

In 28 programs a successful reuse was followed by a child and a final successful reuse. This table counts requests. A later hit alone does not count as continuous residency. See [return and recovery tests](../tests/test_native_opcode_tail.py) and [binding tests](../tests/test_native_order.py).

## Whole-process performance

The [first four orders](../.cache/returns90b/comparison.log) used the isolated candidate. The [opposite four](../.cache/returns90b/post.log) ran after integration. Each implementation started with an independent empty cache and ran the same input a second time in a new process. The [eight sources](../.cache/returns90b/cases_return.py) include programs with early module input setup, a real nonmatch, a tiny positive case and a previously native control. Each cell shows median fresh / repeat foreground milliseconds over eight orders. Both launchers used `run --native`.

| Program | Stock | Bundled Python | Streams89 | Returns90 |
|---|---:|---:|---:|---:|
| Tuple coordinates | 73.91 / 74.03 | 70.52 / 71.41 | 92.42 / 75.14 | 29.89 / 6.72 |
| Mapping fields | 108.83 / 108.32 | 108.64 / 108.07 | 130.79 / 112.24 | 34.95 / 12.87 |
| One-element list | 78.25 / 78.60 | 73.41 / 77.19 | 91.11 / 74.68 | 32.69 / 10.24 |
| Leading None | 70.75 / 69.36 | 66.97 / 65.90 | 86.88 / 65.42 | 29.46 / 7.42 |
| Implicit None | 64.74 / 62.80 | 58.37 / 57.87 | 79.44 / 60.73 | 31.03 / 8.67 |
| Tiny positive | 19.09 / 18.61 | 16.43 / 16.03 | 28.32 / 20.24 | 27.31 / 5.57 |
| Actual None | 19.74 / 18.23 | 16.81 / 16.41 | 27.92 / 20.19 | 28.70 / 20.18 |
| Explicit numeric alternative | 72.70 / 72.04 | 69.10 / 68.65 | 30.11 / 7.89 | 30.39 / 7.70 |

Over these 64 pairs fresh and repeat foreground totals were 1,961 and 637 ms versus 4,549 and 3,521 ms on Streams89. Additional process-tree drain was 3.6 ms versus 11,379 ms. Stock took 4,106 and 4,022 ms plus 4.3 ms drain. Bundled Python took 3,876 and 3,864 ms plus 4.0 ms. All output hashes matched. Startup still dominates small runs. The actual None case paid the cost of replay on each invocation and lost to stock on both launches.

The [worker runs](../.cache/returns90b/workerbench.log) used four rotations per release, with fresh and prepopulated caches. The five larger cases used a child once with an empty cache and started natively with a populated one. Third-request medians after empty-cache startup ranged from 1.133 to 6.529 ms. The actual None case used a child for every request.

## Release checks

* [Release audit](../.cache/returns90b/audit.log) matched 477 responses on 159 applications and 168 function results. [Planner payloads and refusals](../.cache/returns90b/payloads.log) were identical for all 159. All 37 [reduced opcode cases](../.cache/returns90b/verify.log) retained reuse.
* [Full-package cold and EXE-only repeat](../.cache/returns90b/routes.log) completed all 159. [EXE-only fresh](../.cache/returns90b/empty.log) still starts 20. The suite checked [280 variants](../.cache/returns90b/positive.log), [ownership](../.cache/returns90b/ownership.log) and [dependency controls](../.cache/returns90b/shadow.log).
* [Staged tests](../.cache/returns90b/stage.log) passed 2,129 and [targeted shared checks](../.cache/returns90b/shared.log) passed 843. Backend checks passed 122 in [staging](../.cache/returns90b/stage-backend.log) and 122 after [integration](../.cache/returns90b/shared-backend.log). The [historical rerun](../.cache/returns90b/historical.log) still had the same 11 failing IDs and 27 passes as [Streams89](../.cache/streams89b/historical.log).
* The [operation matrix](../.cache/returns90b/expanded.json) kept all 191 original observations except timing. All 32 upstream scripts still reused with zero empty-cache EXE-only starts. The 64 generated cases [improved from 42 to 52 reused](../.cache/returns90b/checkmatrix.log). Fixed cases rose from 22 to 26 and variable cases from 20 to 26. All 256 answers matched stock. The ten gains came from mapping and sequence patterns under direct calls, explicit loops and inline generators.

The [159-program process comparison](../.cache/returns90b/portfolio.log) used one rotating order per program, so small differences are diagnostic. The aggregate foreground speedup against stock was 2.786× fresh and 9.184× on repeat. The candidate beat stock on 153 fresh and all 159 repeat launches. Against Streams89, fresh was 0.57% faster and repeat 0.66% slower. The difference including drain was 0.30%. There is no demonstrated general gain on this panel.

| Release | Fresh ms | Repeat ms | Drain ms | Total ms |
|---|---:|---:|---:|---:|
| Stock | 14,784.9 | 14,427.9 | 11.0 | 29,223.7 |
| Bundled Python | 14,987.9 | 14,653.8 | 10.9 | 29,652.6 |
| Streams89 | 5,336.6 | 1,560.7 | 9.3 | 6,906.7 |
| Returns90 | 5,306.0 | 1,571.0 | 9.2 | 6,886.3 |

## Next investigation

All [1,008 prior numeric stream recipes](../.cache/returns90b/checkstreams.log) matched by hash. The remaining 12 mixed cases are named streams calling helpers with statements. An [offline diagnostic](../.cache/returns90b/nextstream.log) substituted a candidate helper list solely for planning. Six scripts involving unpacking, slices and nested rows then produced inline plans. Six others stopped at the separate scope exclusion for deletion and matching. No hypothetical payload was executed. Preserve the lexical and effect checks until there is a shared proof for these bodies.

Next distinguish exact local operations from callbacks that can raise StopIteration, mutate globals, suspend or observe the frame. Reuse the typed compiler's actual input and operation checks. Validate local capture collisions, deleted arguments, partial iteration, exceptions after several successful iterations, negative inputs and nonnumeric results. Measure CPU and drain on misses. Keep true None handling and interpreter-free startup as separate objectives.

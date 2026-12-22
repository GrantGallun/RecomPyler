# Private numeric calls in named generators

December 22, 2026 · Streams89 · [Views87 baseline](NATIVE-SOURCE-VIEWS-2026-12-21.md) · [Discovery matrix](NATIVE-OPERATION-MATRIX-2026-12-22.md)

[Windows release](../.cache/streams89b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `8df6c3b1830494bff994aa1026a0f588c0f395b1c62d5de7a09f2212cbcbc419`. [Source state](../.cache/streams89b/source-state.json). The working tree contains earlier uncommitted work beyond `9e14059ab316e4c38e80641c87c687e642a62602`. [Compiler and test patch](../.cache/streams89b/streams.patch) SHA-256 `cce30a3fd9f05363deab5174d99b94e5671f840cdb8aac6a5b66b65a21cdca3a`. The grid files have a [separate manifest](../.cache/streams89b/lab.json).

## Which cases changed

The original 159 applications already reached worker reuse. They could not show whether the same computation works when the producer is extracted into a function. Changing the spelling exposed two independent restrictions in [40 programs](../.cache/streams89b/ablation.log). Views87 reused eight inline cases and eight named cases with a direct expression and declarations first. A private helper call blocked another eight. Setup before a generator declaration blocked the remaining 16. Streams89 reused all 40. All 160 requests returned the expected value.

The [stream grid](../tools/kernel_lab/native_stream_grid.py) crosses seven producer and binding arrangements with two range directions, three element expressions, three filters and eight consumers. The inline control has no producer declaration to move. Each program reads argv. The two-argument helper has a positional-only argument. Calls include ordered keywords and nested arithmetic. Filters exercise truth tests and a private call inside a comparison.

| Form | Programs | Views87 plans | Streams89 plans | Streams89 worker reuse |
|---|---:|---:|---:|---:|
| Inline generator | 144 | 144 | 144 | 144 |
| Yield in a loop | 288 | 32 | 288 | 288 |
| Returned generator | 288 | 32 | 288 | 288 |
| Delegated generator | 288 | 32 | 288 | 288 |
| Total | 1,008 | 240 | 1,008 | 1,008 |

All 240 [prior plans](../.cache/streams89b/grid.log) kept identical bytes. [Worker and recipe evidence](../.cache/streams89b/replay.json) covers inputs 31, 47, 18 and 101 in that order. Each of 21 fresh workers handled 48 programs. All 4,032 answers matched stock. All programs went through child, native, reused, reused. These synthetic cases measure one bounded family. Cases with identical results across inputs, such as some truth reductions, do not establish dynamic execution on their own.

## Shared proof and limits

The [tree utilities](../src/recompyler/_native_tree.py) now validate a fixed signature without changing the call. Positional conversion uses the same check. Each eligible helper has a plain declaration and returns arithmetic over its own parameters and exact numeric constants. The proof permits calls only at verified callee nodes, checks every argument and leaves the actual call in the expression. A helper may take another helper's result as an argument. Helpers calling other functions in their bodies remain outside this rule.

The [named producer pass](../src/recompyler/_native_named_streams.py) protects these declarations against rebinding and uses the same predicate for numeric values and filter operands. It checks preceding assignments through [independent_setup](../src/recompyler/_native_order.py) before removing the producer. The driver and typed compiler still have to prove input kinds, operations and consumers. The rewrite preserves the position and multiplicity of helper calls. It neither precomputes the result nor drops an unused argument. Short-circuiting can still avoid later failures. Arbitrary callbacks would make StopIteration conversion observable.

The first candidate extended eager list and tuple conversion too. [Two](../.cache/streams89/overlap.log) [orders](../.cache/streams89/opposite.log) found that 28 existing inline plans changed and cost 2.38% more cold and 1.02% more on repeat across 224 pairs. Disabling this extra conversion [kept all 1,008 plans available](../.cache/streams89/material.log) and lost none of 48 alternate consumers. The final build leaves the materialization pass untouched. There are no new opcodes, runtime helpers, or program-specific conditions.

[Controls](../.cache/streams89b/controls.log) checked 168 requests per release against stock for exit status, stdout and the final diagnostic line. They include bad input, unconsumed errors, a failing unused argument, empty reductions, rebinding, aliases, shadowing, side effects and StopIteration. [Tests](../tests/test_native_named_streams.py) check tree preservation and late failure recovery. Two [older assertions](../tests/test_native_generators.py) expected a child on unfiltered list and tuple startup. [Both releases](../.cache/streams89/history.log) already start those programs natively. The assertions now require that route and still require fallback on the noncanonical integer and subsequent reuse.

## Independent process timings

The [first four orders](../.cache/streams89b/comparison.log) ran in isolation before integration. The [opposite orders](../.cache/streams89b/post.log) ran after integration. Each pair used its own empty cache followed by an immediate repeat, one process at a time. Each cell shows median fresh / repeat foreground milliseconds across eight orders. All process outputs agreed. The standalone compiler was explicitly requested with `run --native`.

| Program | Stock | Bundled Python | Views87 | Streams89 |
|---|---:|---:|---:|---:|
| Linear helper | 63.94 / 64.36 | 61.40 / 61.46 | 75.50 / 64.47 | 29.67 / 6.19 |
| Returned descending stream | 59.87 / 58.69 | 55.19 / 53.62 | 72.91 / 53.00 | 29.69 / 6.95 |
| Helper in filter and value | 52.95 / 52.05 | 50.81 / 48.97 | 64.23 / 82.81 | 30.06 / 6.46 |
| Early exit | 19.01 / 18.24 | 16.71 / 15.86 | 26.18 / 19.63 | 27.71 / 5.57 |
| Five elements | 18.78 / 18.90 | 16.08 / 16.26 | 26.25 / 20.17 | 28.07 / 5.34 |
| Setup before producer, no helper | 49.20 / 44.89 | 46.89 / 44.14 | 55.97 / 44.71 | 29.68 / 6.13 |
| Previously native inline control | 64.06 / 63.49 | 62.32 / 61.98 | 27.97 / 6.03 | 28.04 / 6.08 |

For these 56 pairs, foreground fresh / repeat totals were 1,633 / 345 ms versus 2,813 / 2,353 on Views87. Additional process-tree drain fell from 8,135 to 14 ms. Stock used 2,654 / 2,576 ms plus 3 ms drain, bundled Python 2,502 / 2,430 plus 3 ms. These totals depend on this mix. The small and short-circuit cases still cost more on their first launch than all three alternatives.

In the [worker comparison](../.cache/streams89b/workerbench.log) the six newly admitted programs previously used a child on every request. The candidate used one child with an empty cache and started natively with a populated cache. Across four rotations the full scans took 0.775–1.637 ms on the third request from an empty cache. That excludes initial process startup and belongs to a different measurement from the standalone table.

## Regression checks

The [release audit](../.cache/streams89b/audit.log) matched 477 responses, 159 worker histories and 168 function results. The [standalone runs](../.cache/streams89b/routes.log) completed all 159 with the package cold and the EXE alone on repeat. [Empty-cache EXE-only starts](../.cache/streams89b/empty.log) held at 20. All 159 [planner payloads or refusals](../.cache/streams89b/payloads.log) matched. The [37 reduced opcode cases](../.cache/streams89b/verify.log) retained reuse. The [280 independent variants](../.cache/streams89b/positive.log) passed. Tests passed in [staging](../.cache/streams89b/stage.log) (1,874), [shared checkout](../.cache/streams89b/shared.log) (588 targeted), and each backend run ([staging](../.cache/streams89b/stage-backend.log), [shared](../.cache/streams89b/shared-backend.log), 122 each). The [historical rerun](../.cache/streams89b/historical.log) had 27 passes and the same 11 failing test IDs as [Views87](../.cache/views87b/historical.log).

On the [159-program comparison](../.cache/streams89b/portfolio.log), one fresh and repeat pair per implementation gave the following totals. Views87 and Streams89 were essentially tied. More background drain erased a small foreground difference. Treat this pass as a regression check.

| Implementation | Fresh ms | Repeat ms | Drain ms | Total ms |
|---|---:|---:|---:|---:|
| Stock | 14,832.5 | 14,471.7 | 10.9 | 29,315.2 |
| Bundled Python | 15,072.5 | 14,639.4 | 21.0 | 29,733.0 |
| Views87 | 5,333.3 | 1,557.3 | 9.6 | 6,900.2 |
| Streams89 | 5,332.8 | 1,554.9 | 19.0 | 6,906.8 |

The candidate beat stock on 153 cold and 159 repeat launches, giving aggregate foreground ratios of 2.781× and 9.307×. DeltaBlue had the largest cold gap at 36.2 ms and remained behind over two launches. The other five cold losses were ref_sparse, ref_fallback, barnes_hut, escaping_windows and 10_ray_oop.

## Remaining coverage

The [cross-corpus rerun](../.cache/streams89b/checkmatrix.log) kept the 159 pinned and 32 complete upstream observations unchanged apart from timing. None of the upstream programs started with the EXE alone on an empty cache. Of the 64 independently generated combinations, fixed reuse rose 20 → 22 and variable reuse 18 → 20. All 256 outputs matched. Only arithmetic and inversion in named generators changed. The other 12 named cases still need broader proofs. The grid result above cannot be extrapolated to functions with statements, containers or patterns.

A [72-program planner comparison](../.cache/streams89b/patterns.log) separated subject types, key types, import presence and drivers. The [closed frame compiler](../src/recompyler/_native_closed_frames.py) restricts MATCH_KEYS to exact string keys and excludes ordinary imports and object operations combined with loops. Other paths can still accept some programs. In [132 scripts](../.cache/streams89b/patterncheck.py), adding a final return of minus one to a function whose exact subject always matched enabled variable tuple and integer or string mapping cases for calls, loops and inline generators. The two releases had identical histories with 48 reused programs each. All [396 responses per release](../.cache/streams89b/patterncheck.log) matched the independent arithmetic oracle.

Next inspect how the existing compiler handles implicit None on the nonmatching path and which path accepts the explicit return. Compare genuine mismatches, empty or missing keys, changing subject shapes, failed guards and captured values. Preserve real fallthrough and avoid manufacturing a default return. Keep the [nested sequence work](NATIVE-OPERATION-MATRIX-2026-12-22.md) separate for interpreter-free startup.

## Reproduction

Run stock CPython 3.14 from the repository root. Use trusted releases, choose new output paths, and run each command separately. The grid records the stock version, release SHA-256, program digests, recipe digests and request histories.

```powershell
python -I -B tools/kernel_lab/native_stream_grid.py --release .cache/streams89b --output .cache/streams89b/new-grid.json
python -I -B tools/kernel_lab/native_operation_matrix.py --release .cache/streams89b --fixtures .cache/parity-1215/fixtures --whole51 .cache/join51/programs --whole46 ../whole46-lab/.cache/programs --output .cache/streams89b/new-matrix.json
```

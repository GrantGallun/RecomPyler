# Facts86 · Skip impossible record compilation attempts

December 21, 2026 · Windows x64 · reference [Engine85](NATIVE-ENGINE-SOURCE-2026-12-21.md)

## Diagnosis

[Tracing the original planner](../.cache/facts86/trace.log) found that 16 of 159 programs entered record construction. Twelve made multiple attempts. Eleven failed early in both the graph and ordinary record compilers before succeeding in a different compiler. DeltaBlue instead needed facts from its earlier attempts before a nested graph succeeded. Those attempts remain. Across all 159 inputs, module analysis visited 44,445 syntax nodes, record analysis 10,243 and per-function analysis 8,010. Repeated parsing and failed compilation are distinct costs.

The [new trace](../.cache/facts86/replay.log) shows five inputs still reaching record construction and one needing retries. Record analysis now visits 7,197 nodes. Other module and function visit counts stay unchanged. All 441 planner results matched byte for byte or retained their absence, covering the panel, 280 variants and two independent simulations.

## Implementation

The [source planner](../tools/_native_run.py), [record compiler](../src/recompyler/_native_records.py) and [graph compiler](../src/recompyler/_native_graphs.py) share three [syntax checks](../src/recompyler/_native_tree.py). These are necessary conditions for attempting a lowering. They cannot authorize execution.

* A direct assignment in a record class needs one name and a simple value. The builder still checks name safety, field layout, allowed operations and type.
* A loop at module scope in a record graph needs a call as its iterable, a single induction name and expression statements in the body. Actual binding checks stay with the graph compiler. Local loops have different rules.
* Final output must call print with positional fields. A direct list or dictionary comprehension produces a collection that this scalar output path cannot represent. Expressions that consume a collection and return a scalar still reach the compiler.

Ineligible programs retain full dependency discovery, scope checks and the other planners. Declaration providers still have their own normalization and binding checks. No new cache, size threshold or program identifier participates. The [tests](../tests/test_native_planning_cost.py) cover nested loops, class attributes, unreachable imports, scalar consumers, successful alternative lowerings and failures after partial calculation.

[Diagnostic copies](../.cache/facts86/imports.log) checked loaded modules on the two releases. All eleven affected programs avoided the same eight imports, including the graph, nested and comprehension compilers. Five controls retained their previous module sets. The probes preserved stock output hashes.

## Correctness and fallback

[254 independent programs](../.cache/facts86/matrix.log) combined seven declaration forms, six loop forms and six output forms, plus two output-order controls. All previous and candidate plans or refusals matched. Both builds matched stock Python on fresh and repeated stdout, exit status and final error class when present. Sixty-six cases completed natively on both launches. Of 188 that required fallback, 173 completed successfully and 15 raised. This comparison does not validate full traceback text. An initial test for a nonstandard print ending expected an ordinary refusal. The [prior release](../.cache/facts86/assertions.log) actually raises a specific planning error, now checked explicitly.

## Timing method

The [comparison](../.cache/facts86/comparison.py) rotates stock Python, Engine85, bundled Python and Facts86 through eight orders with a separate fresh cache per pair. The second launch uses that same cache. Seven independent scripts cover loop assignments, unpacking, iterating a literal, printing a list or a mapping, an empty print and a class with a tuple attribute. Six controls cover the large graph programs, a declaration provider, direct integer source and a different fallback. The first [incomplete harness run](../.cache/facts86/bench.log) gave one independent program the name of an unrelated pinned program and stopped at the hash mismatch. Exclude bench.log and pre.json. Both complete series enforce disjoint names, identical output across implementations and pinned hashes where available.

## Results

The [paired report](../.cache/facts86/report.log) checks the initial [eight orders](../.cache/facts86/comparison.log) and [eight opposite orders](../.cache/facts86/post.log) after integration. Times below sum foreground milliseconds across both series.

| Group | Pairs | Engine85 fresh | Facts86 fresh | Fresh wins vs Engine85 | Engine85 repeat | Facts86 repeat |
|---|---:|---:|---:|---:|---:|---:|
| Affected | 176 | 6459.61 | 5921.60 | 169 | 1148.74 | 1141.52 |
| Independent | 112 | 3390.69 | 3258.72 | 82 | 1186.45 | 1194.07 |
| Controls | 96 | 4082.29 | 4052.49 | 52 | 925.21 | 911.51 |

The affected group saved 8.33% fresh, about 3.06 ms per process. Both orders improved. Independent fresh times fell 3.89% and repeat rose 0.64%. All seven independent cold medians still lost to stock. Independent drain totaled 17.28 ms against 6.70 ms before, concentrated in the first series. Control results changed direction between series. The median fresh ref_sparse improved from 35.06 to 31.57 ms against stock at 22.34 ms.

[Full standalone comparison](../.cache/facts86/portfolio.log) with one fresh and one repeat per script and implementation. All figures are aggregate milliseconds. Drain measures the remainder of the process tree after foreground exit. Totals use unrounded data.

| Implementation | Fresh | Repeat | Drain | Total | Facts86 wins fresh / repeat |
|---|---:|---:|---:|---:|---:|
| Stock Python | 14789.4 | 14379.6 | 20.8 | 29189.8 | 152 / 159 |
| Bundled Python | 15015.8 | 14615.0 | 21.3 | 29652.1 | 151 / 159 |
| Engine85 | 5776.6 | 1594.4 | 9.3 | 7380.3 | 78 / 80 |
| Facts86 | 5732.8 | 1587.9 | 9.1 | 7329.7 | — |

Aggregate speedups over stock were 2.580× fresh and 9.056× repeat. The 0.69% reduction in total time against Engine85 is a single observation. Both releases lost the same seven fresh comparisons. The strongest evidence for retaining this change comes from the replicated reduction on affected inputs. These are explicit standalone launches. Ordinary training and worker throughput require separate measurements.

| Stock cold loss | Additional ms |
|---|---:|
| deltablue | 29.8 |
| barnes_hut | 8.9 |
| ref_fallback | 7.8 |
| ref_sparse | 7.4 |
| escaping_windows | 6.8 |
| variant_windowlen_named | 2.5 |
| 10_ray_oop | 2.0 |

## Release checks

* [Staged](../.cache/facts86/stage.log) and [shared](../.cache/facts86/shared.log) runs each passed 1,481 selected tests. [Staged backend](../.cache/facts86/stage-backend.log) and [shared backend](../.cache/facts86/shared-backend.log) each passed 122. The [historical group](../.cache/facts86/historical.log) passed 27 of 38 with the same eleven failure IDs as [Engine85](../.cache/engine85/historical.log).
* The [serial audit](../.cache/facts86/audit.log) matched 477 outputs, all 159 worker histories, 168 function records and 114 checks. All [37 opcode cases](../.cache/facts86/opcodes.json) survived. [Independent variants](../.cache/facts86/positive.log) covered 280 programs with [six dependency controls](../.cache/facts86/shadow.log).
* [Standalone routes](../.cache/facts86/routes.log) showed 159 full-package native-cold completions and 159 EXE-only native-run repeats. [Empty caches](../.cache/facts86/empty.log) allowed one of 159 to start with the EXE alone. Another 120 independent pairs exercised that route. Only entry_range_plain ran natively on its first worker request. The other 158 began in a child before native execution and reuse.
* [Cache trials](../.cache/facts86/cross.log) covered coexistence with Engine85, a blocked cache, republication and nine cache identity changes. [Archive verification](../.cache/facts86/verify.log) matched all 2,306 files. The extra 28 bytecode files in the test extraction were generated during checks.

The [release](../.cache/facts86/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 dbd0dddd9efb9a4f82638da6b01228b2a0efc61f014e89f75b7b73601fc78a88. The [source and test patch](../.cache/facts86/facts.patch) has SHA-256 c3f1cc8c5cbee38cda6b09387ff5ed6be257b1cf4bd333fbded6fa0eccea7970. The [three generated files](../.cache/facts86/refreshed.log) accompany 318 checked release inputs. The shared working tree is ahead of its historical Git base.

## Next decision

[Instrumented cold launches](../.cache/facts86/loadcost.log) recorded 1,135.4 ms of exclusive import work in 2,775.08 ms inside _fast_main over 158 programs. This includes instrumentation and excludes earlier startup and later teardown. The stencil compiler alone loaded 150 times for 225.33 ms. A [separate constructor trace](../.cache/facts86/uses.log) ruled out a proposed lazy import. All 15 users of SlotValues also constructed Cell and VirtualHeap. All 441 plan results held.

Prioritize common cold costs and extending the shared source planner beyond closed integer expressions. Measure first-request misses separately. A few milliseconds can help short launches, but the [previous breakdown](../.cache/engine85/detail.log) measured 35.5 ms of main planning on DeltaBlue alone. Address that cost separately with a graph construction profile. Keep admission independent of workload names and verify the same semantics on generated inputs.


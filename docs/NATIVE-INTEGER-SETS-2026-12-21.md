# Native execution for private sets of small integers

December 21, 2026 · Windows x64 · Sets58 from [Depth57](NATIVE-LOOP-DEPTH-2026-12-21.md)

## What changed

The [earlier exit study](NATIVE-FRAME-PASSES-2026-12-20.md) found that permitting a dynamic comparison in a recursive search just moved the next exit to iteration. This pass handles a smaller, closed problem end to end. A set whose elements are exact integers from 0 through 62 fits in a nonnegative signed word. The [planner](../tools/_native_run.py) checks the original scope and tries the normal scalar backend on a copy. A failed proof leaves other representations available.

The [value analysis](../src/recompyler/_native_sets.py) tracks integers and sets separately at assignments and function boundaries. All calls to a given function must agree, including calls back into its own body. Arguments can carry a set. Only integers leave a function or reach the final print. No mutable operations, exposed identities, unknown callbacks, imports or user-defined numeric conversions enter this path.

* List, tuple, range and set inputs produce masks. Repeated elements share one bit. Dynamic shifts use the existing checked instruction. A failed guard replays the original program before output.
* Union, intersection, difference and symmetric difference share the same lowering for operators and binary methods. Exact mask tests handle membership, disjointness and subset relations. Cardinality uses three parallel bit counts followed by a sum of the byte counts modulo 255.
* A loop over a set may visit bits in numeric order only for an independent integer sum. The summand cannot read the accumulator, call other code or reveal the last element. The order-sensitive control stays with Python.

The [stencil compiler](../src/recompyler/_stencil_compile.py) now recognizes an already admitted recursive function at its own global load. Charging the smaller nested inline budget again refused a 314-byte function at a 256-byte limit. The self-call jumps to the existing body. Identity, arity, argument layout, instruction, slot and call-depth checks still apply. A scalar-only regression test covers this separately through a wrapper. Direct entry to that long recursive function without the wrapper was still refused in [an exploratory test](../.cache/sets58/focus2.log).

## Measurements

The [driver](../.cache/sets58/timing.py) ran [ten independent programs](../.cache/sets58/benchmarks.py) in rotating and reversed orders. Each executable started with a private empty cache and ran the same source again. Stock and bundled Python ran the script directly. Both releases used `run --native`. Foreground time ends at process exit. The combined measurement counts both foreground times and all descendant drain. Results are geometric means of per-program medians in milliseconds. No worker timings enter these numbers.

The [initial eight orders](../.cache/sets58/timing.json) covered 640 launches. Compared with Depth57, recursive searches improved from 85.91 to 29.12 ms fresh and 72.08 to 10.52 ms populated. The four loop workloads improved from 68.20 to 23.72 ms fresh and 63.23 to 6.09 ms populated. All 56 paired observations favored Sets58 in each phase. In separate workers, eight inputs moved from five child requests to child, native and three reuses. The integer control already reused and the ordered loop still needed five child requests.

### Integrated comparison

The [four additional orders](../.cache/sets58/post.json) covered 320 launches after checking the shared source hashes. The [report](../.cache/sets58/report.log) validates output hashes against stock across all three runs. In each cell the three measurements are fresh, populated and combined including drain.

| Workload | Stock Python | Bundled Python | Depth57 | Sets58 |
| --- | --- | --- | --- | --- |
| Three recursive searches | 70.39 / 67.80 / 137.72 | 71.70 / 69.09 / 142.31 | 86.48 / 74.31 / 365.89 | 30.28 / 10.69 / 41.68 |
| Four set loops | 63.77 / 62.84 / 126.23 | 60.85 / 58.92 / 120.69 | 69.60 / 64.70 / 402.06 | 24.25 / 6.16 / 30.73 |
| Tiny set | 14.34 / 14.53 / 29.13 | 12.84 / 13.96 / 27.53 | 23.38 / 17.20 / 40.32 | 21.75 / 4.39 / 26.27 |
| Order-sensitive loop | 15.17 / 14.74 / 30.44 | 13.89 / 12.87 / 27.04 | 22.43 / 19.01 / 41.61 | 24.54 / 19.44 / 44.01 |
| Integer control | 19.69 / 18.88 / 38.78 | 16.95 / 17.47 / 34.48 | 21.66 / 4.80 / 26.41 | 21.05 / 4.75 / 25.87 |

All 28 paired measurements for the seven larger workloads improved over Depth57 in each phase. Average median background drain across the two launches fell from 193.94 ms for searches and 249.84 ms for loops to about 0.06 ms each. Improved foreground times alone explain only part of the total savings. The new routes apply to these independent workloads. No overall suite speedup follows from this selection.

The tiny program still lost cold to both Python builds. An [additional 20 alternating pairs](../.cache/sets58/fallback.log) for each control confirmed a cost on the declined order-sensitive loop. Its median rose from 22.95 to 25.24 ms fresh and 43.00 to 44.70 ms combined. Repeat moved from 20.38 to 19.93 ms. The integer control was mixed. The tiny case won all 20 repeat pairs.

[Ordinary invocation](../.cache/sets58/ordinary.json) used 160 launches without the native flag. Results were mixed. The covering search moved from 134.58 / 129.18 ms to 131.39 / 123.35 ms. The lookup loop moved from 100.37 / 95.25 ms to 103.76 / 93.74 ms. Its two launches including drain still took 385.66 ms against 197.20 ms for stock. The explicit native speedups cannot be assumed on the default path.

## Verification and integration

* [104 distinct generated variants](../.cache/sets58/matrix.json) matched stock Python on fresh launch and on isolated executable reuse. The [generator](../.cache/sets58/cases.py) combines set algebra, comparisons, sparse recursion, changing aliases and sums. [Focused tests](../tests/test_native_integer_sets.py) also check guard replay on the last iteration and beyond the recursive depth limit.
* The [stage](../.cache/sets58/stage.log) passed 1,222 tests. The [combined shared run](../.cache/sets58/shared.log) passed 1,228 with 23 skips. Stock Python emitted Windows loader diagnostics 0xc0000139 when the added typed-cache tests attempted to import fork-only extensions. The [bundled fork rerun](../.cache/sets58/typedcheck.log) against shared sources passed the entire typed-cache file. That covers 1,251 distinct shared tests, counting the six overlapping passes once.
* The [serial audit](../.cache/sets58/audit.log) used parity-1215/fixtures. It matched 477 outputs and 168 function records and passed 114 checks. The [37 opcode controls](../.cache/sets58/opcodes.json) retained reuse. [All routes](../.cache/sets58/all_apps.json) matched Depth57. Barnes–Hut, DeltaBlue, Meteor, Richards, SciMark FFT and Widgets still ran in child processes. Their hosted work does not count toward the 153 resident programs.
* The [portable release](../.cache/sets58/final/recompyler-0.2.0-win-amd64.zip) SHA-256 is `69646842c64b1ef1f4de900ece192b25dda095a9c40d1a94c59192fb9dca0ed6`. The [source manifest](../.cache/sets58/source-state.json) covers 300 packaged sources and eight launcher inputs. [Package verification](../.cache/sets58/verify.log) compared 2,291 archive members to the extraction.
* [Patch](../.cache/sets58/sets.patch) SHA-256 `1b26159b9fe2b539d9b815f991185c1a1ef1ac75794304a242f6ee467b8b5263` applied after [preflight](../.cache/sets58/preflight.log). The [shared files](../.cache/sets58/applied.log) matched the stage. The compiler stamp includes the stencil compiler, so the [adapter, stamp and provider](../.cache/sets58/refreshed.log) were refreshed together from this build. Preimages remain in [previous.zip](../.cache/sets58/previous.zip) and [previous-adapter.zip](../.cache/sets58/previous-adapter.zip). Work remains uncommitted on perf/refinement at historical HEAD 9e14059a.

## Remaining work

The [original Callguard routes](../.cache/callguard/all_apps.json) and Sets58 cover identical program IDs. The comparison found 55 additional residents and no losses since Callguard. This release alone changes none of those routes. Prioritize the cost of failed set proofs and ordinary hosted training before broader admission. Measure module imports separately from analysis. Preserve callbacks and exact iteration order for loops where a final element, mutation or intermediate value is observable. Meteor also needs nested state and structured output.

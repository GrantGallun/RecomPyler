# Private record graphs and inherited dispatch

December 21, 2026 · Windows x64 · Records62 from [Numeric61](NATIVE-NUMERIC-MODULES-2026-12-21.md)

## Why this change

[Earlier diagnosis](../.cache/iter60/remaining.log) found the record-layout proof stopped at a constructor with both a reference and a list field. Treating lists as independent scalar fields would break sharing between calls. The pinned Richards program links both packets and tasks, stores task references in a table and calls overridden methods while traversing that graph. The [original source check](../.cache/records62/original.log) verified the pinned input and all 17 bytes of output against stock. Both the fresh launcher and a repeat with only the executable available used 3,420 native instructions and 147 fusion groups.

## Representation

[The planner](../tools/_native_run.py) tries the [record proof](../src/recompyler/_native_records.py) on modules containing classes, attribute access and list literals without imports. The proof shares [numeric module lowering](../src/recompyler/_native_numeric.py) for statements, call state, integer expressions, bounded loops, temporary lifetimes and budgets. The [frame emitter](../src/recompyler/_stencil_frames.py) supplies the existing checked instruction format. The launcher, native runtime and opcode set are unchanged.

* The single private buffer contains at most 1,024 words. Zero is reserved for None. Each allocation advances a checked cursor. A record starts with its class tag and a list with its length. A copied index denotes the same object. The proof never constructs a machine address from an application value.
* A field name has one offset and one proven kind across stores. Method names cannot double as fields. Missing locals and fields start at the signed integer minimum. Reading that sentinel replays in Python even when it was a legitimate integer result. Lists have fixed length and one element kind. Negative indices are adjusted and checked against that list before accessing storage.
* Dispatch groups runtime class tags by resolved method, following single inheritance. Only a matching receiver reaches its branch. Calls use positional arguments and fresh local bindings. Acyclic call expansion consumes the inherited instruction and visit budgets. Unsupported effects and ambiguous types decline. Null or missing receivers, out-of-bounds indices, allocation exhaustion, failed assertions and arithmetic errors replay before the terminal print.
* There are no script identifiers, fixture constants, expected answers or precomputed application results in the production change.

## Verification

The [serial audit](../.cache/records62/audit.log) matched all 477 outputs, all 168 function records and all 114 checks. The [routes](../.cache/records62/all_apps.json) moved from 154 to **155 of 159**. Richards alone changed. The worker starts with a Python child, then runs native and reuses that plan. There were no losses versus Numeric61 or the 98 Callguard residents. The [37 opcode controls](../.cache/records62/opcodes.json) retained reuse.

[Direct plan comparison](../.cache/records62/payloads.log) covered 18 application sources with classes, lists and attributes. All prior payloads were byte-identical. [Generated checks](../.cache/records62/matrix.json) compared 96 cyclic graphs and 32 link reversals with stock Python, each once fresh and once with the isolated executable. The [generator](../.cache/records62/cases.py) varies alias patterns, sizes, overrides, indices and update counts. The [48 focused tests](../tests/test_native_records.py) include invalid receivers, missing fields, exhausted storage, mixed field kinds, failed assertions and replay after a write. The [stage](../.cache/records62/stage.log) and [integrated](../.cache/records62/shared.log) suites each passed 1,461 tests.

[Archive](../.cache/records62/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `1c0f0fff7b364a6ed1ea97250dd8bae50dad02805f01671bdaf0944ec1beab3d`. The [extraction audit](../.cache/records62/verify.log) matched 2,295 files. The [integration log](../.cache/records62/applied.log) records the checked [patch](../.cache/records62/records.patch) SHA-256 `d424381aa2d11fea4c32e0416ee19edd9f6741777a3cf63a7d08289c38329f8e`. [The previous source](../.cache/records62/previous.zip) is preserved. The shared checkout matches all 310 input hashes plus the new test. The three shared generated files are unchanged. This remains local WIP at historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602`.

## Whole-process performance

[Eight paired orders](../.cache/records62/timing.json) per [program](../.cache/records62/benchmarks.py) ran stock and bundled Python, Numeric61 and Records62 in rotating order. Each pair used a fresh cache on the first launch and the populated cache on the second. The [harness](../.cache/records62/timing.py) waits for all descendants after each process and checks stdout. Four additional worker trials used independent caches per program and build. On Richards, the median first request, first native request and repeated request took 47.86, 4.62 and 2.70 ms on Records62. Every Numeric61 request used a child, with a steady median of 44.27 ms. The linked chain, method override loop and short chain also became resident.

[Four rotated orders after integration](../.cache/records62/post.json) gave the following medians in milliseconds. Each cell lists fresh foreground, repeat foreground and both processes including descendant drain. Records62 and Numeric61 used `run --native`. The [summary](../.cache/records62/report.log) also gives paired wins and separate drain.

| Program | Stock Python | Bundled Python | Numeric61 | Records62 |
| --- | --- | --- | --- | --- |
| Richards | 39.73 / 38.34 / 78.24 | 38.19 / 37.45 / 75.70 | 48.70 / 36.02 / 85.07 | 34.78 / 7.21 / 42.00 |
| Chain | 45.60 / 44.87 / 90.64 | 44.24 / 43.01 / 87.37 | 58.17 / 49.10 / 390.34 | 23.23 / 8.44 / 31.85 |
| Dispatch | 36.58 / 36.55 / 73.19 | 33.82 / 33.28 / 67.50 | 45.87 / 39.88 / 423.33 | 21.96 / 7.60 / 29.63 |
| Short chain | 14.16 / 13.93 / 28.11 | 12.70 / 12.33 / 25.09 | 26.79 / 19.15 / 329.76 | 18.97 / 4.38 / 23.41 |
| Property fallback | 13.78 / 13.61 / 27.44 | 12.42 / 12.12 / 24.66 | 18.57 / 15.25 / 33.94 | 18.80 / 15.20 / 34.06 |

All four additions beat Numeric61 in each phase in every paired order. The short chain still lost cold to both Python builds. The unsupported property rose 0.23 ms fresh and 0.12 ms combined. Integer, FFT and collision controls changed by at most 0.53 ms combined. These results apply to the measured programs.

[Ordinary launches](../.cache/records62/ordinary.json) did not select this path. The median two-launch Richards cost including drain moved from 70.43 to 69.38 ms, a small change over four orders. Chain and dispatch still spent 283.71 and 338.36 ms respectively in descendant drain. Neither native worker reuse nor the explicit CLI timings describe ordinary launch behavior.

## What to try next

The [diagnostic](../.cache/records62/frontier.py) profiled stock execution separately from timing and checked all five original source and output hashes. Its [observations](../.cache/records62/frontier.log) are runtime counts, not assumptions available to the planner. Initializer counts include explicit base calls. They are not peak live allocations.

| Program | Observation | Implication |
| --- | --- | --- |
| Richards | 21 field names, 8 packet initializations, 65,790 task runs, no recursive methods | A bounded pool can support extensive mutation after setup. |
| Barnes–Hut | 120 particles, 1,132 points, 772 quadtree initializations, 71,228 force calls at depth up to 7 | The particle objects alone exceed this pool at the current 19 words per record. Need variable capacity, numeric fields, list growth and recursion. |
| DeltaBlue | 1,515 variable initializations, 68,585 binary constraint output calls, no observed recursive Python calls | Handle larger storage, collection subclasses, class attributes, globals, defaults and shared method bodies. A larger fixed buffer alone will not suffice. |
| Meteor | 31,446 solver calls at depth up to 10 | This needs recursive collection operations, bisect provenance and checked text output. There are no record fields. |
| Widgets | 24 generated initializers, 1,500 tray initializations and 36,000 predicate calls | Prove standard library bindings, decorator and enum semantics, comprehensions, stable sorting and tuple hashing. |

A separate [weak-reference probe](../.cache/records62/live.py) counted source-defined instances at initializer entry without retaining them. [Three stock runs per program](../.cache/records62/live.json) agreed on each observed peak. Richards had 22 simultaneous instances out of 27 created, Barnes–Hut 771 out of 2,796 and DeltaBlue 2,124 out of 3,087. Base constructor calls on an already observed instance did not increment the count. The figures exclude lists and classes without an instrumented initializer. Cycles pending collection can contribute to the counts, especially in DeltaBlue. All source and output hashes matched.

Next investigate a checked growable owner shared by integer and numeric records. Preserve stable indices when storage moves. Compare growth cost to the peak observations above. Check private-list growth and mixed integer and float field behavior against original particle construction and independent graph workloads. Also evaluate the cost of ordinary background training with explicit no-work controls and late promotion. No program-specific policy or benchmark-derived bounds.

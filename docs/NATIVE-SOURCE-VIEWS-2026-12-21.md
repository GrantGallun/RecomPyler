# Views87 · Integer sequences before Python startup

December 21, 2026 · Windows x64 · baseline [Facts86](NATIVE-RECORD-FACTS-2026-12-21.md)

## What can start without a runtime

A fresh explicit native launch or native worker miss can now build a plan for private integer sequences, including range constructors, a single comprehension over a range, repetition, checked scalar indexing, unit-stride slices, iteration and integer reductions. The [source reader](../tools/native_source.h) emits the same executable records consumed by the [standalone launcher](../tools/native_run.h) and [worker](../tools/native_engine.h). It uses existing checked arithmetic, [private list storage](../src/recompyler/ir/_typed_stencil_lists.h) and [reduction helpers](../tools/native_reductions.h). No new instructions or recipe fields were needed. The previously unused array count in source plans now describes the owner slot pairs serialized before the instruction stream.

* Both range bounds are captured before any loop target changes. List and tuple constructors use the checked range helper including negative steps. A comprehension replaces each element of a fresh range in order in scratch space. The induction variable shadows earlier bindings only during element evaluation. No expression can see the new array until construction is complete.
* A name can refer to an immutable sequence or to a view. Neither the pointer nor its bounds can become a Python scalar. Rebinding, mutation and observable identity are outside this path. A slice captures the bounds immediately, translates negative indices once, clips both endpoints to the owner length and collapses reversed intervals to empty. Nested slicing and non-unit steps go to the full planner. A subscript uses the existing checked load. Views support iteration, length, sum, extrema and truth reductions.
* Each additional builtin requires proof that all uses of its spelling are direct calls. This conservative scan includes local assignments later in a function, loop targets, parameters and comprehension variables. Private functions still resolve first. An earlier trial reserved the new spellings outright, which would have disqualified ordinary scalar accumulators named sum. The final version retains them.
* Boolean results from all and any retain their output type, including bitwise operations between two booleans. Arithmetic that requires an integer produces an integer. Failed allocation, value checks, empty extrema, invalid indices and overflow can replay through the packaged path before the only print. The EXE alone still requires a writable cache for a new plan and cannot supply Python fallback.

## Why a second implementation was needed

The first staging copy included extra native modules from the working tree. The [archive check](../.cache/views87/trial-members.log) caught eight extra members. The trial bundle is excluded. A fresh stage without local binaries produced the [first clean candidate](../.cache/views87/members.log). It [won all 152 fresh comparisons](../.cache/views87/comparison.log) against Facts86 on the newly admitted inputs. Repeat time rose from 1,352.1 to 1,393.0 ms. Explicit loops still loaded and added every item separately.

The revised planner inspects the emitted rows for one addition of the element into an existing accumulator. The loop must have a fresh target, so subsequent reads cannot depend on its last value. Direct iteration uses the existing owner or slice bounds. Indexed iteration must start at zero, stop at the length of the exact owner and load with the unchanged target. Other bodies and previously bound targets keep their loops. The replacement calls the same checked sum as an explicit reduction and adds the result to the original accumulator. Python integers are exact. A native intermediate that cannot be represented causes replay.

[Six orderings](../.cache/views87b/fold.log) compared the three implementations with a fresh launch and two repeats per order. The first four rows below cover all affected pinned loops. The additional controls were written separately. All outputs matched stock. Values are median repeat milliseconds.

| Input | Facts86 | First clean candidate | Revised |
|---|---:|---:|---:|
| Indexed tuple reuse | 8.02 | 8.82 | 7.10 |
| Direct slice loop | 10.11 | 12.45 | 8.26 |
| Named slice loop | 9.99 | 11.70 | 8.29 |
| Explicit unit stride | 10.00 | 12.06 | 8.10 |
| Named builtin sum | 8.41 | 8.21 | 8.30 |
| Independent direct | 9.90 | 10.69 | 7.99 |
| Independent subrange | 9.07 | 12.12 | 8.07 |
| Independent indexed | 9.18 | 10.18 | 8.06 |
| Independent modulo control | 14.51 | 15.59 | 15.48 |

The modulo case does extra work per item and kept the loop. It was slower on repeats than Facts86. Its fresh median improved from 37.48 to 21.79 ms.

## Correctness and integration

The [independent matrix](../.cache/views87b/matrix.log) exercised 94 scripts over 404 requests per interface. Both standalone and worker executions matched stock stdout, exit status and final error class. All 50 error requests used fallback. Stock comparison excludes launcher statistics, and does not check full traceback text. The [initial diagnostic](../.cache/views87b/matrix-statistics.log) had treated a trailing timing line as an exception name. A misplaced assertion in a new [test](../tests/test_native_source.py) was restored to its original test before the [107 focused checks](../.cache/views87b/focused.log) passed. The prior tests remain intact.

The [EXE-only grammar check](../.cache/views87b/grammar.log) retained the previous 744 successful launches and 672 runtime requirements on 1,416 arithmetic, loop and syntax cases. Among 1,112 mutated sequence sources, 242 completed and matched stock, while 870 needed the runtime. All 110 additional alias cases completed and matched. Only admitted cases in this check were tested for output equality. The separate matrix above covers fallback.

[Fresh EXE-only checks](../.cache/views87b/empty.log) admitted 20 of 159 pinned programs and 120 independent integer pairs, including changed arguments and relocation. [Full-package first launches](../.cache/views87b/routes.log) and EXE-only repeats each completed all 159 natively. The [serial release audit](../.cache/views87b/audit.log) verified 477 outputs, 168 unchanged function records, 114 checks and 159 resident histories. The same 20 programs ran immediately in the worker and reused their plans on both subsequent requests. The other 139 first ran in children and then ran natively before reuse. [All 37 opcode cases](../.cache/views87b/opcodes.json) remained reusable. No ordinary launcher or training change was made.

Additional controls covered [280 programs](../.cache/views87b/positive.log), [six dependency cases](../.cache/views87b/shadow.log), [eviction and blocked publication](../.cache/views87b/ownership.log), [bare worker operation](../.cache/views87b/standalone.log), [assertions](../.cache/views87b/oracle.log) and [output lines](../.cache/views87b/lines.log). [Hosted planner payloads](../.cache/views87b/payloads.log) stayed identical, including absent results. [Nine changes](../.cache/views87b/cross.log) invalidated their cache identities. Both releases worked with the same cache root. A blocked cache retained the packaged fallback.

The [staged suite](../.cache/views87b/stage.log) and [staged backend](../.cache/views87b/stage-backend.log) passed 1,535 and 122 tests respectively. Before integration, 318 release inputs and the test file were checked against the previous and proposed states. The patch applies only to tools/native_source.h and tests/test_native_source.py. Original files and the [three refreshed outputs](../.cache/views87b/refreshed.log) were backed up separately.

## Release identity

[Views87 ZIP](../.cache/views87b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 0bb46a784c4ee1df935f8e040e4a2674d7e7df0af43edc0d7945e6f2ff493b1f. [Patch](../.cache/views87b/views.patch) SHA-256 f074c2ab6e47020e2e2054d2ad049e97ca971045d6c11029c652d184b51396bd. [Recipe ABI](../.cache/views87b/identity.log) e613699f99433c2b461fbd0e352ba84cbd9081b61c62b8bc3bdbce50311662e6. [Archive comparison](../.cache/views87b/members.log) found the same member list as Facts86. [Verification](../.cache/views87b/verify.log) matched all 2,306 extracted files, with 28 additional bytecode files in the test extraction. The first clean build under .cache/views87 remains experimental.

## Measurement method

[Eight rotating orders](../.cache/views87b/comparison.log) before integration and [eight reverse orders](../.cache/views87b/post.log) afterward compare stock, bundled Python, Facts86 and Views87. Each pair gets a fresh cache then reuses it. The groups cover all 19 newly admitted programs, seven independently written programs and six controls. The [report](../.cache/views87b/report.log) checks order reversal, exact output equality and pinned output hashes. The [full standalone pass](../.cache/views87b/portfolio.log) rotates one fresh and repeat pair per implementation for all 159 programs. [Worker timing](../.cache/views87b/throughput.log) uses four passes per build, rotating the starting program and alternating which build starts first. Each pass starts and shuts down a fresh worker, verifies all 477 responses and checks each route. Drain is measured after foreground exit.

## Integrated results

The shared checkout repeated [1,535 selected tests](../.cache/views87b/shared.log) and [122 backend tests](../.cache/views87b/shared-backend.log) successfully. The [historical subset](../.cache/views87b/historical.log) passed 27 of 38 with the same eleven failing test IDs as [Facts86](../.cache/facts86/historical.log).

| Full standalone pass | Fresh ms | Repeat ms | Drain ms | Total ms | Views87 wins fresh / repeat |
|---|---:|---:|---:|---:|---:|
| Stock | 15133.1 | 14704.5 | 31.2 | 29868.8 | 153 / 159 |
| Bundled | 15318.0 | 14885.3 | 10.9 | 30214.2 | 153 / 159 |
| Facts86 | 5875.0 | 1624.3 | 9.6 | 7509.0 | 93 / 91 |
| Views87 | 5547.8 | 1615.7 | 19.7 | 7183.3 | — |

Aggregate foreground speedups over stock were 2.728× cold and 9.101× repeat. Total time against Facts86 fell 4.34% in this pass, including 10.1 ms more drain. The 0.5% repeat improvement in this single full pass is small enough to treat as noise. The reduction in cold time is concentrated in the 19 new programs.

[Combined results](../.cache/views87b/totals.log) for all 16 orders, using sums of foreground milliseconds. The first group accounted for 310.07 ms of the 327.22 ms saved on fresh starts in the separate full pass.

| Group | Pairs | Facts86 fresh | Views87 fresh | Fresh wins vs Facts86 | Facts86 repeat | Views87 repeat | Repeat wins vs Facts86 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Newly admitted | 304 | 9921.30 | 4718.51 | 304 | 2740.29 | 2616.54 | 209 |
| Independent | 112 | 3145.25 | 1357.17 | 112 | 653.04 | 640.64 | 64 |
| Controls | 96 | 4214.70 | 4200.16 | 49 | 934.96 | 932.18 | 46 |

Newly admitted inputs improved 52.44% fresh and 4.52% repeat. Seven independent programs improved 56.85% fresh and 1.90% repeat. All 416 pairs across these groups beat stock on both launches. Repeat medians against Facts86 were worse on variant_windowlen_named, variant_windowtruth_named and independent_pair. The control group changed less than 0.4% either way in aggregate.

[Eight additional orders](../.cache/views87b/coldcheck.log) confirmed the same six losses to stock in every cold run. The direct and named window length cases won every cold comparison. All eight programs won every repeat comparison. These are median milliseconds including drain. The pair column includes the fresh and repeated launch.

| Program | Stock cold | Views87 cold | Stock pair | Views87 pair |
|---|---:|---:|---:|---:|
| deltablue | 35.81 | 70.68 | 72.65 | 80.34 |
| ref_sparse | 23.31 | 32.59 | 47.09 | 38.61 |
| barnes_hut | 47.70 | 57.05 | 95.39 | 74.16 |
| escaping_windows | 23.43 | 32.36 | 46.64 | 40.01 |
| ref_fallback | 21.21 | 32.94 | 41.99 | 39.37 |
| 10_ray_oop | 29.84 | 34.71 | 58.67 | 41.24 |
| variant_windowlen_named | 28.04 | 13.38 | 55.90 | 19.92 |
| variant_windowlen_direct | 28.37 | 13.40 | 55.76 | 20.11 |

Four paired worker passes improved in every order by 543–885 ms each. Total wall time fell from 37,958.9 to 35,189.1 ms, with another 0.17 and 0.14 ms of drain respectively. That saves 7.30% overall. First requests on the 19 new cases fell from 3,575.02 to 720.83 ms combined. First requests for the 139 remaining child cases rose from 27,963.14 to 28,125.46 ms, about 0.58%. The third request across the whole corpus rose from 2,696.5 to 2,710.6 ms. These small increases deserve continued monitoring.

## Next work

[Offline syntax counts](../.cache/views87b/opportunities.log) group the remaining 139 sources by overlapping features. Among programs without imports, classes, with, try or float literals, 31 construct nested data in a comprehension and 31 use generator expressions. Their respective fresh minus repeat gaps were 844 and 842 ms. They overlap and neither figure predicts a saving. Prioritize shared iteration over nested sequences with a proof for owner lifetimes and checked indexing. Keep list mutation separate from read-only views. For cold losses, prioritize DeltaBlue graph planning as it alone still lost to stock across two launches. Check general improvements on independently written workloads and track unsupported first-request overhead.


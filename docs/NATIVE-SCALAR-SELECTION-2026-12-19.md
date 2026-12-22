# Scalar selection and Python object identity

December 19, 2026 · Windows x64 · CPython 3.14.4

[Pickref](../.cache/pickref/final/recompyler-0.2.0-win-amd64.zip) includes the [warm session lifetime fix](NATIVE-WARM-CLOSE-2026-12-19.md). ZIP SHA-256 `7070a08d4b2aec2dd7d43abdcba08e5a2599ef711208b0e4da84b981d5775a14`. Keep listexit and the intermediate warmclose build as comparison points.

## A value can be right while its identity is wrong

In Python, `max(a, b)` returns one of the operands. Two distinct integers with equal values make this visible. With two independently constructed values of 58,888, stock Python selected the first object 64 times. The cached stencil returned an equal object distinct from both inputs on every call. The [probe](../.cache/callphases/identity.py) found 13 differences in 23 comparisons on both [listexit](../.cache/callphases/oldidentity.log) and [warmclose](../.cache/callphases/warmidentity.log). A type guard correctly handled a change to floats but could not detect the identity problem on the accepted integer path.

The investigation started with an imported builder. Its price helper took two positional operands to max. It completed 65,535 times in the stencil, yet the script took longer than stock. In [forced measurements](../.cache/warmclose/leaves.log), six tiny arithmetic bodies took 102–129 ns per call including loop overhead, compared with 43–70 ns in the same interpreter without the stencil. This does not imply that every short helper should be excluded. A separate [first screen](../.cache/warmclose/calls.log) showed that the scoped bypass flag did not bypass layout-only launches. Use the subsequent paired release measurements.

## What changed

[Discovery](../src/recompyler/_native_discovery.py) and [decoded loop analysis](../src/recompyler/_stencil_analysis.py) share the iterable check. Multiple positional arguments to min or max compare values. That call alone no longer admits a function as a traversal. Single-input, keyword, expanded and ambiguous calls remain candidates for analysis. Other evidence such as a loop, recursion or an indexed table still applies independently. Ordinary call counts can later train a typed entry. There is no workload identifier, timing or expected result in the decision.

Even with this screening, the [compiler](../src/recompyler/_stencil_compile.py) can encounter a scalar selection in a larger loop, an inlined body or a direct request. Track numeric selection results through slot copies, including cycles and joins. When a selected value reaches a numeric return or a member of a returned pair, decline the hosted numeric representation. Arithmetic consumers and the standalone output path remain eligible. The check is conservative on slot reuse. It does not prove identity preservation for all possible containers and callbacks.

The [initial tests](../.cache/callphases/minred.log) failed on three scalar classifications and a selected object reaching an unboxed return. The same [nine tests](../.cache/callphases/mingreen.log) then passed. The [portable identity replay](../.cache/pickref/identity.log) matched all 23 cases with ties, distinct values, aliases, floats, rebinding and an iterable control.

## Feedback on a branch

The intermediate scalarpick build passed all 23 imported cases but failed [four of 96 local comparisons](../.cache/scalarpick/moves.log). In a branch that compares b with zero before choosing max(a, b), adaptive feedback made b an unboxed integer. The typed call then boxed the right value into a new object. Rebinding max also exposed the loss of identity during fallback. Keep scalarpick for diagnosis only.

The [shared analysis](../src/recompyler/_stencil_analysis.py) traces object sources backwards to a fixed point. Numeric stencils provide moves from source to destination. The [typed planner](../src/recompyler/ir/typed.py) provides value transfers through frame stores and loads, copies, stack joins, returned tuples and lists. It first looks for returned selections, then follows their operands through nested selections. Mark the contributing local slots as object inputs before propagating numeric demand. A comparison can still inspect the number. An intervening arithmetic operation stops the identity walk.

All three new [branch tests](../.cache/pickref/red.log) failed against scalarpick and [passed](../.cache/pickref/green.log) against pickref. All [96 local comparisons](../.cache/pickref/moves.log) matched with both ordinary launch and explicit native launch, including ties, aliases, changed dispatch, custom comparisons, large integers, floats, loops and pairs. The [right operand](../.cache/pickref/movecheck/branch0/right.log) completed 70 calls without a deoptimization. These checks do not cover arbitrary object graphs, dynamic call targets or every route for reboxing values.

## Whole-process measurements

The [comparison](../.cache/pickref/calls.py) ran 16 balanced rounds per variant. Each fresh process made 180,000 calls through an imported wrapper. Every output was checked against stock. In the three scalar cases the [trained wrapper](../.cache/pickref/cases-floor/native-warm.log) completed every call. Its separately registered helper had zero attempts. The previous release installed a stencil and completed all 180,000 calls in that helper. Both configurations still used Python.

[Median milliseconds through exit](../.cache/pickref/calls.log) follow. Savings are paired differences against warmclose.

| Expression | Stock | Bundled | Warmclose | Pickref | Savings | Wins |
|---|---:|---:|---:|---:|---:|---:|
| Lower bound | 33.63 | 33.25 | 52.45 | 33.66 | 18.66 | 16/16 |
| Upper bound | 35.91 | 35.94 | 56.45 | 33.79 | 22.49 | 16/16 |
| Nested bounds | 41.28 | 39.90 | 55.01 | 37.14 | 18.52 | 16/16 |
| Polynomial control | 36.65 | 34.61 | 33.48 | 33.69 | −0.29 | 5/16 |
| Iterable control | 39.17 | 38.73 | 40.25 | 38.93 | −0.39 | 8/16 |

The scalar cases incurred about 293, 315 and 315 ms of additional post-exit waiting on the single instrumented preparation per input. At the observed paired medians this cost corresponds to roughly 14–17 prepared launches per case. A short process that runs only once cannot recover it through repeat speedups. Keep foreground latency and background CPU work separate.

The [static comparison](../.cache/pickref/reach-final.log) counted two changed candidates in one of nine external applications, none in the 12 compute sources and none in the 159 archived applications. This counts screening decisions only. Whether an entry executes depends on discovery, installation, guard outcomes and the active route.

## Release checks

The [build](../.cache/pickref/build.log) and [archive comparison](../.cache/pickref/files.log) used the rebuilt adapter. The [serial audit](../.cache/pickref/audit.log) against listexit matched all 477 process outputs, all 168 function records and 114 checks. The same 98 of 159 applications remained resident. Their [payloads](../.cache/pickref/payloads.log) were identical to warmclose. The other 61 still needed a Python child.

Passed 590 tests across [337 native, reduction and manifest cases](../.cache/pickref/focused.log), [36 setup and warm delivery cases](../.cache/pickref/warm.log), [108 serial CLI cases](../.cache/pickref/typed.log) and [109 typed cases](../.cache/pickref/batches.log). The concurrent trainers case was deselected. The first typed run stopped under memory pressure. Reran all [collected cases](../.cache/pickref/nodes.log) in separate batches of at most nine. The 62 dots in tier.log are excluded from totals. The [dispatch replay](../.cache/pickref/variants.log) matched 32 cases and [callback replay](../.cache/pickref/callbacks.log) matched 52. These are additional to the 119 selection comparisons above.

Build a new candidate with `python -I -B tools/build_release.py --out-dir .cache/<new>/final` before exercising the fork cache. Run one job at a time. Use `python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/pickref --candidate .cache/<new>`. Run the static comparison only after the audit has created all_apps.json. The early reach.log lacked this input. Use reach-final.log.

## External processes

The [first order](../.cache/pickref/paired.log) and [reverse order](../.cache/pickref/reverse.log) each ran nine applications for six rounds with six launches per round. The [combined ratios](../.cache/pickref/combined.log) are geometric means of per-application median times through exit. Values above one favor pickref.

| Comparison | Cold | Prepared |
|---|---:|---:|
| Stock | 0.892× | 0.990× |
| Bundled Python | 0.892× | 0.990× |
| Warmclose | 1.000× | 1.006× |

Against warmclose, resampling the nine application ratios yielded 95% intervals of 0.974–1.027× cold and 0.969–1.045× prepared. There is no clear aggregate improvement. The one application with changed screening, tree.py, had slower prepared medians in both orders. The first went from 128.35 to 139.51 ms and the second from 123.61 to 130.24 ms. This is a reason to examine the trained route on larger mixed programs. Keep timings out of the compiler. After 108 cold exits, waiting for descendants totaled 79.25 seconds against 79.47 seconds on warmclose.

## Both changes together

The [direct comparison with listexit](../.cache/pickref/clocks.log) used 24 balanced pairs of fresh, prepared processes per input. The two clock reads inside each script delimit execution. The final interval includes shutdown after the second clock read. Savings are median paired differences in milliseconds.

| Case | Process savings | Wins | Final interval savings | Wins |
|---|---:|---:|---:|---:|
| Tree | 7.00 | 17 | 6.81 | 22 |
| Flat | 4.93 | 21 | 4.83 | 23 |
| Recursive | 3.82 | 19 | 2.80 | 23 |
| Imported | 14.85 | 22 | −0.12 | 12 |
| Tiny | −0.03 | 12 | 0.03 | 13 |

The [tree](../.cache/pickref/clocks-tree/pickref-warm.log) retained 104,525 completions, 72 deoptimizations and three retirements. The [imported builder](../.cache/pickref/clocks-imported/pickref-warm.log) reached 65,535 trained price calls with no deoptimizations. The separately registered checksum never ran in the warm session. Its benefit here comes from the changed price entry during execution. The comparison with listexit includes the lifetime improvement that warmclose already has.

## Which background costs can be removed?

The [worker replay](../.cache/pickref/cost.py) captures the same local training input before cleanup. Compare normal publication with clearing only the separate helper's observed locations. Retain the code, bindings and adaptive observations used by the wrapper. Require successful wrapper emission in both lanes, using a fresh worker and new cache per run. The first diagnostic expected an older four-field task format. The corrected [six paired rounds per case](../.cache/pickref/replay.log) used the current five-field reader and saved 38.91, 33.45, 51.89 and 27.91 ms respectively on the lower, upper, nested and polynomial cases. The smaller publication won all 24 pairs. The worker still took 177–193 ms at the median. These timings omit the launcher's other publication work and do not measure foreground speedup.

The release still emits both entries. An unused start on one input can be needed on another. Next distinguish direct calls from fully inlined ones, verify actual caller coverage after lowering and measure the impact of fallback and later direct calls before changing publication. Also check why the tree's prepared time moved despite unchanged completion counts. Recheck [packaged sources](../.cache/pickref/final-files.log) before comparing.

## Compute panel

The [initial eight rounds](../.cache/pickref/matched.log) per workload measured 3.599× stock, 3.644× bundled Python and 1.055× warmclose through exit. The [second eight rounds](../.cache/pickref/replicate.log) reversed workload order and swapped the two release positions. They measured 3.521× stock, 3.516× bundled Python and 1.003× warmclose. Pooling the 16 observations per workload before computing speedups gives 3.568× stock, 3.599× bundled Python and 1.033× warmclose. Pickref won 103 of 192 pairs against warmclose. The difference between rounds and unchanged screening on these sources make a general gain over warmclose uncertain. After 24 initial exits, waits totaled 13.73 seconds against 14.10 seconds on warmclose. The separate [four-pair standard suite](../.cache/pickref/compute.log) reported 13.83× within the computation and 3.43× through exit against stock.


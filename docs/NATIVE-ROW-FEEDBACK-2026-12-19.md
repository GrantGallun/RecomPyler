# Imported loops and row feedback | December 19, 2026

The Windows x64 candidate is [rowfeed](../.cache/rowfeed/final). Its [archive check](../.cache/rowfeed/files.log) records SHA-256 `1e840cc01995b22f44849f0ae3237973eb772b87c27fd6d066d31d70e156c919`. Preserve [frameword](../.cache/frameword/final) as the comparison release. The intermediate [loopkeep](../.cache/loopkeep/final) build exposes a repeat-launch regression.

## What the cold and prepared runs showed

An imported function kept losing its whole-loop stencil when the compiler prepared the next launch. The [initial probe](../.cache/frameword/graph.log) showed that keeping only the shared recipe recovered much of the speed, but the compiler trained again. [Lowered plans](../.cache/loopkeep/specs.log) already distinguished the row layout. The script's module code did not contain the imported wrapper's code, so the old restore logic had no site to arm. Two [independent failures](../.cache/loopkeep/red.log) reproduced this with a weighted sum over variable-length rows.

The [cold monitor](../src/recompyler/_run_training.py) records a weak code identity for the imported wrapper reached at an actual script call. Its caller can be the module body or a monitored function in that script. The layout path adds this intermediate caller only when a shared recipe is available. The [foreground launcher](../src/_recompyler_run.py) indexes the path by its final target and arms the wrapper when it sees that live function. Global event delivery still ends at script entry. Existing local event limits, binding checks and runtime guards remain in effect. Imported targets use their shared recipes. Script-local recipe paths cannot mask them.

The run cache key versions the new path format. A new installation at an old location therefore starts a fresh run cache. Both layout-only manifests and the [detached worker](../src/recompyler/_run_cache_worker.py) include source stamps for imported layouts, even if the last typed job in that file disappeared. A cold observation is a hint. The launcher always checks the actual target. An unavailable or rejected recipe leaves the usual fallback available.

## Choosing between packed and direct traversal

The [first implementation](../.cache/loopkeep/trials.log) won all 24 prepared graph pairs. Yet an independent row loop called through a local function lost all 12 pairs by a median 3.34 ms. [Four more shapes](../.cache/loopkeep/rows.log) revealed why. With a direct imported call, the previous typed start and backedge retired. With a local caller, Python had already observed the list operations and the typed start completed all 24 calls. Extending detection to that caller had removed useful type feedback.

The [stencil compiler](../src/recompyler/_stencil_compile.py) now tracks the source argument for a row selection and a copied row view. Both the selection and scalar read contribute offsets to the existing list feedback. During the [packing pass](../src/recompyler/ir/_typed_stencil_rt.h), only a list of exact lists whose packed size exceeds the reusable pack capacity qualifies. Each successful completion must agree. Reuse, a smaller input or a tuple at either level prevents that promotion. No additional traversal or Python callback is required.

The exit decision requires the normal hot threshold, a portable complete loop, row feedback for every row argument and no private scratch arrays or partial exits. Existing vector, object and other layout requirements retain priority. The typed tier still checks actual inputs at execution. Row feedback never proves a future operand's type. The [regressions](../tests/test_typed_run_cli.py) exercise changes to nested types, oversized integers, callbacks, shadowed builtins, a source edit and simultaneous trained functions.

## Targeted process timings

The [controlled trials](../.cache/rowfeed/trials.py) prepared separate caches, waited for descendants and then measured 12 alternating pairs. Both plain interpreters ran the same source and checked the output. The changed graph varied its size, edge arithmetic and source traversal. The table reports whole-process medians in milliseconds. The last column is the median difference within pairs.

| Input | Stock | Bundled | Frameword | Rowfeed | Paired saving |
|---|---:|---:|---:|---:|---:|
| Graph | 53.66 | 54.34 | 52.69 | 25.23 | 27.23 |
| Changed graph | 48.55 | 48.70 | 51.46 | 29.93 | 22.00 |
| Independent local caller | 77.05 | 77.83 | 22.91 | 22.79 | −0.45 |

The [raw pairs](../.cache/rowfeed/trials.json) show 12 wins on each graph and five on the local caller. The two cold training waits fell from 2.41 and 2.39 seconds to 0.47 and 0.55 seconds in the [single preparations](../.cache/rowfeed/trials.log). The [original](../.cache/rowfeed/base-rowfeed-stats.log) and [changed](../.cache/rowfeed/change-rowfeed-stats.log) inputs retained ten and nine stencil completions respectively. Each ran the trained graph constructor with one completed entry and one deoptimization.

In a [separate experiment](../.cache/rowfeed/rows.log) with six pairs for each input and caller arrangement, directly imported reductions won all 24 pairs. The median paired savings were 69.12 ms with aliased rows, 57.02 ms with distinct rows, 42.78 ms with many short rows and 75.75 ms with wide rows. For the aliased input [both old entries retired](../.cache/rowfeed/aliases-direct-frameword-stats.log), while [24 new starts completed](../.cache/rowfeed/aliases-direct-rowfeed-stats.log). The four local-caller controls won 13 of 24 pairs with median changes between a 0.32 ms loss and a 2.37 ms saving. The new approach still pays for compilation on those large inputs.

The [recipe-only control](../.cache/rowfeed/graph.log) seeded each process with just the one shared recipe. On the graph inputs, prepared packs measured 25.05 and 25.63 ms against 35.72 and 33.92 ms for recipes alone. Each recipe-only process still incurred a median 485 or 477 ms wait after exit. The prepared launches left no trainer running.

## Wider comparisons

The [matched run](../.cache/rowfeed/matched.log) compared eight repeat rounds per workload in separate processes. Every launch checked its result and waited for descendants after timing the foreground. Ratios below are geometric means of per-workload median ratios. The [control calculation](../.cache/rowfeed/report.log) separates the single workload where the restoration route changed from the other eleven.

| Reference divided by rowfeed | Compute | Process |
|---|---:|---:|
| Frameword, all twelve | 1.177× | 1.075× |
| Frameword, eleven controls | 1.007× | 1.008× |
| Stock Python, all twelve | 13.365× | 3.441× |
| Bundled Python, all twelve | 13.654× | 3.471× |

Only five of the eleven controls improved through exit. The change in the aggregate comes principally from the graph workload, which went from 56.37 to 25.68 ms. Its completion count stayed at 11 while deoptimizations fell from 12 to one. Total waiting after twelve cold launches fell from 8.17 to 6.24 seconds. This cold observation used one preparation per release and workload.

The separate [standard suite](../.cache/rowfeed/compute.log) checked all results with four alternating pairs. It measured 13.48× compute and 3.43× through exit against stock on repeats. The long script's internal timer measured 19.74× cold and 15.81× on repeat. Repeat launches include cases that reused recipes without a ready typed pack.

The [external replay](../.cache/rowfeed/paired.log) used six orders per program, two releases with empty and prepared caches, stock Python and plain bundled Python. All 324 observations agreed on status, streams and output files. Against stock the new release measured 0.864× cold and 0.952× prepared. Against bundled Python it measured 0.889× and 0.981×. Against frameword the [ratios](../.cache/rowfeed/aggregate.log) were 1.002× and 1.037× with exploratory 95% intervals of 0.962–1.038× and 0.991–1.083× from resampling the nine programs. There is no clear general improvement on this panel. Waiting after 54 cold foreground exits totaled 38.71 seconds versus 38.06 seconds previously.

## Release checks

The [serial audit](../.cache/rowfeed/audit.log) matched 477 outputs from 159 applications, 168 recorded functions and 114 checks. All 98 resident programs retained [identical plan payloads](../.cache/rowfeed/payloads.log). The gains above occur inside Python-backed programs. They do not increase interpreter-free coverage.

Passed [243 native and manifest tests](../.cache/rowfeed/focused.log), [39 CLI cases](../.cache/rowfeed/typed.log), [32 packing and related cases](../.cache/rowfeed/packing.log) and [32 additional comparisons](../.cache/rowfeed/variants.log) with changed bindings, arguments and callbacks. Run one job at a time. Use the fork for the typed CLI and packing tests, rebuilding the adapter first. Use a new sibling cache directory and `tools/kernel_lab/verify_native_release.py --serial --baseline .cache/rowfeed --candidate .cache/<new>` for the next release.

An [independent two-argument probe](../.cache/rowfeed/twomatrix.py) matched stock in [30 launches](../.cache/rowfeed/twomatrix.log). It varied aliases, swapped inputs, shortened a row, used custom arithmetic and triggered overflow and type errors. Both exact-list inputs together enabled 20 typed completions. Replacing a single row on either side with a tuple during training retained the packed stencil for all 20 later calls.

## Next work

Two of the twelve compute programs found a recipe but still paid for discovery on repeat. Inspect whether an already completed single-call recipe can safely bypass discovery while allowing a future caller to become hot. Compare the cost of direct restoration, discovery, compilation and plain bundled startup. Keep the empty-cache behavior, later promotion, input edits and mixed trained packs under test. Separately, the word-count workload delivered only one trained outer backedge. Measure time in input construction and dictionary updates before extending any container lowering.

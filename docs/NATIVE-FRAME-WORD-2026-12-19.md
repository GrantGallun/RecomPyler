# Sharing typed frame writes | December 19, 2026

The Windows x64 candidate is [frameword](../.cache/frameword/final). The [archive check](../.cache/frameword/files.log) records SHA-256 `d088d013b93a2ac886f8376a2b53e1d61a02bd177ce29f4b907fc345072a1c40` and compares the packaged compiler files with the checkout. Preserve [warmrestore](../.cache/warmrestore/final) for comparison.

## Why this change

Four of nine ordinary external programs accounted for almost all detached training time. The [initial diagnostic](../.cache/traincost/trace.log) recorded completions and exits after each pack was prepared. In one case a 1.54 MB LLVM module generated 204 calls to `PyLong_FromLongLong` but the entry retired after 48 attempts. Other entries in the same pack completed tens of thousands of times. A second program had both 17 successful loop entries and two retired dispatch sites. Dropping whole packs or all methods with callbacks would have discarded working code.

The [typed emitter](../src/recompyler/ir/typed.py) now shares fixed-shape boxing, stack tagging and local replacement within each LLVM module. Individual values, dirty checks, Python allocations and releases stay at the original program points. The new helper builder also emits the existing cold iterator reconstruction paths. Each callback has one common failure exit before the frame hands ownership back to native code. Other callbacks have independent exits. There is no new admission rule, optimization level or cache format.

## Identical training inputs

The [capture script](../.cache/traincost/trace.py) saved local feedback before the detached worker removed it. The [replay](../.cache/traincost/ir.py) reconstructed the same four modules with the bundled Python in each release. The [baseline timings](../.cache/traincost/full.log) and [candidate timings](../.cache/frameword/replay.log) used normal optimization at level three. The candidate diagnostic also wrote the input IR to disk. These are single instrumented observations. Use the fresh-process measurements for elapsed-time conclusions.

| Measure over 13 lowered entries | Warmrestore | Frameword |
|---|---:|---:|
| LLVM input characters | 5,980,601 | 5,074,469 |
| Emitted object bytes | 580,536 | 491,312 |
| LLVM optimization, ms | 2,183 | 1,746 |
| Object emission, ms | 2,679 | 2,178 |
| Four replay jobs, ms | 6,499 | 5,383 |

The [static counts](../.cache/frameword/reach.log) found 724 call sites using 23 helpers across 10 entries. Seven entries used 44 shared reload exits. The totals count generated sites before optimization. They do not count dynamic instructions, successful calls or distinct Python functions. The [optimization level one experiment](../.cache/traincost/mid.log) reduced optimization time but left expensive object emission. [Local writes alone](../.cache/traincost/local.log) missed repeated boxes on stack exits. [Stack and local writes together](../.cache/traincost/word.log) also reduced the code in arithmetic helpers.

## Compute throughput

The [standard suite](../.cache/frameword/compute.log) checked every result with four alternating pairs per workload. Repeat geometric means over 12 workloads were 11.19× for computation and 3.30× through exit against stock. One workload began repeats without a ready pack. The separate long script measured 21.06× cold and 19.76× repeated inside the script.

The [matched run](../.cache/frameword/matched.log) rotated both releases and two plain interpreters over eight repeat rounds per workload with training drained between launches. The [raw measurements](../.cache/frameword/matched.json) include the cold preparation for each release. Total waiting after those 12 cold exits fell from 10.30 to 8.27 seconds. The differing plain interpreter timings between runs are one reason to compare releases within a run.

| Reference divided by frameword | Compute | Process |
|---|---:|---:|
| Stock Python | 11.501× | 3.214× |
| Bundled Python | 11.590× | 3.262× |
| Warmrestore | 1.015× | 0.994× |

The graph workload lost much of its cold advantage on repeat in both versions. Both [warmrestore](../.cache/frameword/warmrestore-05_dijkstra-stats.log) and [frameword](../.cache/frameword/frameword-05_dijkstra-stats.log) saw ten failed start attempts, ten successful backedge entries and two deoptimizations in graph construction. A successful backedge alone does not establish how much of the loop ran natively.

## External process comparison

The [first six rounds](../.cache/frameword/paired.log) suggested a 2.4% cold slowdown against warmrestore. A [second six](../.cache/frameword/reverse.log) swapped the two releases in the launch order. Together these cover 648 process observations across nine programs. Each round compared both releases cold and prepared, plus stock and plain bundled Python. Each cold launch started with its own empty cache. Streams, status and file observations matched. The driver waited for detached processes before the next launch.

The [combined results](../.cache/frameword/combined.log) use per-program medians across both orders, then a geometric mean across programs. Intervals come from 10,000 resamples of the nine programs with replacement. These are exploratory estimates on a small sample.

| Reference divided by frameword | Cold process | Prepared process |
|---|---:|---:|
| Stock | 0.897× | 0.987× |
| Bundled Python | 0.881× | 0.969× |
| Warmrestore | 0.998× (0.978–1.017) | 1.017× (0.991–1.048) |

Neither foreground comparison with warmrestore establishes a gain. Total waiting after the 108 cold processes fell from 89.11 to 75.57 seconds, a 15.2% reduction. The tree and parser programs won all 12 pairs each for post-exit waiting. The header processor won 11 and the fourth training job won five. The other five contributed less than a millisecond together. These waits measure elapsed time after foreground exit and exclude training that overlaps the foreground process.

## Why investigate mixed loop packs next

The [graph probe](../.cache/frameword/graph.py) compared the default trained cache with a fresh copy of the one shared stencil recipe each launch. The variant changed graph size, edge arithmetic and the source traversal. The [six-repeat medians](../.cache/frameword/graph.log) reproduced the difference through process exit.

| Input | Stock | Bundled | Trained | Recipe only | Recipe-only wait after exit |
|---|---:|---:|---:|---:|---:|
| Standard | 51.71 ms | 54.94 ms | 57.83 ms | 36.14 ms | 462 ms |
| Changed | 45.22 ms | 45.09 ms | 47.23 ms | 34.81 ms | 474 ms |

The [recipe control](../.cache/frameword/standard-recipes.log) recorded ten stencil hits. The [trained control](../.cache/frameword/standard-trained.log) had ten failed starts and ten completed backedge entries in that loop function. Copying just the recipe also triggered a new background job. Next find a general way to retain complete guarded loop entries alongside useful trained helpers. Check changed inputs, partial regions, true compiler wins and mixed packs before making any preference automatic.

## Correctness and deployment

The [final typed suite](../.cache/frameword/tier-final.log) passed all [109 collected cases](../.cache/frameword/tier-cases.log) in five sequential processes after rebuilding. Together with the cache, native and CLI selections below, 406 tests passed. The [final archive comparison](../.cache/frameword/files-final.log) confirmed the compiler source still matches both packaged copies.

The [serial audit](../.cache/frameword/audit.log) matched 477 outputs across 159 programs. All 168 function records and 114 checks matched. The same 98 programs were resident and their [plan payloads](../.cache/frameword/payloads.log) were byte-identical. These plans measure a separate execution path from the typed entries in the capture.

The [first typed suite](../.cache/traincost/tier.log) had 108 passes and one module publication failure. The [checkout signature](../.cache/frameword/before.log) was stale after editing the compiler. The loader refused to publish. Rebuilding the adapter [restored the match](../.cache/frameword/after.log). The same publication test passed on [warmrestore](../.cache/frameword/warmrestore-pub.log), [frameword](../.cache/frameword/candidate-pub.log) and [the rebuilt checkout](../.cache/frameword/reload.log). The latter rerun also passed the extended callback regression. No signature check was relaxed.

The [cache and entry tests](../.cache/frameword/cache.log) passed 37 cases. The [native suite](../.cache/frameword/focused.log) passed 228 and the [CLI subset](../.cache/frameword/typed.log) passed 32. The [independent dispatch trials](../.cache/frameword/variants.log) matched 32 cases with altered operands and call targets. The [automatic callback trials](../.cache/frameword/callbacks.log) matched 16 empty and prepared launches. Only the observer was selected there, so the [direct trials](../.cache/frameword/direct.log) also forced compilation of the caller for 16 comparisons with stock. The direct cases covered virtual strings, integer and float writes, deleted and rebound locals, a large integer and a raised exception.

## Reproduction

Use a fresh cache directory for each release. Run a single job at a time. Build with `python -I -B tools/build_release.py --out-dir .cache/<new>/final` before running module publication tests. Use `python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/frameword --candidate .cache/<new>`. Keep the existing baseline, captures and measurements intact. The diagnostics and replay scripts depend on the local Windows fork and trusted local fixtures. Use the candidate's own Python with `-I -B` for compiler replay, and stock Python for the launcher comparisons.

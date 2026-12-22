# Short calls in ordinary processes

December 19, 2026 · Windows x64 · CPython 3.14.4

[Shortcalls](../.cache/shortcalls/final/recompyler-0.2.0-win-amd64.zip) extends [callguard](NATIVE-CALL-COST-2026-12-19.md) to ordinary automatic launches. ZIP SHA-256 `92400649bc270020b199c013801699c457bf6fde8c821bb40faa09d761f95d75`. The [archive check](../.cache/shortcalls/files.log) verified the ZIP and compared six compiler modules with the checkout and unpacked copy.

## Why short loops paid for background compilation

The [runner](../src/recompyler/_run_training.py) can synthesize a hot start and backedge after a successful installation. This gives an eligible function an optimized entry on the next launch even if its first run completed without further monitoring. A sum of nine squares could trigger an entire detached compilation through this path. A wrapper could also install a function on an untaken branch.

Automatic runs now use the same bounded call probes and [first-traversal estimate](../src/recompyler/_stencil_ops.py) as private children. The decision precedes installation and synthetic feedback. Cache restoration and direct region discovery still run first. A known short range can defer once, leaving the exact code's pending plan and the caller's probe alive. Calls with unknown bounds stay eligible. Real starts and jumps still count for training. Explicit eager, asynchronous and disabled JIT modes retain their previous decisions.

## Whole processes on short inputs

The [phase probe](../.cache/shortcalls/phase.py) used 24 balanced orders of stock, bundled, callguard and shortcalls per script. Each CLI ran twice with its own initially empty cache. The driver waited for descendants between processes. It compared printed values after removing the two diagnostic timestamps. Times below are median milliseconds from process creation through exit. Savings use the median of paired differences. The repeat is a new process with whatever the first launch actually published.

| Script | Stock | Bundled | Callguard cold | Shortcalls cold | Paired saving | Cold wins | Repeat saving |
|---|---:|---:|---:|---:|---:|---:|---:|
| Empty control | 17.70 | 17.51 | 17.56 | 17.78 | −0.17 | 10/24 | −0.09 |
| Filtered list | 17.78 | 17.11 | 23.73 | 18.79 | 4.82 | 24/24 | 0.56 |
| Sum of squares | 19.54 | 19.27 | 30.04 | 20.39 | 9.45 | 22/24 | 3.34 |
| Branching wrapper | 18.44 | 17.86 | 24.31 | 19.31 | 5.46 | 23/24 | 4.39 |

The [raw samples](../.cache/shortcalls/4-24.json) record total, time to first timestamp, timed body, time after second timestamp, descendant wait and recipe count. The [medians](../.cache/shortcalls/phase.log) include a clock import before the first timestamp and printing after the second. On the sum, time to first observation moved from 16.34 to 16.63 ms, the body from 2.66 to 0.94 ms and the final interval from 10.38 to 2.77 ms. Post-exit waiting fell from 311.99 to 0.014 ms. Across all three short cases the 72 first launches went from 72 recipe files to zero. All three candidate cold medians still exceeded plain bundled Python. The empty control gives no evidence of a startup improvement.

## Correctness

Both new [regressions](../tests/test_native_oneshot.py) failed on callguard. The direct call installed immediately and the wrapper installed both branches. The new tests check the short call, a later large argument in a fresh launch followed by another short argument, and reuse in a third launch. The [monitor and admission selection](../.cache/shortcalls/tests.log) passed 42 tests and the [fork selection](../.cache/shortcalls/typed.log) passed 11, including expanded-call conversion, late feedback, import monitoring and warm promotion.

The [serial audit](../.cache/shortcalls/audit.log) matched 477 outputs, 168 function records and 114 checks. The same 98 of 159 programs stayed resident with [identical payloads](../.cache/shortcalls/payloads.log). The other 61 still used children.

The [negative-stride probe](../.cache/shortcalls/stride.py) calls the same function with 17, 950 and 2. Six rounds per mode matched stock on fresh and populated caches, including streams and generated files. [Default](../.cache/shortcalls/stride.log) took 28.18 ms cold and 22.74 ms cached against 18.68 ms stock. [Explicit native](../.cache/shortcalls/stride-native.log) took 30.48 and 23.70 ms against 17.64 ms stock. The longer second call still triggered training, leaving median waits of 334 and 311 ms. [Engine isolation and local linking](../.cache/shortcalls/engine.log) passed 170 tests.

## External applications

The [paired replay](../.cache/shortcalls/paired.py) ran the same nine external inputs with six orderings per application, alternating which CLI ran first. Stock and unmodified bundled Python ran in the same study. Each CLI got a private cache and a second launch after the trainer exited. All 324 process observations passed output and file checks. The [log](../.cache/shortcalls/paired.log) labels callguard as old and repeat, and shortcalls as cold and cached.

| Default launcher | Cold vs stock | Cached vs stock | Sum of 54 post-exit waits on cold runs |
|---|---:|---:|---:|
| Callguard | 0.886× | 0.955× | 45.45 s |
| Shortcalls | 0.892× | 0.977× | 44.97 s |

Bundled Python measured 0.995× against stock. That control differs substantially from the historical run. Use within-run comparisons. The [program-level comparison](../.cache/shortcalls/compare.log) measured geometric mean callguard time divided by shortcalls time at 1.007× cold and 1.023× cached. Six of nine program medians improved in each case. Resampling nine programs with replacement 10,000 times gave exploratory 95% intervals of 0.987–1.027× and 1.0004–1.053×. These intervals describe sensitivity to the program mix. Timing noise, a small sample and unchanged code on some routes limit attribution. The candidate beat bundled Python in one cold and three cached medians. There is no clear broad cold speedup.

## Reproduction and next work

Use a new sibling directory under `.cache` and keep existing results. Build with `python -I -B tools/build_release.py --out-dir .cache/<candidate>/final`. Set `RECOMPYLER_TEST_LAUNCHER` to the new executable for the admission and engine tests. Run `tools/kernel_lab/verify_native_release.py --serial` against the previous verified directory. The local measurement scripts expect callguard and their own directory. Copy them before running `phase.py 24 final`, `paired.py default` and `compare.py` with isolated stock Python. Use [profile_native_process.py](../tools/kernel_lab/profile_native_process.py) for the stride case with and without `--native`.

Next separate the cost of synthetic feedback from actual hot starts and backedges on larger and repeated traversals. Compare the existing native entry against a trained entry in fresh processes. Preserve later promotion, changed arguments, cache invalidation and the observed long-loop benefit. Do not infer profitability from a program's identity or a single completion.

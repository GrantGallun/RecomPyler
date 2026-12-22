# Restoring completed helpers in new processes

December 19, 2026 · Windows x64 · CPython 3.14.4

[Warmrestore](../.cache/warmrestore/final/recompyler-0.2.0-win-amd64.zip) follows [tripbatch](NATIVE-TRIP-BATCH-2026-12-19.md). ZIP SHA-256 `0e88ae409e8af30eb34160bd6c7eb8d6cfc8913eef8e4f2e0e6ddfdacbc6a50a`.

## Why native completions disappeared

The [original trace](../.cache/warmentry/base.log) on the unchanged external matrix application recorded 14,250 native completions on an empty cache. The next process loaded just one typed entry. It made 64 attempts, completed 22 and deoptimized 42 times before retirement. The caller had no larger trained entry. A fresh process seeded with only two shared stencil recipes reached 14,250 completions again. It still paid for discovery. The [isolated site replay](../.cache/warmentry/trial.log) attributed 2,400 completions to a scalar table lookup and 11,850 to a numeric list helper.

An independent program reproduced the problem with a numeric table, a list helper and a separate hot checksum. Only the checksum completed natively on the warm launch. [Both versions](../.cache/warmentry/red.log) failed the original retention check, including the version that installs a partial comprehension in the caller.

## One set of call sites

[Discovery and training](../src/recompyler/_run_training.py) now pass the caller through recursive helper installation. Avoid rearming a caller already handled by a native region. Existing layout selection still handles packed records, vector execution, alternate signatures and other representation requirements. The same site table now accommodates a minimum number of successful calls for helpers that depend on Python objects or have no backedge for typed training. This uses the ordinary sampling budget and requires a staged recipe. Only entries that reach their minimum can displace a training location.

The [first preview](../.cache/warmentry/compare-preview.log) recovered both helpers but still repeated discovery on every launch. On the 80-iteration sample the median rose from 82.08 to 92.90 ms. Restoring more native work was insufficient.

When all active stencils have repeated completions and a staged or previously restored recipe, the foreground can now publish the same caller and target pairs without starting an LLVM worker. This path requires no other training job and no fixed Tier 0 or fused NumPy entries. An unused speculative region does not force discovery. The existing empty-module manifest covers the layout file stamp. The previous discovery marker still takes precedence. Incomplete coverage keeps the discovery route when no typed job remains.

The [repair regression](../.cache/warmentry/focused.log) exposed an important distinction. A direct local restore has no pending shared-cache record. Recording a successful restore in the site table, regardless of storage source, allows publication again after damage to the layout file. An application can also shadow a builtin after a recipe was loaded. The [tests](../tests/test_native_oneshot.py) compare results to stock and check actual native hits separately from successful loads.

## Verification

The [portable build](../.cache/warmrestore/build.log) passed isolated package, SIMD, engine and fallback smoke checks. The [archive check](../.cache/warmrestore/files.log) verified the ZIP and compared seven Python modules with the checkout and unpacked release. The [focused tests](../.cache/warmrestore/focused.log) passed 228 cases. The [typed selection](../.cache/warmrestore/typed.log) passed 32. The [independent replay](../.cache/warmrestore/variants.py) matched all [32 fresh processes](../.cache/warmrestore/variants.log) against stock Python. It exercised empty data, changed types, callbacks, shadowed globals, rebinding and errors in both CLI modes with caching enabled and disabled.

The [serial audit](../.cache/warmrestore/audit.log) preserved 477 output comparisons, 168 function work records and 114 checks. All 98 resident programs had [identical payloads](../.cache/warmrestore/payloads.log). The other 61 still require Python children. The external example still uses Python for its caller.

## Prepared processes

The [focused replay](../.cache/warmrestore/compare.py) checked the external source hash and generated strategy file as well as the process output. The diagnostic launches used entry statistics. Timings below used separate processes without statistics in 12 shuffled rounds per input. Both releases were trained with the original 80 iterations. A third CLI lane started from the baseline's shared recipes in a separate cache and retained its own subsequent state. Each launch waited for descendants before the next process. The table gives [median milliseconds](../.cache/warmrestore/compare.log) through exit.

| Iterations | Stock | Bundled | Tripbatch | Recipe control | Warmrestore | Wins vs tripbatch |
|---|---:|---:|---:|---:|---:|---:|
| 80 | 72.24 | 72.60 | 74.42 | 80.59 | 75.20 | 5/12 |
| 400 | 156.06 | 164.13 | 186.10 | 182.62 | 171.56 | 10/12 |

The final diagnostic retained 14,250 completions on the repeat using two recipes. The launch no longer started a detached trainer. Post-exit wait on the single cold diagnostic fell from 325.77 to 0.02 ms. On the [paired timings](../.cache/warmrestore/case-final/times.json) the median change against tripbatch was a 0.52 ms loss at 80 and an 8.62 ms saving at 400. Against the recipe control the median savings were 6.09 and 9.26 ms. Both candidate medians still exceeded the two plain interpreters. More completions did not establish a win at the original input size.

## Nine external applications

The [full replay](../.cache/warmrestore/paired.py) used six orders per application. Stock, bundled, tripbatch cold and repeat, and warmrestore cold and repeat gave 324 process observations. Exit status, both streams and generated files matched. The [summary](../.cache/warmrestore/paired.log) reports geometric means of per-program median ratios. The cold cache is initially empty. The repeat starts in a fresh process with the cache prepared by that round's cold launch.

| Default CLI | Cold vs stock | Repeat vs stock | Total wait after 54 cold exits |
|---|---:|---:|---:|
| Tripbatch | 0.888× | 0.948× | 46.27 s |
| Warmrestore | 0.884× | 0.953× | 44.36 s |

Plain bundled Python measured 1.010× against stock. The [paired comparison](../.cache/warmrestore/aggregate.log) gave 0.995× cold and 1.006× cached against tripbatch. Resampling nine whole applications with replacement 10,000 times gave exploratory 95% intervals of 0.966–1.028× and 0.964–1.043×. These results show no clear general speedup. The [raw data](../.cache/warmrestore/full-default.json) show the matrix application's six post-exit waits falling from 1,801 ms in total to 0.12 ms. The remaining wait comes almost entirely from four other programs. The largest accounted for 18.70 seconds and still ran slower than bundled Python on the repeat.

## Reproduction and next investigation

Keep both releases intact and use a new sibling directory for each build. Run one job at a time. Use `tools/kernel_lab/verify_native_release.py --serial` for the candidate, with the previous verified directory as baseline. Copy the local [focused comparison](../.cache/warmrestore/compare.py), [external replay](../.cache/warmrestore/paired.py) and [aggregation](../.cache/warmrestore/aggregate.py) before rerunning with arguments `final`, `default` and no arguments respectively. They depend on the local external fixtures.

The [process profiler](../tools/kernel_lab/profile_native_process.py) now accepts `--recipes-only`. It copies just shared recipes immediately after the cold trainer exits, into a separate cache for each round. It alternates repeat order. The new control checks stream and file hashes against stock as usual. The [ordinary](../.cache/warmrestore/probe.log) and [explicit native](../.cache/warmrestore/probe-native.log) probes each copied three recipes per round. The [original mode](../.cache/warmrestore/probe-default.log) retains its four lanes. Recipe count measures records available, not native execution.

Next inspect which typed entries actually run after costly training. Separate planner time, warm binding, useful work and deoptimization. Determine whether the shared compiler can screen out unproductive entry points while preserving helper bindings, delayed promotion and the important compute wins. No file name, workload signature or measured timing belongs in the decision.

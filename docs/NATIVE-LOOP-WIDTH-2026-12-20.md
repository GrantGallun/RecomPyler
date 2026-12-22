# Keep narrow starts and recover wide loops

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Loopwidth](../.cache/loopwidth/final/recompyler-0.2.0-win-amd64.zip) uses the [Longslots width observations and guarded integer slots](NATIVE-INTEGER-WIDTH-2026-12-20.md) with a different entry decision. [Archive verification](../.cache/loopwidth/verified.log) recorded SHA-256 `41d084d9d4c85a9cec85fd81a4cdea0209c716f0103f9936edc8e1d54c2a0b69`. The reference is [Callproof](NATIVE-TRAINING-EVIDENCE-2026-12-20.md). Both local packages are independent of the current checkout.

## Entry selection

The first wide candidate kept a boxed start after seeing large integers. The same function used with small inputs later took nearly twice as long. Two new entry bodies per program counter would cost more compilation and require a dispatch decision. This version uses the two kinds of entry the ordinary compiler already emits.

1. The [entry planner](../src/recompyler/ir/typed.py) defers a trained, cached start with a reachable loop and a wide local hint. It emits loop entries first using all available feedback. All the existing profitability and reachability checks apply.
2. Each loop header in the start region must have a successfully lowered backward jump. Several branches can jump to the same header. The first implementation also required every branch to have been hot. The [first launcher test](../.cache/widthloop/focus.log) exposed a cold branch where only the other jump had been observed. The current check groups branches by destination. A cold unregistered jump still runs through Python.
3. With recovery available, the planner copies the feedback map and drops only that function's width markers. It uses this alternative for the start if it removes a generic operation, covers the original region and successfully lowers. If it fails, the original plan can still supply a start. The original width profile remains part of the training key. The published entry order, object format and dispatch ABI stay the same.
4. Small inputs retain checked machine arithmetic. An overflow exits at the failing operation with stack and locals materialized. Python continues there. The next registered jump can execute the remaining loop using exact integer objects. Each dispatch site retains its own retirement counters. Long stretches of wide input can retire the narrow start within a process. A new process gets another chance to use it.

[Direct tests](../tests/test_typed_wide_feedback.py) run the same loop with and without a trained backward jump. The loop updates an external counter before arithmetic. On overflow after 30 items, each iteration counts exactly once. With the jump, one narrow exit and one loop completion handle the wide call. Without it, the original boxed start completes. The [CLI test](../tests/test_typed_run_cli.py) changes inputs after publication, checks native starts on small calls after either seed and checks a loop entry on wide calls after wide training. The [focused run](../.cache/loopwidth/focus.log) passed all ten cases.

## Native work and width changes

[The 12 probes](../.cache/loopwidth/probes.log) compared output to stock Python on a fresh launch and two populated launches per release. In the final repeat, ten wide inputs made 50,500 calls. Loopwidth finished 50,495 via loop entries and five via starts, with 203 start exits and ten retired starts. The two controls completed 11,000 starts with no exits. These figures distinguish finishing a loop from eliminating all interpreter work. [Changed inputs](../.cache/loopwidth/late.log) matched in 180 runs including custom operators, altered containers and exceptions. On the product profile, four of 80 matching calls finished at the start and the other 76 finished at a loop entry.

[The width-switching run](../.cache/loopwidth/mixed.json) used four independent caches, a single script, command-line shifts 0 and 118 and 12 rotating populated launches per cell. All stdout hashes matched stock Python. Cycles are foreground process cycles in millions.

| Training | Use | Callproof ms | Loopwidth ms | Callproof cycles | Loopwidth cycles |
|---|---|---:|---:|---:|---:|
| Small | Small | 17.02 | 16.26 | 72.93 | 71.58 |
| Wide | Small | 17.16 | 16.52 | 72.62 | 71.95 |
| Small | Wide | 52.87 | 51.90 | 238.08 | 237.35 |
| Wide | Wide | 52.31 | 48.23 | 236.83 | 217.38 |

The large wide-to-small penalty disappeared. The reverse direction still lacks a wide profile and can lose native coverage. The small time difference there is weak evidence of a gain.

## Verification

The [serial release audit](../.cache/loopwidth/audit.log) matched all 477 outputs, 168 function records and 114 checks against Callproof. [Worker residency](../.cache/loopwidth/all_apps.json) stayed at 145 of 159. The [CLI](../.cache/loopwidth/cli.log), [backend](../.cache/loopwidth/backend.log) and [typed](../.cache/loopwidth/tier.log) suites passed 33, 175 and 115 tests respectively. These 323 selected tests include the focused cases. [Seven ordinary application repeats](../.cache/loopwidth/entries.log) retained the 66 earlier entry records, with 151,206 attempts, 805 deoptimizations and 36 retirements.

## Independent unfiltered loops

The [six additional programs](../.cache/loopwidth/hold.py) were written separately from the filters. Each has its own fresh cache and eight rotating, uninstrumented repeat launches per runtime per input. A separate instrumented run checked entry behavior. The [records](../.cache/loopwidth/hold.json) include process time, wait and stdout hashes, checked against stock. Times below are repeat medians in ms for the initial input. The range product uses only length. There was other machine activity, so use these small samples as diagnostics.

| Computation | Stock | Bundled | Callproof | Loopwidth | Observed behavior |
|---|---:|---:|---:|---:|---|
| Sum of squares | 60.84 | 58.95 | 61.64 | 58.58 | Both typed sites retired |
| Adjacent differences | 56.65 | 50.92 | 54.28 | 51.11 | Both sites retired |
| Subtraction with visible counter | 55.88 | 53.53 | 60.48 | 39.35 | 3,800 loop completions in Loopwidth |
| Two sequential loops | 75.51 | 77.88 | 79.24 | 72.09 | Both installed sites retired |
| Range product | 47.63 | 46.89 | 64.80 | 65.14 | [Cold stencil](../.cache/loopwidth/hold/product/loopwidth/obs_0.log), no typed entry |
| Weighted sum | 55.80 | 56.43 | 54.51 | 60.90 | Both sites retired |

Each of the five width-dependent programs subsequently completed all 3,800 small starts on both releases. Only the counter case gained native coverage on wide data. Small elapsed differences on retired or absent entries are not evidence of a compiler gain.

## Ordinary process measurements

The [driver](../.cache/loopwidth/matrix.py) ran four rounds per input with rotating and reversed order. Each round included three stock and three bundled launches, plus one fresh and three populated launches for each release with independent cache roots. The 1,064 [measurements](../.cache/loopwidth/matrix.json) used no stats flags. The driver checked stderr, exit status, stdout hashes and the working tree of the input. The following [summary](../.cache/loopwidth/analyze.log) reports median foreground times in milliseconds, and total wait for descendants after the four fresh runs in seconds. C denotes Callproof and L denotes Loopwidth.

| Input | Stock | Bundled | C fresh | L fresh | C repeat | L repeat | C wait | L wait |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tree | 178.00 | 155.99 | 160.55 | 175.31 | 149.88 | 165.19 | 8.40 | 9.14 |
| psro | 82.29 | 68.42 | 86.61 | 83.89 | 67.51 | 64.92 | 3.17 | 3.20 |
| _cpp_embed_headers | 59.30 | 55.02 | 70.34 | 66.13 | 58.28 | 56.83 | 4.24 | 4.16 |
| yaml | 57.62 | 42.30 | 63.70 | 50.64 | 43.11 | 46.02 | 3.17 | 3.10 |
| deltablue | 36.19 | 33.17 | 55.87 | 57.44 | 33.27 | 34.12 | 20.31 | 20.36 |
| barnes_hut | 42.48 | 46.47 | 59.71 | 57.32 | 44.09 | 42.88 | 15.35 | 15.96 |
| meteor | 92.60 | 89.36 | 105.66 | 107.68 | 98.89 | 91.74 | 7.26 | 7.29 |
| arith | 24.10 | 23.08 | 34.53 | 37.80 | 24.75 | 24.33 | 1.55 | 1.57 |
| wideadd | 55.97 | 54.77 | 66.83 | 65.74 | 58.30 | 60.16 | 1.53 | 1.65 |
| widesub | 56.71 | 52.82 | 67.88 | 65.08 | 57.65 | 56.39 | 1.44 | 1.48 |
| wideprod | 56.45 | 56.30 | 67.12 | 75.01 | 64.52 | 54.83 | 1.47 | 1.51 |
| widefold | 104.41 | 99.56 | 111.94 | 116.89 | 110.74 | 96.95 | 1.68 | 1.85 |
| partial | 60.24 | 59.04 | 76.08 | 62.65 | 60.69 | 63.56 | 1.55 | 1.71 |
| index | 60.58 | 57.85 | 84.64 | 79.33 | 63.26 | 53.66 | 1.63 | 1.79 |
| offset | 64.91 | 58.17 | 73.87 | 75.30 | 61.62 | 60.54 | 1.56 | 1.72 |
| copied | 68.15 | 62.13 | 72.01 | 72.73 | 64.44 | 62.86 | 1.63 | 1.72 |
| transient | 41.96 | 40.08 | 49.27 | 52.44 | 40.33 | 37.94 | 1.55 | 1.67 |
| narrow | 42.06 | 41.03 | 51.76 | 51.62 | 19.74 | 19.25 | 1.58 | 1.56 |
| unused | 45.37 | 42.79 | 51.44 | 52.00 | 19.71 | 22.55 | 1.68 | 1.72 |

Geometric means of the ratios of input medians. Larger than one favors Loopwidth.

| Group | Fresh vs C | Fresh vs stock | Fresh vs bundled | Repeat vs C | Repeat vs stock | Repeat vs bundled | Wait C to L, seconds |
|---|---:|---:|---:|---:|---:|---:|---:|
| Seven applications | 1.033 | 0.880 | 0.792 | 0.997 | 1.095 | 0.986 | 61.90 to 63.21 |
| Ten wide inputs | 0.998 | 0.828 | 0.787 | 1.054 | 1.035 | 0.985 | 15.58 to 16.67 |
| Two controls | 0.996 | 0.843 | 0.809 | 0.947 | 2.097 | 2.011 | 3.26 to 3.29 |

The wide family benefited on repeat versus Callproof. Bundled Python remained slightly faster on that group and the seven applications. Extra background cost remains visible on the changed wide cases. With only four fresh launches and fluctuating load, avoid attributing small changes to the compiler.

## Paired checks and diagnosis

[Further fresh and repeat runs](../.cache/loopwidth/controls.log) alternated two releases over 12 new roots per release per input. Repeat paired median speed ratios for wide addition, product, transient width and small inputs were 1.036, 1.116, 1.046 and 0.999. The product used fewer foreground cycles in all 12 pairs. Its median cycle ratio was 1.151. Across the [seven earlier applications](../.cache/loopwidth/repeat.log), 24 populated pairs per input gave mixed ratios from 0.921 to 1.112 in time and 0.969 to 1.060 in cycles.

The [independent counter](../.cache/loopwidth/paired_hold.log) won 24 of 24 alternating populated pairs for time and cycles. Elapsed medians were 34.36 and 25.69 ms. The paired ratio was 1.338 for time and 1.350 for cycles. Squares and weighted sums were at cycle parity. These are separate timing sessions with different system activity. Compare within pairs.

[New snapshots](../.cache/loopwidth/observe.log) and [offline replay](../.cache/loopwidth/attribute.log) distinguish missing feedback from a lowering limitation. Of the five width-sensitive inputs, only the counter recorded large locals. The worker selected a start and at least one loop site in each. Forcing only the accumulator hint in memory enabled 500 full completions on each of the four misses. These are direct calls without the cached start split. No modified evidence was published.

| Input | Plain Python ms | Original plan after retirement ms | Forced hint ms |
|---|---:|---:|---:|
| Squares | 2.529 | 3.453 | 3.056 |
| Adjacent differences | 2.917 | 3.228 | 2.016 |
| Two loops | 4.581 | 4.092 | 4.429 |
| Weighted sum | 4.125 | 3.522 | 2.585 |

Next distinguish actual hot jumps from synthetic jump counts after a first-tier miss. [Exit training](../src/recompyler/_run_training.py) can seed the last backward jump after monitoring was disabled. Such a record does not prove a frame was sampled. Capture evidence where the first tier actually leaves a wide operation, or rearm bounded observation on real misses. Keep unrelated index values narrow. The weighted replay propagated width to its range index. Use adjacent differences and the weighted sum as independent checks and retain the squares and two-loop costs as counterexamples.

The checkout received the [worker changes](NATIVE-OPCODE-COVERAGE.md) after this build, while timing was in progress. An [archive recheck](../.cache/loopwidth/recheck.log) found the same ZIP digest and a changed checkout file at `_native_link.py`. All measurements on this page use the earlier packaged Loopwidth. Verify the combined sources separately.

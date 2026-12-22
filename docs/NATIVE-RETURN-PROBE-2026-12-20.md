# Recover integer widths after missed first-tier calls

December 20, 2026 · Windows x64 · CPython 3.14 PGO

The [Returnprobe package](../.cache/returnprobe/final/recompyler-0.2.0-win-amd64.zip) extends [the combined worker and ordinary compiler release](NATIVE-COMBINED-151-2026-12-20.md). [Archive digest](../.cache/returnprobe/verified.log) `a1b6f592174b8295706badc67e241909c0b02a851b2e84aa244aa35cd40ac703`. The change is to ordinary exit training and typed representation analysis.

## How observations went missing

The [earlier replay](NATIVE-LOOP-WIDTH-2026-12-20.md) showed that four loops could complete with wide accumulator hints. All four lacked those hints in real caches. A [local diagnostic](../.cache/reobserve/trace.py) logged the actual event counts before exit training inserted synthetic locations. The [original sample](../.cache/reobserve/entry.log) showed the first tier dispatched 3,800 calls and completed zero for each loop. Monitoring had already stopped after one caller observation. There were no real starts or backedges in the training counts. The one program with a visible counter reached the real jump threshold before installation and captured two large locals.

A [one-return trial](../.cache/reobserve/once.log) held the bounded caller observation open through 16 declines. The next normal Python return recovered the wide accumulator in all four missed programs. The remaining 3,799 calls still reached the dispatcher. The trial used in-memory instrumentation and is excluded from timings.

## Implementation

- [Training](../src/recompyler/_run_training.py) shares a count of dominant misses between the caller, deferral and final training decisions. Python starts and dispatch misses can overlap. Take the larger count and use it only when it exceeds completed calls. Successful layouts keep their original fast path.
- A caller that sees a first-tier function with loop edges and dominant misses can keep the existing CALL callback until the threshold. The existing cap of 64 callbacks per caller remains. The probe requires a matching code reference, a sampling adapter, at most 64 locals and no previous wide sample. It does not enable global monitoring.
- At the threshold, add PY_RETURN for this function on the run's tool only. On a normal return remove the bit, merge the live width mask and leave all other tool events alone. The watched invocation can run under Python. An exception can leave the observation pending until the next normal return or tool cleanup. The code identity stays marked so it cannot repeatedly arm the probe during this run.
- The synthetic training entry for an uncovered function with wide locals offers all modeled backward jumps to the planner. The entries identify possible recovery points. Only real dispatch statistics count executions. The [typed compiler](../src/recompyler/ir/typed.py) still requires a usable wide entry for each reachable loop header before selecting a narrow start. This preserved all small starts in the two-loop case.
- The same value-source graph that follows wide arithmetic now isolates indices produced by specialized range iteration. Only single-source transfers inherit that exclusion, and a direct width sample takes precedence. This keeps range copies available to checked narrow operations without inferring a bound on a product or sum.

## Failed trial retained for diagnosis

The [first build](../.cache/returnwidth/observe.log) recovered four loops but lost the counter. A new helper had moved sampling one frame beyond the adapter's three-frame search. The [counter timing](../.cache/returnwidth/paired_hold.log) went from 29.89 to 38.12 ms. The final code calls the adapter directly from the existing event path and shares only the mask merge. The [CLI tests](../tests/test_typed_run_cli.py) check both normal and exceptional observations as well as the real jump path with one visible update per element. The [planner tests](../tests/test_typed_wide_feedback.py) cover range copies and precedence of direct observations.

## Recovery and timing

[Instrumented launches](../.cache/returnprobe/hold.log) compared stock, bundled Python, the combined release and Returnprobe with fresh and populated caches. [New snapshots](../.cache/returnprobe/observe.log) independently reproduced the routes. Each of the four formerly missed inputs and the original counter completed 3,800 loop entries after 16 start exits. This adds 15,200 loop completions across four inputs. All five subsequent small-input runs had 3,800 clean starts apiece. The range product remained outside the typed cache. These are functions in Python child processes.

[Paired measurements](../.cache/returnprobe/paired_hold.log) used the populated caches and 24 alternating orders per wide input, without stats flags. Times are process medians. Speed and cycle ratios are medians of paired ratios against the combined release. Larger than one favors Returnprobe.

| Input | Previous ms | New ms | Speed | Time wins | Cycle ratio | Cycle wins |
|---|---:|---:|---:|---:|---:|---:|
| Adjacent differences | 42.05 | 36.50 | 1.167 | 23 | 1.192 | 23 |
| Weighted sum | 38.59 | 35.86 | 1.051 | 16 | 1.063 | 20 |
| Sum of squares | 39.17 | 39.05 | 1.006 | 13 | 1.015 | 15 |
| Sequential loops | 47.51 | 48.32 | 1.015 | 13 | 1.030 | 16 |
| Counter control | 29.88 | 30.31 | 0.987 | 11 | 0.987 | 11 |

Adjacent differences showed the strongest gain. Squares, the counter and sequential loops were near parity under variable system load.

## Correctness and broader coverage

[Serial comparison to the combined release](../.cache/returnprobe/audit.log) matched 477 outputs, 168 function records and 114 checks. All 151 worker residents were retained. [Source verification](../.cache/returnprobe/source_check.log) compared 283 source files in the ZIP, extracted package and checkout. The [CLI suite](../.cache/returnprobe/cli.log) passed 36 selected tests and the [backend, cache and worker suites](../.cache/returnprobe/backend.log) passed 259. The [replay](../.cache/returnprobe/attribute.log) now sees a real accumulator on all five relevant profiles and both jumps in the sequential loop. The range index in the weighted sum is absent from the wide slots.

The [twelve earlier probes](../.cache/returnprobe/probes.log) retained the ten wide and two control outcomes. The [changing input comparisons](../.cache/returnprobe/late.log) matched in 180 launches. [Five additional programs](../.cache/returnprobe/extra.py) used separate wide, throwing and small cache seeds followed by 13 launches per seed and runtime, including alternating inputs, negative numbers, large magnitudes, floats, exceptions and operator overrides. [All 780 launches](../.cache/returnprobe/extra.log) produced the expected output. A wide-trained dot product, lagged product and two reductions each finished 1,400 loop entries on the matching repeat. The earlier package retired the corresponding sites. In the throwing profile each of these three loops encountered four expected exceptions without retiring its loop entry.

The [shift comparison](../.cache/returnprobe/mixed.log) still distinguishes representation choice from foreground performance. The wide-trained small run took 21.52 vs 20.87 ms on the prior package. The wide-trained wide run took 63.31 vs 58.36 ms, with 269.50 vs 263.38 million foreground cycles. Both builds already completed the wide loop. This session showed system load fluctuations and this comparison does not establish a gain.

## Whole-process comparison

The [process driver](../.cache/returnprobe/matrix.py) rotated and reversed the order over four rounds per input. In each round, stock and bundled Python ran three times each. The prior package and Returnprobe each used one fresh and three populated launches in a separate cache root. The [672 measurements](../.cache/returnprobe/matrix.json) checked stdout hashes, stderr, exit status and the working files. No stats flags. The [analysis](../.cache/returnprobe/analyze.log) reports median foreground milliseconds. Wait columns are totals in seconds spent waiting for descendants after the four fresh launches. P denotes the prior combined release and R denotes Returnprobe.

| Input | Stock | Bundled | P fresh | R fresh | P repeat | R repeat | P wait | R wait |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tree | 144.93 | 146.83 | 159.16 | 160.10 | 151.07 | 156.40 | 7.61 | 8.07 |
| psro | 81.43 | 55.97 | 76.26 | 80.12 | 59.60 | 66.11 | 2.91 | 2.82 |
| _cpp_embed_headers | 53.46 | 46.35 | 64.42 | 71.04 | 54.05 | 51.62 | 3.93 | 3.87 |
| yaml | 49.58 | 38.04 | 63.38 | 50.18 | 40.06 | 39.87 | 2.96 | 3.00 |
| deltablue | 37.60 | 37.97 | 53.70 | 59.53 | 35.07 | 34.77 | 19.97 | 20.31 |
| barnes_hut | 39.04 | 40.56 | 56.14 | 55.30 | 41.39 | 43.62 | 16.58 | 15.86 |
| meteor | 96.83 | 88.19 | 122.82 | 116.31 | 96.80 | 101.07 | 8.21 | 8.77 |
| squares | 40.17 | 40.26 | 59.18 | 62.75 | 42.31 | 45.83 | 1.58 | 2.24 |
| pairs | 43.83 | 45.31 | 59.77 | 57.93 | 43.88 | 35.51 | 1.60 | 1.70 |
| counted | 45.48 | 38.25 | 70.73 | 65.42 | 32.59 | 34.41 | 2.39 | 2.34 |
| double | 55.77 | 51.97 | 63.34 | 64.70 | 51.63 | 53.86 | 1.68 | 2.21 |
| skew | 42.02 | 41.98 | 61.05 | 58.97 | 43.66 | 41.01 | 1.56 | 1.74 |

Geometric means of the ratios of per-input medians. Larger than one favors Returnprobe. The four changed inputs are a subset of the five independent loops.

| Group | Fresh vs P | Fresh vs stock | Fresh vs bundled | Repeat vs P | Repeat vs stock | Repeat vs bundled | Wait P to R, seconds |
|---|---:|---:|---:|---:|---:|---:|---:|
| Seven earlier applications | 1.007 | 0.822 | 0.732 | 0.975 | 1.045 | 0.930 | 62.17 to 62.68 |
| Five independent loops | 1.013 | 0.730 | 0.700 | 1.020 | 1.087 | 1.042 | 8.80 to 10.22 |
| Four changed inputs | 0.997 | 0.739 | 0.732 | 1.039 | 1.035 | 1.026 | 6.41 to 7.88 |

An [additional eight fresh and repeat pairs](../.cache/returnprobe/controls.log) per loop measured median paired repeat ratios of 1.129 for adjacent differences and 1.086 for weighted sums. Their foreground cycle ratios were 1.144 and 1.103. The two-loop input added a recovery body. Its fresh median background wait rose from 376 to 511 ms and its repeat cycle ratio was 0.984. Extra coverage carries a real training cost. Fresh launches were slower than either Python reference on the changed group.

## Decision after additional controls

[Replaying the seven applications](../.cache/returnprobe/entries.log) with fresh profiles matched all 66 entry records, including 151,206 attempts, 805 deoptimizations and 36 retirements. [Twenty-four alternating pairs per program](../.cache/returnprobe/repeat.log) produced geometric means of paired median ratios of 1.004 for time and 1.004 for foreground cycles. The aggregate slowdown in the first four rounds did not repeat. There is no clear general application gain.

[Additional rotating launches](../.cache/returnprobe/extra_pairs.log) on the five newer programs used 16 runs per build and mode with wide-trained caches. The dot and lagged products had repeat speed ratios of 1.055 and 1.095 on wide inputs. The two-reduction case measured 0.973. The [route trace](../.cache/returnprobe/extra_stats.log) showed the plain sum already completed all 1,400 calls in the first tier.

The early-return loop exposed a remaining problem. Wide inputs returned on the first item, so [the loop entry never ran](../.cache/returnprobe/extra/short/wide/returnprobe/wide.log). In the switching control the first 200 calls used wide inputs, the next 1,000 used small inputs and the last 200 used wide inputs. After 16 wide calls retired the narrow start, the [1,000 small loop entries](../.cache/returnprobe/extra/short/wide/returnprobe/switch.log) used wide arithmetic. Time rose from 19.62 to 21.94 ms. The paired time and cycle ratios were 0.840 and 0.829. Keep this package as an experiment. The follow-up requires evidence of a real backward jump in the watched invocation.

The checkout also received concurrent [standalone bytecode work](NATIVE-BYTECODE-IMPLEMENTATION.md) during measurement. A [pre-rebuild test](../.cache/returnprobe/gate.log) passed the new observation tests but failed three warm entry assertions after compiler inputs changed. Verify the combined package and new adapter before using these results.

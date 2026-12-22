# Record intermediate integer widths at taken jumps

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Local archive](../.cache/latchwidth/final/recompyler-0.2.0-win-amd64.zip) · [Source manifest](../.cache/latchwidth/source-state.json) · [LoopGroup baseline](NATIVE-LOOP-GROUP-2026-12-20.md)

SHA-256 `6b4d5f7679140caa52abdb28f6c70c1e19f8e2763e6c174330e7077f5f907e58`

## The missing observation

Two reductions can accumulate large integers and still return zero. The [previous replay](../.cache/loopgroup/why.log) showed the accumulator wide at the first backward jump of both loops and small at return. Adding only the missing jump to the profile left the native completion count at zero. In [two regression cases before this change](../.cache/latchwidth/before.log), the first loop had no trained recovery and the second retired after 16 misses. One case throws an exception on the watched call.

The [training monitor](../src/recompyler/_run_training.py) retains the existing dominant-miss trigger and caller limit. It reads the adapter's exact-integer mask directly in the existing jump callback, once per distinct backward jump site. A normal return after a jump merges the observations with the final mask through the same helper used by ordinary sampling. This handles a large value that shrinks before return and one that only grows after many iterations. There is no additional monitor event or per-iteration counter. The [adapter](../src/recompyler/ir/_fork_entry_native.c) checks at most 64 optimized locals and reports exact Python integers with more than two base-2³⁰ digits.

The pending observations belong to a code object. A failed invocation can leave a sample pending for a later normal return, and an uncompleted observation is discarded at tool cleanup. A return before any observed backward jump does not supply width. The profile is a representation hint. Existing exact-type checks, overflow recovery, small-value starts and per-entry retirement still apply. The wire format and execution ABI are unchanged.

## Independent process checks

The [first focused run after the change](../.cache/latchwidth/focus.log) passed both cancellation cases and the five existing controls. The [packaged source check](../.cache/latchwidth/source_check.log) verified 287 files against the archive, its extraction and the checkout. The [build](../.cache/latchwidth/build.log) also ran its isolated smoke checks.

The [seven previous programs](../.cache/latchwidth/cross.py) matched [392 outputs](../.cache/latchwidth/cross.log) in stock Python, bundled Python, LoopGroup and the new build. The while program gained 1,200 successful loop completions on the full input and 1,200 after skipping the first loop. Its two entries share one payload and the module grew from 13,766 to 18,994 bytes. The mixed list and range program gained 1,200 completions when skipping the first loop. The full run had 1,200 successful loop entries in both releases. Its previously retiring second entry now has zero attempts on that input.

The [six new programs](../.cache/latchwidth/cancel.py) matched [552 outputs](../.cache/latchwidth/cancel.log). Cases include arithmetic callbacks, exceptions, transient large values, negative inputs, empty inputs, 588-bit shifts and changes of type and scale. With a wide seed, five programs went from zero to 1,700 successful native loop entries each on the first wide repeat. The visible counter already had 1,700. All six retained 1,700 successful small starts in a subsequent process. The three earlier gains and five new gains total 12,100 additional successful loop entries in those selected runs. Counts reflect advancing through a native loop and do not establish a whole-function speedup.

Both small-only seeds still missed later wide values. In the [fold control](../.cache/latchwidth/cancel/fold/small/latchwidth/3-wide.log) both the narrow start and its recovery retired after 16 attempts each. In contrast the [wide seed](../.cache/latchwidth/cancel/fold/wide/latchwidth/1-wide.log) retained all 1,700 loop entries after the narrow start retired. The [exception seed](../.cache/latchwidth/cancel/fold/fail/latchwidth/1-fail.log) had 1,700 attempts and two deoptimizations, as expected.

[Five existing wide inputs](../.cache/latchwidth/observe.log) retained 3,800 clean loop entries each. Product still lacks an entry. The [additional controls](../.cache/latchwidth/extra.log) matched 780 outputs, including short executions and exceptions. [Late changes](../.cache/latchwidth/late.log) matched 180. The [other probes](../.cache/latchwidth/probes.log) include narrow, copied and unused values.

## Release checks

The [serial audit](../.cache/latchwidth/audit.log) used LoopGroup and the parity-1215 fixtures. All 477 application outputs matched. Worker residency held at 151 of 159 with no additions or losses. The 168 ordinary function records were unchanged and all 114 checks passed. The [separate opcode run](../.cache/latchwidth/opcodes.json) used four rounds and three steady requests. All 37 cases reused the worker, including seven gains over LoopGroup. Those gains cover class and mapping matches, unary plus, imports, templates and inversion. The package includes concurrent standalone compiler edits. Attribute those worker results separately from ordinary width training. This panel covers the selected 37 inputs only.

The first [checkout CLI run](../.cache/latchwidth/cli.log) had 30 failures. The loader returned no runtime after additional compiler edits changed the required adapter stamp. After [rebuilding the checkout adapter](../.cache/latchwidth/rebuild.log), [45 selected CLI tests](../.cache/latchwidth/cli2.log) and [140 checks with the packaged launcher enabled](../.cache/latchwidth/portable.log) passed. These include two checks that count samples through normal and exceptional calls. The source tests used the later checkout. The serial audit and timings used the archived builds.

## Populated caches

The [fixed-root comparison](../.cache/latchwidth/stable.py) used 24 pairs per input with release order alternating and output hashes checked. The table shows geometric means of per-program median paired ratios, LoopGroup divided by Latchwidth. Ratios above one favor the new release. Cycle counts cover the foreground process. The [raw pairs](../.cache/latchwidth/stable.json) and [summary](../.cache/latchwidth/stable.log) include unchanged controls.

| Input | Programs | Time ratio | Time wins | Cycle ratio | Cycle wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| Wide | 7 | 1.091 | 137/168 | 1.109 | 153/168 |
| Small in a new process | 7 | 1.001 | 82/168 | 0.996 | 83/168 |
| Skip first loop | 2 | 1.086 | 41/48 | 1.093 | 46/48 |
| Switch within one process | 5 | 1.109 | 98/120 | 1.128 | 109/120 |
| Transient wide pair | 5 | 1.139 | 109/120 | 1.129 | 114/120 |

The while loop improved from 28.12 to 23.25 ms on wide input and won 24 of 24 pairs in both time and cycles. The unchanged counter and sequential loop controls measured 0.997 and 0.993 in time on wide inputs. Switching used 120 wide calls, 1,430 small calls and 150 more wide calls. After a narrow start retires, a wide loop can recover some work on small data. A new process can use the narrow start again.

## Fresh caches and repeat launches

[Eight fresh rounds](../.cache/latchwidth/time.py) per program rotated and reversed stock, bundled Python, LoopGroup and Latchwidth. Each fresh process was followed by the same wide input, a changed input where applicable, small input, then wide input again. Repeat is the mean of both wide repeats within a round. Each number below is a median in ms from the [paired observations](../.cache/latchwidth/timing-while.json). Drain measures time after foreground exit until the process tree is idle. The last two rows are controls. WSL remained available for other work and elapsed times varied during this run.

| Program | Stock fresh | Bundled fresh | Prior fresh | New fresh | Prior drain | New drain | Stock repeat | Bundled repeat | Prior repeat | New repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| while | 28.49 | 26.66 | 37.18 | 36.65 | 387.92 | 439.75 | 27.00 | 27.05 | 28.24 | 23.09 |
| mixed | 24.39 | 21.14 | 36.73 | 34.48 | 585.59 | 574.22 | 23.58 | 21.15 | 24.51 | 25.37 |
| inverse | 32.94 | 32.78 | 46.45 | 48.21 | 403.50 | 525.21 | 32.89 | 31.49 | 34.86 | 36.66 |
| fold | 28.83 | 25.39 | 41.70 | 39.25 | 377.42 | 400.41 | 26.81 | 24.84 | 29.02 | 27.67 |
| weighted | 51.34 | 52.00 | 70.24 | 71.19 | 468.62 | 645.13 | 50.90 | 49.73 | 52.53 | 51.30 |
| reset | 38.28 | 34.12 | 53.84 | 52.55 | 453.56 | 565.34 | 38.03 | 39.20 | 36.59 | 33.94 |
| isolated | 42.44 | 39.63 | 61.01 | 58.91 | 510.31 | 538.16 | 40.73 | 38.55 | 46.98 | 38.81 |
| counter | 37.90 | 34.35 | 49.45 | 49.04 | 528.90 | 548.01 | 37.51 | 34.48 | 30.55 | 33.44 |
| double | 53.85 | 48.42 | 73.63 | 72.49 | 480.55 | 484.55 | 51.64 | 53.12 | 52.48 | 54.84 |

Across the first seven [results](../.cache/latchwidth/time.log), geometric means of the per-program median paired ratios vs LoopGroup were 1.004 fresh and 1.079 repeat. The candidate won 27 of 56 fresh and 43 of 56 repeat comparisons. Foreground repeat cycles improved in 46 of 56 pairs at 1.097. Median-to-median geometric mean ratios were 1.021 fresh and 1.067 repeat vs LoopGroup, 0.724 and 1.014 vs stock, 0.673 and 0.975 vs bundled Python. Fresh launches still lose to both Python baselines. Mixed and inverse lost on repeat by the ratio of medians, despite both improving on fixed roots.

Background work increased. Paired ratios were 0.873 for post-exit wait, 0.883 for launch through drain and 0.882 for total job CPU. The new release lost 48 of 56 comparisons through drain. Weighted went from 469 ms to 645 ms median drain. The two controls measured 1.006 for launch through drain and 0.996 for repeat on paired ratios.

[Training profile control](../.cache/latchwidth/seeds.py) used the same Latchwidth executable with two independently populated roots in [24 alternating pairs](../.cache/latchwidth/seeds.log) per case. The wide seed gave 1.123× and 1.066× repeat time ratios vs small-only training on wide inverse and fold inputs. Transient inputs measured 1.182× and 1.084×. Switching measured 1.107× and 1.045×. Huge integers measured 1.118× and 1.078×. Small inputs measured 0.979× and 1.021×. This estimates what a useful later profile could recover. It excludes the cost to collect and compile that profile.

## Where the extra work goes

[Compiler replay](../.cache/latchwidth/replay.py) compiled the prior and new feedback in the packaged Latchwidth runtime, in six alternating pairs after warmup per program. It used a memory sink. The [seven sums of program medians](../.cache/latchwidth/replay.log) isolate the change in training evidence from changes to the compiler. Compilation rose from 1,333 to 1,706 ms and lost 39 of 42 pairs. Machine code generation rose from 532 to 695 ms and LLVM optimization from 509 to 639 ms. Together they explain about 79% of the additional time. Weighted alone grew from 14,526 to 25,764 bytes in this replay, with compilation rising from 175 to 322 ms.

A [separate direct measurement](../.cache/latchwidth/cost.py) replayed the trained sites with the packaged compiler on independent copies of each function. It checked results and visible counter updates against the same bundled Python without compilation. These are [medians](../.cache/latchwidth/cost.log) for 1,000 calls across 12 rounds after warmup, excluding process launch and compilation. Each tested entry saw 1,000 completions on small inputs. On weighted, a wide loop took 7.633 ms, an uncompiled function 9.117 ms and a narrow start 0.384 ms. On fold these took 1.587, 2.382 and 0.167 ms. The comparison establishes the cost of running small inputs in the wide loop after retirement. A guarded retry still needs a whole-process test.

## Application controls

[Ordinary application capture](../.cache/latchwidth/latchwidth-capture.log) checked seven programs against stock. All [66 entry records](../.cache/latchwidth/entries.log) matched LoopGroup, with 151,206 attempts, 805 deoptimizations and 36 retirements. Total [module bytes](../.cache/latchwidth/reach.log) went from 1,274,233 to 1,274,636. In [24 alternating pairs per program](../.cache/latchwidth/repeat.log) the geometric mean paired ratios were 1.006 in time and 1.005 in cycles, winning 89 and 90 of 168 pairs respectively. Meteor measured 0.962 in time and 0.977 in cycles. YAML measured 1.042 and 1.026. This is near parity overall. There is no general application speedup claim.

## Next decisions

A [machine code generation experiment](../.cache/latchwidth/target.py) cloned the same already optimized LLVM module before emitting at each of four target levels, rotating the order. [One sweep](../.cache/latchwidth/target.log) covered 15 objects for the numeric cases and 59 for the applications. Application emission took 6,873 ms at level 3, 6,419 ms at level 1 and 1,683 ms at level 0. Level 0 increased bytes from 1,522,120 to 2,894,664. On numeric cases level 1 took 690 ms vs 755 ms at level 3 with similar sizes. These diagnostic objects were discarded without execution. Keep level 3 until a separate cache key, installed output checks and repeat timings justify another setting.

Use Latchwidth as the verified local baseline for the next experiment. Retain LoopGroup for comparisons of background work. First investigate a bounded way to try a narrow start again after a successful fallback loop when the input phase changes. Keep retries separate from late profile collection on small-only caches. Measure steady wide, steady small, interleaved, long alternating phases, exceptions and visible side effects. Preserve permanent retirement on paths with no useful work. Check the application records for additional attempts before accepting a tradeoff. No Git commit was made.



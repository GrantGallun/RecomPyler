# Shared recovery code for overlapping loops

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Candidate package](../.cache/loopgroup/final/recompyler-0.2.0-win-amd64.zip) · [Source manifest](../.cache/loopgroup/source-state.json) · [JumpProbe reference](NATIVE-JUMP-PROBE-2026-12-20.md)

SHA-256 `a683c6da32b1148ab3adb1db0f30b1066a7ad984bb6fb671a2abbeac1dbcc42c`

## Cost and design

The [earlier two-loop input](../.cache/jumpprobe/hold/double/double.py) reached the first recovery header 3,800 times and the second zero times in one wide run. A different first iterator or an empty first loop can send execution straight to the second header. Removing that entry would lose recovery.

The [first replay](../.cache/loopgroup/base.log) used the saved [training snapshot](../.cache/jumpprobe/observe/double/jumpprobe/snapshot) with JumpProbe. After one warmup, medians of five runs were 99.89 ms for the first loop body, 73.98 ms for the second and 84.77 ms for the separately specialized function start. For the second body, lowering took 4.42 ms, LLVM optimization 29.05 ms and object emission 32.86 ms. Sharing only the planner would leave most of that cost in place.

The [typed compiler](../src/recompyler/ir/typed.py) groups trained backward jumps when their target headers are reachable within the same region. Each jump must independently pass selection, latch reachability and profitability checks. Each header needs adaptive evidence. The stack shapes must match, including iterator representation and ownership. All incoming parameters participate in the existing virtualization exclusions. Explicit compilation and generator entry handling are unchanged.

The fork already dispatches by event and exact instruction pointer. The shared body checks the incoming jump against its routes before taking ownership. The header selects the initial SSA values and iterator state, and any failed entry guard resumes at that header including instruction prefixes. Normal side exits keep their original locations. If joint lowering declines, the ordinary individual emitter can still retry with a forced exit.

The [object cache](../src/recompyler/ir/typed_cache.py) preserves the header offset for each entry while reusing the compiled object and its relocation data. The module publisher can reuse one identical serialized payload. Each jump keeps independent lazy mapping, budget and retirement. This reduces compilation and storage. A process using both entries can still map the image twice.

## Verification inputs

[Both focused cases](../.cache/loopgroup/focus.log) passed. The [new tests](../tests/test_typed_native_cache.py) inspect the published records and run the lazy bodies. Matching list iterators share a payload. A range and a list remain separate. An empty first loop goes directly to the second, a changed iterator checks the fallback destination, and exhausting the first entry's budget leaves the second available.

[The build](../.cache/loopgroup/build.log) passed its isolated smoke checks. [The archive check](../.cache/loopgroup/source_check.log) verified all 287 packaged sources at build time. Alongside typed lowering and caching, the package includes concurrent changes to the standalone planner and stencil compiler and new modules for class scope, exceptions, immediate operations and protocols.

The [167 cache, typed tier, width and attribute tests](../.cache/loopgroup/nodes.txt) ran in [small batches](../.cache/loopgroup/batches.log). The first large process was stopped under memory pressure and all cases were rerun. During the batched run, the standalone planner and stencil compiler changed in the checkout. The adapter then declined the checkout signature and [a publication test failed](../.cache/loopgroup/batch-140.log). That [test passed](../.cache/loopgroup/recheck.log) against the packaged compiler. The first 140 passed in checkout batches and the [last 27](../.cache/loopgroup/archive-140.log) passed using the packaged compiler across [two more](../.cache/loopgroup/archive-150.log) [batches](../.cache/loopgroup/archive-160.log). The [serial release audit](../.cache/loopgroup/audit.log) matched all 477 outputs and all 168 function records, with 114 checks passed. The pinned worker panel retained [151 of 159 native residents](../.cache/loopgroup/all_apps.json).

## Independent inputs

[Seven additional programs](../.cache/loopgroup/cross.py) exercised 14 launches per runtime using the same cache after wide training. [All 392 outputs](../.cache/loopgroup/cross.json) matched across stock, bundled Python, JumpProbe and this package. Trials included empty leading loops, iterator replacement, arithmetic callbacks, changed signs, very large integers, floats, exceptions, visible counter updates and a later change of iterator in the same process. [All entry records](../.cache/loopgroup/cross.log) matched between releases, including attempts, exits and retirements.

| Program | JumpProbe bytes | Shared build bytes | Result |
|---|---:|---:|---|
| Separate reductions | 27,364 | 20,532 | Two headers share one payload |
| Three reductions | 39,358 | 22,985 | Three headers share one payload |
| Conditional continue | 25,331 | 20,284 | Three jumps into two headers share one payload |
| Range indices | 30,347 | 24,150 | Two range headers share one payload |
| Visible counters | 39,318 | 30,073 | Two list headers share one payload |
| List and range | 27,419 | 27,419 | Distinct iterator contracts |
| While loops | 13,766 | 13,766 | Only one recovery entry selected |

These sizes describe serialized typed modules. On the three-loop case, the [normal](../.cache/loopgroup/cross/triple/loopgroup/1-wide.log), [skip-first](../.cache/loopgroup/cross/triple/loopgroup/2-skip.log) and [skip-two](../.cache/loopgroup/cross/triple/loopgroup/3-last.log) trials each completed 1,200 calls at their respective header with zero deoptimizations there. Narrow starts retired after 16 misses. The mixed and while inputs still retire an entry on large values. Sharing alone cannot resolve that admission or type feedback problem.

The [original arithmetic controls](../.cache/loopgroup/hold.log) retained all 3,800 native completions per wide run on the five recovered programs. The previously unaccelerated product still lacked a typed profile. [Twenty-four alternating pairs](../.cache/loopgroup/paired_hold.log) on the original two-loop input gave prior-to-new ratios of 0.998 for elapsed time and 0.999 for foreground cycles. [All 780 additional controls](../.cache/loopgroup/extra.log) and [180 changed inputs](../.cache/loopgroup/late.log) matched. The earlier [filter and width probes](../.cache/loopgroup/probes.log) also matched their output checks.

## Separating compilation from foreground costs

The [paired replay](../.cache/loopgroup/replay.py) used the candidate runtime in one process. It reread each snapshot for each compilation, emitted to a memory sink and alternated the order of the same compiler with grouping disabled and enabled. After a warmup pair, each profile had eight measured pairs. This isolates grouping from release differences, filesystem delivery and interpreter startup. The [results](../.cache/loopgroup/replay.log) below are medians in milliseconds from snapshot compilation through publication. Speed is the median of ratios within pairs.

| Profile | Separate | Shared | Speed | Shared wins |
|---|---:|---:|---:|---:|
| Original two loops | 263.94 | 188.29 | 1.380 | 8 |
| Separate reductions | 318.94 | 226.42 | 1.356 | 8 |
| Three reductions | 465.72 | 263.09 | 1.802 | 8 |
| Conditional continue | 301.26 | 212.86 | 1.411 | 8 |
| Range indices | 352.69 | 257.53 | 1.406 | 8 |
| Visible counters | 441.74 | 328.12 | 1.351 | 8 |
| List and range | 311.85 | 310.85 | 1.013 | 5 |
| While loops | 156.13 | 156.72 | 1.008 | 4 |

For the original two loops, total optimizer time dropped from 95.33 to 70.57 ms and object emission from 108.27 to 78.77 ms. For the three-loop input those stages dropped from 158.37 to 91.82 ms and from 201.93 to 110.92 ms. The two ungrouped controls stayed close to parity.

## Whole processes

The [timing driver](../.cache/loopgroup/timing.py) used ten fresh roots per runtime and input, rotating and reversing lane order. Each root ran the wide input through process exit and descendant drain before any repeat. Populated trials repeated the wide input on either side of the small and, where available, skip-first modes. The [timing log](../.cache/loopgroup/timing.log) and [raw results](../.cache/loopgroup/timing-double.json) include output checks, foreground cycles and Windows job CPU time. Job CPU includes the launcher, its descendants and a small driver cost. The columns below are milliseconds. Fresh and repeat columns measure foreground time only. Each repeat value is the median of ten within-root averages for wide inputs. Wait is median post-exit time after a fresh launch.

| Input | Stock fresh | Bundled fresh | Prior fresh | New fresh | Prior wait | New wait | Stock repeat | Bundled repeat | Prior repeat | New repeat |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| double | 44.02 | 43.85 | 57.76 | 60.15 | 510.74 | 401.07 | 43.91 | 45.91 | 44.53 | 45.25 |
| separate | 24.41 | 23.50 | 37.46 | 36.11 | 566.84 | 460.52 | 24.01 | 25.15 | 26.51 | 27.43 |
| triple | 28.84 | 25.51 | 39.44 | 38.31 | 728.57 | 496.65 | 27.41 | 26.11 | 29.32 | 28.84 |
| paths | 24.69 | 22.15 | 33.30 | 38.93 | 605.12 | 507.48 | 23.60 | 22.25 | 27.83 | 25.61 |
| indices | 29.75 | 29.79 | 41.85 | 38.43 | 676.44 | 575.37 | 28.87 | 26.13 | 28.79 | 31.51 |
| count | 30.44 | 29.98 | 39.94 | 44.66 | 746.32 | 618.14 | 30.35 | 27.39 | 24.94 | 27.57 |
| mixed | 26.80 | 25.34 | 37.88 | 39.77 | 651.20 | 660.74 | 27.16 | 24.61 | 27.78 | 28.85 |
| while | 30.23 | 29.68 | 41.48 | 42.22 | 421.90 | 413.13 | 28.04 | 24.98 | 30.88 | 30.88 |
| pairs | 45.94 | 43.37 | 58.44 | 58.94 | 452.70 | 440.52 | 43.35 | 43.26 | 39.23 | 40.54 |

The first six inputs used grouping. The last three are controls. Across the first six, drain fell in all 60 pairs. The elapsed interval from launch through drain improved in 59 pairs and total job CPU in 55. Geometric means of the median paired ratios were 1.248 for drain, 1.223 through drain and 1.194 for job CPU. The three-loop interval through drain fell from 766 to 534 ms.

Foreground results were weaker. The six grouped inputs recorded paired geometric means of 0.941 fresh and 0.973 on repeat vs JumpProbe. The three controls measured 1.017 and 0.949 respectively. Using ratios of per-input medians, wide repeats for the grouped inputs measured 0.953 vs stock and 0.919 vs bundled Python. Small repeats measured 1.243 and 1.143. The largest paired repeat loss among the grouped inputs was the visible counter case at 0.903. Recheck on already populated roots before attributing these timing changes to code generation.

## Populated caches and application reach

The [24-pair fixed-cache comparison](../.cache/loopgroup/stable.log) alternated the releases and varied input order. Across the six grouped programs, geometric means of paired ratios were 0.983 for wide time and 0.998 for wide foreground cycles. The ungrouped controls gave 0.969 and 0.985. The visible counter case measured 0.963 and 0.996. The original two-loop case measured 0.946 and 0.966 in this run, weaker than its earlier 24 pairs. Across the six grouped programs, small time and cycles measured 1.007 and 1.008. Skipping the first loop on five inputs gave 1.013 and 0.999. These results support a training cost reduction. Repeat performance remains mixed.

On [seven earlier applications](../.cache/loopgroup/entries.log), all 66 warm entry records matched, totaling 151,206 attempts, 805 deoptimizations and 36 retirements. The [24-pair repeat comparison](../.cache/loopgroup/repeat.log) gave geometric means of 1.002 for both time and foreground cycles. The [module index comparison](../.cache/loopgroup/reach.log) counted eight functions with multiple jump entries across the seven scripts. Unique loop payloads within those functions fell from 17 to 15. The two changes were in DeltaBlue's `Planner.remove_propagate_from` and `projection_test`. Its module shrank from 471,130 to 416,868 bytes. The other six retained their sizes.

## What the missed entries reveal

A separate [diagnostic replay](../.cache/loopgroup/why.py) recorded the first taken backward jump at each site and the final integer mask on a copy of each function. The [observations](../.cache/loopgroup/why.log) show cancellation in the two while loops. The accumulator is wide at both jumps and zero by return. The stored profile lacked that width. Adding only the missing jump produced zero completions. Including the observed width recovered all 1,200 calls on the full input and all 1,200 on a subsequent skip-first input. The mixed iterator case also recovered both runs with the augmented width.

These are direct compiler replays with experimentally augmented profiles. The packaged trainer still takes its width reading at return. Next test merging first-jump evidence in the existing bounded observation window. Check exceptional exits, transient widths, late changes, narrow starts and same-process retirement. Preserve the early-return case that never takes a jump. Measure compile and foreground costs independently.

## Application and release decision

[Six alternating fresh DeltaBlue pairs](../.cache/loopgroup/delta.log) verified the pinned script and output hashes on both releases, stock and bundled Python. Median drain fell from 4.606 to 4.226 seconds and median job CPU from 4.492 to 4.141 seconds. The interval through drain improved in five of six pairs, with a paired speed ratio of 1.063. Fresh foreground medians were 29.69 ms stock, 28.08 bundled, 53.96 prior and 52.99 new.

Repeats immediately following those builds were slower at 38.90 ms vs 30.54 prior, 29.30 stock and 29.94 bundled. The paired ratio was 0.859. A [second comparison](../.cache/loopgroup/delta-fixed.log) trained two new fixed roots and then alternated launches in 48 pairs. Median time was 28.56 ms prior and 28.47 ms new. Paired ratios were 1.006 in time and 1.007 in cycles. The large repeat loss did not reproduce on fixed roots. Keep the post-training result visible and avoid a general foreground speedup claim.

The original [launch setup check](../.cache/loopgroup/regression.log) used a subprocess loading the changed checkout and missed the warm session. After rebuilding the checkout adapter, the [rerun](../.cache/loopgroup/live.log) passed all 91 enabled checks with 27 requiring a launcher. [All 119 checks](../.cache/loopgroup/portable.log) passed with the packaged launcher enabled, including a repeated cache publication check. [41 selected CLI tests](../.cache/loopgroup/cli.log) passed. Those two runs used the current checkout with the rebuilt adapter. The serial audit and timing comparisons used the packaged release.

Use LoopGroup as the next verified local comparison point for its measured training and storage savings. Preserve JumpProbe for foreground comparisons. No Git commit was made. The checkout has later changes in `tools/_native_run.py` and `src/recompyler/_stencil_compile.py`.

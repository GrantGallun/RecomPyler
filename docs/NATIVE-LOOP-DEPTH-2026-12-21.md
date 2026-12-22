# Shared loop recovery at different stack depths

December 21, 2026 · Windows x64 · Depth57 from [Stream56](NATIVE-STREAM-WORDS-2026-12-21.md)

## Evidence and design

The [offline replay](../.cache/after56/cost.py) reconstructed local functions from five saved Stream56 training snapshots. It measured the time between entering and leaving each compiler phase while publishing into empty private directories. The [prior trace](../.cache/after56/cost.json) attributed 769 of 1,568 ms for Meteor, 1,865 of 3,600 ms for DeltaBlue and 1,568 of 3,226 ms for Barnes–Hut to machine code generation. These are single diagnostic runs. They guided the choice of optimization.

The [earlier exit study](NATIVE-FRAME-PASSES-2026-12-20.md) located an exit at an object comparison in the recursive search. Permitting synchronized comparison shifted exits to iterator setup. Many failed entries therefore do some useful work. [Loop signatures](../.cache/after56/shape.log) exposed a separate cost. Search loops carried one or two sequence iterators at their headers, and generated nearly identical regions. One constraint propagation function had zero or one sequence iterator. Two numeric loops used one or two range iterators.

The [typed compiler](../src/recompyler/ir/typed.py) now extends [overlapping region sharing](NATIVE-LOOP-GROUP-2026-12-20.md) to stacks whose iterator signatures are prefixes of a common signature. Groups with extra stack slots require all parameters to be owned, classified iterators. Conflicting kinds at the same slot still separate. Other values keep the equal-shape rule. Existing feedback, reachability and profitability checks apply before sharing.

The exact incoming jump selects a header, resume offset and depth. The entry validates the incoming stack pointer before dereferencing a slot. Only a route containing an optional slot loads and guards that iterator and reads its position. Shorter routes ignore its placeholder values. Each header adopts only its own parameters. A failed check before adoption retains the incoming stack and returns to that header, including instruction prefixes. Each jump still has its own dispatch budget, retirement and lazy mapping. The encoding and the direct compilation path are unchanged.

[Replaying the same feedback](../.cache/depth57/cost.json) reduced successful emissions from six to five on Meteor, 30 to 29 on DeltaBlue and 12 to ten on Barnes–Hut. The search start remains separate from the two backedges. The other two snapshots retained their previous emission counts and publication decisions.

## Safety and coverage

[Seven direct dispatch checks](../.cache/depth57/three.log) exercised matching and conflicting signatures and forced entries through a single shared image at zero, one and two iterator words. They included an empty loop, changes of representation, oversized integers and a guard failure with an outer iterator still live. [Tests](../tests/test_typed_native_cache.py) compare results and inspect jump records and loaded entries.

The [first portable run](../.cache/depth57/stage.log) passed 194 checks and failed two that derive a checkout-only launcher path from the imported compiler. Both failures [reproduced with Stream56](../.cache/depth57/baseline-layout.log). Both [passed in the source tree](../.cache/depth57/checkout-layout.log) with the candidate interpreter. The three-depth test was added afterward.

The [source-tree suite](../.cache/depth57/checkstage.log) passed 82 cache, entry, profitability, width and sequence tests, including the new coverage. The [serial release audit](../.cache/depth57/audit.log) matched 477 outputs and 168 function records and passed 114 checks on parity-1215. [Resident applications](../.cache/depth57/all_apps.json) held at 153 of 159. All [37 opcode controls](../.cache/depth57/opcodes.json) retained reuse. [All 2,289 archive members](../.cache/depth57/verify.log) matched extraction.

## Whole processes

[The ordinary launch driver](../.cache/depth57/compare.py) runs stock Python, Stream56, bundled Python and Depth57, reversing the order on alternate trials. A trial starts with an empty private cache. After each foreground exit it waits for the process tree to drain. The following tables show foreground ms for fresh / repeat and the fresh background drain separately. Repeat is the median of four populated launches in each trial, then the median across trials. Group summaries use geometric means of the program medians. The [cache comparison](../.cache/depth57/results.py) checked the published event and instruction keys and counted distinct payload references.

[Ten programs](../.cache/depth57/cases.py) ran in [two orders](../.cache/depth57/paired.json). The first five stayed in Tier 0. One independent reduction and three pinned applications shared more bodies. The FFT control retained six. Across the four affected programs the median-based group drain fell from 1,795 to 1,489 ms. All eight pairs improved. Individual foreground changes were mixed. The two observed orders have limited resolution. Compared with stock, the fresh and repeat foreground times of the three affected pinned applications are still expensive.

| Program | Stock | Bundled | Stream56 | Depth57 | Stream56 drain | Depth57 drain |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| nested | 25.68 / 25.99 | 24.98 / 24.21 | 25.11 / 17.40 | 23.94 / 16.52 | 0.3 | 0.4 |
| ragged | 26.91 / 22.93 | 24.04 / 21.63 | 24.92 / 16.44 | 26.61 / 18.51 | 0.4 | 0.4 |
| mixed | 29.25 / 25.49 | 25.80 / 24.49 | 24.31 / 16.24 | 24.39 / 16.61 | 0.4 | 0.4 |
| empty | 26.24 / 20.84 | 20.20 / 19.97 | 25.68 / 17.80 | 24.45 / 16.32 | 0.4 | 0.3 |
| triple | 27.72 / 26.53 | 27.03 / 24.43 | 23.45 / 16.23 | 24.46 / 17.63 | 0.3 | 0.4 |
| trailing | 29.32 / 25.82 | 22.69 / 22.60 | 33.10 / 16.70 | 31.33 / 15.17 | 481.5 | 383.0 |
| barnes_hut | 39.11 / 36.77 | 36.80 / 33.48 | 50.17 / 38.81 | 48.59 / 37.31 | 3360.6 | 2584.9 |
| deltablue | 32.54 / 27.87 | 31.39 / 28.59 | 46.52 / 28.84 | 45.69 / 28.62 | 3815.8 | 3400.1 |
| meteor | 95.42 / 90.83 | 90.98 / 85.46 | 97.67 / 94.70 | 98.40 / 95.54 | 1682.9 | 1461.0 |
| scimark_fft | 73.51 / 70.30 | 68.03 / 65.25 | 38.23 / 30.05 | 42.39 / 31.07 | 1028.3 | 1006.0 |

The Barnes–Hut module shrank from 338,690 to 248,592 bytes and retained 12 entries. DeltaBlue fell from 416,732 to 379,586 bytes and retained 34 entries. Meteor fell from 184,090 to 138,683 bytes and retained six entries. The Barnes–Hut warm trace shifted one attempt and deoptimization from subdivide to insert. Their total completions were unchanged. [Meteor](../.cache/depth57/paired/meteor/0/depth57/repeat.log) still reported 132 hits and 113 deoptimizations. Lower emission cost does not address the underlying comparison and iteration exits.

[Six independent programs](../.cache/depth57/training.py) ran in [four trials](../.cache/depth57/independent.json) alternating forward and reverse. Five shared more code. Across them, the [fresh drain](../.cache/depth57/analysis.log) fell from 489 to 388 ms. The five-launch sequence including all drain fell from 592 to 487 ms. All 20 pairs improved for both metrics. Foreground time alone moved from 32.16 to 31.26 ms fresh and 16.48 to 15.99 ms repeat, with 13 wins in 20 comparisons for each. Fresh stock took 23.47 ms, bundled 23.43 ms. Their repeats took 22.53 and 21.15 ms. The complete sequence remained considerably slower than either Python executable. One Tier 0 control did not enter training. Across the two studies all 880 timed launches matched output within each order. Each independent program also matched all four executables when run with an empty inner loop, a tuple, a wide integer and a changed outer sequence.

| Program | Stock | Bundled | Stream56 | Depth57 | Stream56 drain | Depth57 drain |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| sumrange | 24.46 / 22.41 | 24.51 / 19.67 | 29.77 / 14.97 | 29.72 / 15.06 | 434.3 | 362.9 |
| alternating | 23.00 / 23.39 | 21.21 / 20.96 | 22.92 / 16.11 | 23.40 / 16.34 | 0.4 | 0.4 |
| mixrange | 21.35 / 21.34 | 21.61 / 20.40 | 29.64 / 16.50 | 30.40 / 15.72 | 441.1 | 370.0 |
| mixlist | 22.40 / 21.38 | 21.22 / 20.15 | 31.24 / 15.84 | 28.72 / 15.34 | 458.8 | 381.9 |
| chain | 27.30 / 25.50 | 28.34 / 24.92 | 38.13 / 17.91 | 35.15 / 16.84 | 703.0 | 469.8 |
| sliceorder | 22.30 / 22.25 | 22.15 / 20.98 | 32.70 / 17.35 | 32.73 / 17.09 | 451.9 | 365.5 |

## Integration

The [portable release](../.cache/depth57/final/recompyler-0.2.0-win-amd64.zip) SHA-256 is `cd8082ce75c03229e6fb6c22e09d077d00d6ffbc7747e6b8fe02473ce7701ff1`. The [manifest](../.cache/depth57/source-state.json) covers 299 packaged sources and eight launcher inputs. [Patch](../.cache/depth57/depth.patch) SHA-256 `db168a0186c503700648d0ce22ad872d5a98c10bb73c146f094cbb77f4e5f33f` changed the typed compiler and its cache tests. The [integration check](../.cache/depth57/applied.log) preserved [original files](../.cache/depth57/previous.zip) and matched all 307 release inputs and the test.

The [first shared run](../.cache/depth57/shared.log) failed 16 tests while the checkout adapter still carried the prior compiler stamp. I [saved the previous binaries](../.cache/depth57/previous-adapter.zip) and [refreshed](../.cache/depth57/refreshed.log) both extensions and the stamp from the verified build. All three matched the release archive. The [82 shared checks](../.cache/depth57/refreshtests.log) passed.

The remaining 115 shared typed-tier tests passed in [five serial groups](../.cache/depth57/split.py) of 23 ([first](../.cache/depth57/tier-0.log), [second](../.cache/depth57/tier-1.log), [third](../.cache/depth57/tier-2.log), [fourth](../.cache/depth57/tier-3.log) and [fifth](../.cache/depth57/tier-4.log)). All 197 selected shared checks passed with the matching adapter.

The [integrated comparison](../.cache/depth57/checked.log) added 360 launches. Across [five affected independent programs and one control](../.cache/depth57/post.json), the affected group improved from 474 to 377 ms drain and 571 to 472 ms over five launches including drain. Across [three pinned applications](../.cache/depth57/real.json) those figures were 2,689 to 2,292 ms and 3,012 to 2,615 ms. All 16 affected pairs improved on both measures. Fresh foreground time on the pinned programs rose from 59.52 to 60.78 ms and repeat from 44.05 to 45.42 ms. Both builds still spent much more time on initial compilation than the measured repeats saved.

A [further 432 populated launches](../.cache/depth57/repeat.json) alternated the two trained caches and balanced order within each cache. The [24-pair medians](../.cache/depth57/repeat.log) for the pinned group moved from 44.14 to 44.30 ms, with 37 of 72 paired wins. Cycle counts rose 0.23%. The five independent programs moved from 14.71 to 14.67 ms. DeltaBlue increased individually from 26.49 to 27.19 ms. This confirms the reduction in background work is the main gain. The repeat data do not show a consistent speedup.

## Next check

Measure the cost of materializing and comparing sets across a private recursive call. In particular, distinguish an unsupported comparison, iteration over an exact set and the point where a Python callback can first observe a temporary. Compare independent mutable and immutable inputs, mixed ownership, exceptions and reentry. Keep direct interpreter-free execution and hosted entries separate.

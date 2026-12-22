# Shared Windows build and signed shift parity

December 21, 2026. The shared build [Gate48 live](../.cache/gate48live/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `f45615c06599be965c0dd9c0c4ae53c6971818656c2106ab9b839e98a9bcf2a8`. [Source manifest](../.cache/gate48live/source-state.json). The previous baseline is [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md). Git HEAD `9e14059ab316e4c38e80641c87c687e642a62602` predates the work. Keep the shared working tree, its untracked files, the evidence directories and the ZIP together.

## Integration and checks

The [Gate47 review](NATIVE-INTEGRATION-2026-12-21.md) integrated 47 changes in isolation. The [additional generator checks](../.cache/gate47/interleave.py) verified both dense repeats on nine scripts. Four original programs and three holdouts each completed 420,000 native resumes per repeat. The other two each completed 210,000. Zero deoptimizations or retirements. Across 16 uninstrumented repeats per program the [original six](../.cache/gate47/interleave.log) measured 0.995× vs TrainReach, 1.400× vs stock and 1.332× vs bundled Python. The three holdouts measured 1.022×, 1.311× and 1.239× respectively. The reverse case measured 52.62 ms on TrainReach and 53.97 ms on Gate47. The initial 9% difference narrowed to about 3%. These comparisons use independent processes with already populated caches.

Two of [746 tests](../.cache/gate47/changed.log) then failed expected routes. A positive shift at least 64 returned correct output via Python. With fusion [on](../.cache/gate47/shift1.log) only 9 of 18 probe scripts reached native reuse. With fusion [off](../.cache/gate47/shift0.log) all 18 did. The scalar shift already implements Python's sign extension. The [fused emitter](../src/recompyler/ir/_typed_stencil_fusion.h) now accepts a nonnegative count beyond the signed word width, using 63 in the x86 count register before arithmetic shift. Negative counts still decline. This avoids hardware masking that would otherwise turn 64 into zero. The extra path stays within the 64-byte instruction buffer. Its largest form needs at most two 7-byte loads, 20 bytes of count handling including the branch to decline, three bytes for the shift and a 7-byte store.

The first hosted test correctly reported [17 hits instead of 15](../.cache/gate48/shift.log). [Extended tests](../tests/test_stencil_fusion.py) check all 32 positive or zero cases against Python, including counts computed in registers. Negative counts and overflowing addition still replay. [Worker tests](../tests/test_closed_output_fields.py) check both signs and earlier output. All [75 focused checks](../.cache/gate48/shift2.log) passed. [Fused](../.cache/gate48/shift1.log) and [unfused](../.cache/gate48/shift0.log) workers reused all 18 cases. Across three affected scripts [repeat worker requests](../.cache/gate48/shifttimes.log) fell from 26.45 to 0.29 ms relative to Gate47. Ordinary foreground repeats changed from 14.85 to 14.72 ms. Explicit [native repeats](../.cache/gate48/native_cli.log) fell from 16.94 to 5.87 ms.

The [shift patch](../.cache/gate48/shift.patch) replayed over the staged tree. [Preflight](../.cache/gate48/reconcile.log) confirmed the original TrainReach bytes, all patch inputs and expected outputs. The [64-path manifest](../.cache/gate48/integration.json) records 33 existing files and 31 additions. [Reconciliation](../.cache/gate48/applied.log) saved existing files in [before.zip](../.cache/gate48/before.zip) and replaced only matching inputs. The historical parallel worktree was left separate. The imported [Whole 46 report](whole46.md) describes the contributor's earlier experimental package. Keep that change together with its reviewed dictionary fixes.

Two shared-tree [CLI checks](../.cache/gate48/live.log) failed with the previous generated adapter. The normal [release build](../.cache/gate48live/build.log) rebuilt it from current sources and staged portable guards separately. [Both checks passed](../.cache/gate48live/peer.log), then all [977 combined tests](../.cache/gate48live/combined.log) passed. A prior source-layout run covered [29 cache and CLI checks](../.cache/gate48/cache_cli.log), including two requiring the developer tools directory outside the distribution. [Verification](../.cache/gate48live/source_check.log) matched 296 packaged source files and six launcher inputs. The shared package supersedes the staged Gate48 ZIP, whose SHA-256 begins `25e26ec6`.

## Integrated release comparisons

Each [worker trial](../.cache/gate48live/whole_workers.py) verifies the source against its pinned manifest, runs the complete unmodified file under stock Python and checks each worker response for matching stdout, successful exit and empty stderr. Two trials reverse build order and use new cache roots. First request includes creation of the worker. Repeat takes the median of the last three requests after the second request installs the plan if possible. Values in milliseconds are geometric means of program medians.

| Programs | First TrainReach | First integrated | Repeat TrainReach | Repeat integrated |
| --- | ---: | ---: | ---: | ---: |
| [24 Whole 46 scripts](../.cache/gate48live/workers46.json) | 38.09 | 39.63 | 27.63 | 0.29 |
| [8 Whole 51 scripts](../.cache/gate48live/workers51.json) | 89.21 | 65.07 | 10.72 | 4.31 |

TrainReach started a child for every Whole 46 request. The integrated worker used a child once, ran the second request natively and reused the result of compilation on all three repeats. This is a 94.5× repeat request ratio for this short, closed set. Some of these scripts specialize down to constant output. The other eight retained their native routes in both builds, with a 2.49× repeat ratio. A worker request excludes the cost of a separate CLI process.

The [explicit native driver](../.cache/gate48live/native_cli.py) rotated four executables over four fresh roots per program, measuring the foreground process without diagnostics. Each repeat observation averages the next two launches on that cache. A separate pass records dispositions. All 576 timed launches matched Python. [Timings and diagnostics](../.cache/gate48live/native_cli.json) in milliseconds follow.

| Inputs | Fresh stock | Fresh bundled | Fresh TrainReach | Fresh integrated | Repeat stock | Repeat bundled | Repeat TrainReach | Repeat integrated |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Three large shifts | 15.59 | 14.97 | 23.16 | 22.29 | 14.99 | 12.97 | 16.46 | 4.70 |
| Three smaller shifts | 15.82 | 14.66 | 22.26 | 22.35 | 15.23 | 13.60 | 4.99 | 5.33 |
| Six output controls | 15.62 | 14.10 | 21.94 | 21.75 | 14.64 | 13.18 | 13.42 | 7.19 |

The small-shift repeats regressed by 0.34 ms compared with TrainReach. Stock and bundled Python still won cold on every group. [Diagnostics](../.cache/gate48live/native_cli.log) show native-cold and native-run on large counts, earlier dictionary selection, blank lines and the 19-line output. Oversize output and late arithmetic overflow stayed hosted. No duplicate output was observed.

## Ordinary launches and remaining cost

The [ordinary driver](../.cache/gate48live/ordinary.py) uses the same four-way rotation and measures background completion separately. All [432 timed launches](../.cache/gate48live/ordinary.json) matched stock. Times below are geometric means of per-program medians in milliseconds. Each trial uses a new cache per executable. The [raw summary](../.cache/gate48live/ordinary.log) separates fresh foreground, first launch through worker exit, repeat foreground and the complete sequence including drain.

| Inputs and metric | Stock | Bundled | TrainReach | Integrated |
| --- | ---: | ---: | ---: | ---: |
| Four short generators, fresh | 16.17 | 14.08 | 22.35 | 20.31 |
| First through exit | 16.20 | 14.10 | 88.09 | 28.76 |
| Repeat | 15.15 | 13.71 | 16.15 | 17.72 |
| Three launches including drain | 47.12 | 41.58 | 122.23 | 67.60 |
| Reverse, floor and offset, sparse first | 16.78 | 16.19 | 16.59 | 15.95 |
| First dense through exit | 64.73 | 64.69 | 385.06 | 377.52 |
| Dense repeat | 65.72 | 63.54 | 50.41 | 51.42 |
| Five launches including drain | 231.96 | 224.26 | 519.94 | 513.80 |

The four short generators lost 1.57 ms on repeats relative to TrainReach in this sample, despite much less work on the first launch. The earlier Gate47 timing was nearly even. Repeat the comparison with longer alternating orders before attributing the difference. For the three changing programs, the five launches were sparse, dense, dense, dense, sparse. The first dense process still incurs enough compilation to outweigh later savings in this sequence. These programs include two independent variants with floor division and offset indices.

## Release gate and next work

The [serial release audit](../.cache/gate48live/audit.log) ran against TrainReach using `.cache/parity-1215/fixtures`. All 477 outputs matched, all 168 function records were unchanged, and 114 checks passed. The [worker table](../.cache/gate48live/all_apps.json) retains 151/159 resident programs. The other eight still start Python on all three requests. They are barnes_hut, decimal_pi, deltablue, meteor, pidigits, richards, scimark_fft and widgets. All [37 opcode controls](../.cache/gate48live/opcodes.json) retained native reuse.

[Five semantic cases](../.cache/gate48live/controls.log) matched Python on all ten fresh and repeat runs, compared with three on TrainReach. The [changing inputs](../.cache/gate48live/resumes.log) retained native resumes after sparse discovery. The [post-build check](../.cache/gate48live/review.log) verified 6,720,000 expected native resumes across two dense repeats of nine programs, with zero deoptimizations and retirements, all 640 worker responses, all touched source files and the saved preimages.

Use Gate48 live for the next comparison. First isolate ordinary repeat startup and first dense publication. Compare a warm passthrough with a live stencil entry, verify that a later hot generator remains discoverable and charge background work. For standalone execution check the shared causes of the eight declines against independent inputs. Prioritize reusable integer, generator and traversal semantics. Do not infer broad interpreter independence from worker reuse.

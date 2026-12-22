# Route83 · One native image for different loop iterators

December 21, 2026 · Windows x64 · reference [Loop82](NATIVE-LOOP-COST-2026-12-21.md)

## Cause and change

The foreground layout in the saved Barnes–Hut run covered the recursive force calculation. It was separate from the eight functions with trained entries. The duplication came from compiling two overlapping regions apiece in galaxy construction and energy calculation. In each, two range headers could already share code, while a sequence header needed a separate image. [Before](../.cache/route83/parent.log) and [after](../.cache/route83/stage-probe.log) on identical feedback, the total fell from ten objects to eight. The other eight snapshots kept their object counts.

[Typed lowering](../src/recompyler/ir/typed.py) groups observed headers whose stacks consist entirely of owned iterators with known representations. Other stacks must still have identical signatures. The entry switch validates the actual jump and depth. It loads a mixed or optional slot only on a route carrying that kind of iterator. Header parameters receive their own object and iteration state. Identical slots retain the common load. A failed entry resumes at the original offset with the frame stack intact. This does not change the hotness threshold or combine counters for different jumps.

[New tests](../tests/test_ir_loop_routes.py) exercise optional slots in both orders, empty loops, changed types, arithmetic overflow and an iterator that raises after producing observable effects. The [existing cache test](../tests/test_typed_native_cache.py) now requires a range and a list to share one image. Its lazy installation, fallback and retirement checks still run.

## Evidence

One training replay built 4,341 blocks instead of 5,041 and 2,121,421 bytes of input IR instead of 2,396,905. Object bytes fell from 268,704 to 240,296. Single-run emission fell from 2,493 to 2,005 ms. The delivered Barnes–Hut pack shrank from 221,246 to 200,977 bytes. All 69 measured entries across the sixteen programs remained available. One extra attempt and exit in insertion offset one fewer of each in galaxy construction. The number of completions was unchanged.

[Six independent programs](../.cache/route83/trained.log) each had four fresh caches per implementation with nine processes per sequence. Four switched from two objects to one. Nested ranges already shared and the bytes control retained two images. All 864 timed outputs matched stock, including swapped inputs, generator consumption, empty loops, wide arithmetic and exceptions after partial iteration. The separate [foreground layout controls](../.cache/route83/mixed.log) matched on the same matrix but created no trained loop entries.

| Trained variants, seconds | Foreground | Background drain | Total |
| --- | ---: | ---: | ---: |
| Stock | 4.590 | 0.006 | 4.596 |
| Bundled | 4.237 | 0.007 | 4.244 |
| Loop82 | 4.826 | 12.408 | 17.234 |
| Route83 | 4.798 | 10.552 | 15.350 |

[Sixteen ordinary launches with eight changed-input repeats each](../.cache/route83/times.json) took 17.978 → 17.514 s including background drain. Stock took 6.863 s and bundled Python 6.572 s. Barnes–Hut's first foreground changed from 56.53 to 53.93 ms and median repeat from 46.21 to 47.68 ms. Training ran on the changed input. Additional loop and call families retained entry records. A [separate eight-case check](../.cache/route83/variants.log) exercised aliases and [other controls](../.cache/route83/semantics.log) checked mutation and late promotion.

## After integration

[Four alternating pairs for each of eleven programs](../.cache/route83/post.json) used separate caches and one fresh process followed by three with changed arguments. Each pair also had an untimed statistics check. All outputs matched the stock references. [Totals](../.cache/route83/report.log) include all descendant work except the separate statistics check.

| Seconds across 44 sequences | Fresh foreground | Repeat foreground | Drain | Total |
| --- | ---: | ---: | ---: | ---: |
| Loop82 | 2.311 | 6.231 | 39.479 | 48.020 |
| Route83 | 2.328 | 6.219 | 38.432 | 46.979 |

The 2.17% elapsed improvement is concentrated in Barnes–Hut. Its four sequences saved 235, 352, 311 and 191 ms. Median repeat foreground moved from 51.79 to 51.26 ms. Removing this one program leaves 36.360 → 36.409 s. Do not compare the absolute totals between the two studies as they use different programs, different repeat counts and different system loads.

FFT took 11–29 ms longer in each initial pair. Both training replays produced six objects, 897,039 bytes of input IR, 2,172 blocks and 118,656 bytes of objects. [Eight additional alternating pairs](../.cache/route83/fft.log) split five faster and three slower. Median sequence time was 1,393.33 → 1,393.56 ms and median job CPU was 1,312.50 → 1,304.69 ms. The initial regression was not consistent across the two runs.

## Release evidence

[Portable ZIP](../.cache/route83/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `4debad2c1395740bb4e1905210092e8b3a129fc9f6d661d9cee27beffa8f81d9`. The [serial audit](../.cache/route83/audit.log) retained 159 worker histories and 168 function records with 477 matching outputs and 114 checks. [Direct launch verification](../.cache/route83/routes.log) found 159 native completions with a fresh cache and 159 cached completions with the EXE alone. Every worker's first request still required a child. Fresh planning in this release still needs Python.

All [37 opcode cases](../.cache/route83/opcodes.json), [280 variants](../.cache/route83/positive.log), [six dependency controls](../.cache/route83/shadow.log) and [search checks](../.cache/route83/oracle.log) passed. [Plan comparison](../.cache/route83/payloads.log) retained prior decisions and hashes. Both trees passed 122 backend, 85 selected typed, 84 admission, 31 training and 1,372 launcher tests. The [separate historical rerun](../.cache/route83/historical.log) retained the prior eleven failures. Full repository correctness remains open.

The [patch](../.cache/route83/route.patch) SHA-256 is `4246c289c93890e8ae8a88c45f6cfedcde5222dcada4189c8982f2844f4a061a`. Integration checked all 316 release inputs, both tests, the launcher ABI and the [three generated files](../.cache/route83/refreshed.log). Backups are in previous.zip and previous-adapter.zip under .cache/route83.

## Where to spend the next effort

The [last full explicit timing comparison](../.cache/scope81/portfolio.log) found seven cold losses and no repeat losses. [Eight orders on those seven and the closest win](../.cache/route83/coldcheck.log) found six persistent Loop82 losses and two with only one cold win each. All 64 repeat comparisons favored Loop82. Median total including drain after two launches beat stock on seven of eight, with DeltaBlue still at 80.38 ms against 71.87 ms stock. The [explicit candidate timings](../.cache/route83/explicit.log) were mixed and this release makes no claim of faster explicit launches. A focused subset cannot replace a full timing comparison.

## Isolated source planning experiment

This experiment lives only in [.cache/front84](../.cache/front84). It is excluded from the Route83 ZIP. The [reader](../.cache/front84/native_front.h) accepts a bounded ASCII subset with signed arithmetic, simple assignments, integer command-line inputs, nested unit-step ranges and positionally called local helpers. It requires a final integer print. The [build script](../.cache/front84/make.py) derives operators from the compiler’s integer table and names from the Python version used for the build. It reuses the existing instruction decoder, native stencils, arithmetic guards and result buffer. No workload names or results enter the reader.

The [no-cache diagnostic](../.cache/front84/compare.log) accepted one of 159 pinned scripts, entry_range_plain, and matched 178 other independent valid cases with only an EXE. It declined 27 other sources and seven input or arithmetic failures without printing. [Another 1,416 generated tests](../.cache/front84/stress.log) produced 744 accepted results matching CPython, 550 syntax or subset declines and 122 guarded returns with no output. No correctness claim extends to the declined inputs. [Timing without publication](../.cache/front84/measure.log) was 3.86–4.16 ms fresh.

The [second build](../.cache/front84/seal.py) uses its own experimental ABI. It saves a protected recipe, rereads the source and reopens the recipe using the existing launcher. [Fourteen checks](../.cache/front84/roundtrip.log) exercised argument changes, cache damage, source replacement, options, failures and recovery. [Ten rotating orders for each of five independent inputs](../.cache/front84/sealed_times.log) matched 500 timed outputs. Times below are medians in milliseconds. The last two columns include drain on both launches.

| Input | Stock fresh | Bundled fresh | Loop82 fresh | Route83 fresh | Trial fresh | Route83 repeat | Trial repeat | Route83 pair | Trial pair |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Scalar | 19.27 | 17.60 | 24.31 | 23.83 | 11.69 | 5.62 | 5.64 | 29.46 | 17.78 |
| Range | 22.89 | 21.48 | 27.66 | 27.26 | 12.13 | 5.77 | 5.67 | 33.15 | 18.17 |
| Masked arithmetic | 21.10 | 19.43 | 28.19 | 27.13 | 12.09 | 5.83 | 5.55 | 32.95 | 17.85 |
| Nested ranges | 20.77 | 18.45 | 26.71 | 27.19 | 11.82 | 5.88 | 5.69 | 33.29 | 17.59 |
| Helper call | 22.07 | 21.18 | 28.12 | 27.14 | 11.86 | 6.16 | 5.68 | 33.47 | 17.37 |

The trial is smaller than the packaged launcher. Unsupported programs return a status to the harness and do not execute Python. It still needs package integration, safe fallback with original arguments, worker checks, and source and cache identity tests. Keep the existing planning path for unsupported syntax. Separate source parsing cost, publication, image construction and actual execution before choosing further changes. The seven cold losses need their own recheck after broader coverage.

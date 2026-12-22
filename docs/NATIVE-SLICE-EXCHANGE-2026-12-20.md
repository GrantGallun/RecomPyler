# Production audit and private slice exchange

December 20, 2026 · Windows x64 · CPython 3.14 PGO

## Recovery and production build

All 442 files in the shutdown inventory matched the working files before the rebuild. HEAD was 9e14059ab316e4c38e80641c87c687e642a62602 plus local changes. The user resumed development and lifted the gaming limits. The following build and process runs used serial jobs at below-normal priority, without the earlier Windows CPU and memory caps. WSL and other work continued independently. Available physical memory varied widely and fell below 100 MiB during part of the audit. Timing results describe these runs. Repeat small differences on a quiet machine.

The [daypack archive](../.cache/daypack/final/recompyler-0.2.0-win-amd64.zip) includes the private sequence, entry, reference, generator and output changes through [single-miss training](NATIVE-SINGLE-MISS-2026-12-20.md). The [archive check](../.cache/daypack/verified.log) passed with SHA-256 `7cf3f794feabf6881b8653c990326bfe0320cab3c5ec3d816b5789098957d678`.

- [Build and smoke checks](../.cache/daypack/build.log) included LLVM, NumPy, copied-launcher execution and worker fallback.
- [17 targeted cases](../.cache/daypack/promotion.log) passed, including all five warm-cache assertions previously missed under the reduced runtime. The six inlined truth results matched Python, including the four incorrect in Entryproof. All four indexed cases passed, including a cached guard failure followed by a standalone hit.
- The [extended run](../.cache/daypack/isolation.log) had 369 passes and one missing native package initializer in the source checkout. Building the initializer in a separate copy and running the [unchanged package tests](../.cache/daypack/package.log) gave two passes. The source checkout still uses the Python initializer.
- The [serial audit](../.cache/daypack/audit.log) matched 477 outputs, all 168 native function records and 114 checks. [Worker residency](../.cache/daypack/all_apps.json) rose from 98 to **143 of 159** with zero losses. The four path-dependent buffer plans passed the actual worker audit. The other 16 programs continued to require Python.

## Whole-process comparison

[Ordinary launches](../.cache/daypack/paired.py) used nine external applications with six fresh caches per application. Each repeat followed the completion of its trainer. Across [324 matched invocations](../.cache/daypack/full-default.json), ratios below are geometric means of per-program median foreground time divided by daypack time.

| Comparator | Fresh | Repeat |
| --- | ---: | ---: |
| Stock Python | 1.061× | 1.167× |
| Bundled Python | 0.894× | 0.984× |
| Entryproof | 1.029× | 0.996× |

Daypack won 30 of 54 fresh and 26 of 54 repeat pairs against Entryproof. Total fresh post-exit waits were 35.15 s for daypack and 35.63 s for Entryproof. The [summary](../.cache/daypack/default.log) shows no convincing general improvement over the previous compiler. Bundled Python remains an important control.

The [process comparison tool](../tools/kernel_lab/compare_release_processes.py) shares the audited input selection, process timing and descendant accounting. It verifies source and output hashes and checks for unexpected stderr and files. The [45 additions](../.cache/daypack/additions.json) ran twice in alternating order with explicit `run --native`, stock Python and bundled Python. All 540 outputs matched. The group is selected by residency gains, so these figures cannot represent the full panel.

| Comparator | Fresh | Repeat |
| --- | ---: | ---: |
| Stock Python | 2.302× | 9.792× |
| Bundled Python | 2.308× | 9.819× |
| Entryproof | 1.341× | 4.131× |

Fresh execution beat stock on 43 of 45 programs and repeat execution on all 45. The cold losses were escaping_windows and ref_sparse. Aggregate post-exit waiting on the 90 fresh launcher trials fell from 12.34 s to 1.53 ms. The two repeat losses against Entryproof were the forward and reverse rotations.

## Exchange two adjacent slices

The [compiler](../src/recompyler/_stencil_compile.py) already proves both source snapshots and destination share an owner, excludes intervening writes, and checks that clipped bounds form a complete partition. It now passes the destination bound pair and split to one private operation. The [dependency proof](../src/recompyler/_stencil_dependencies.py) shares the existing span validation with numeric reductions, pins both bounds during compaction, and keeps the split live as a read. It requires initialized owned storage.

The [launcher](../tools/native_run.h) validates encoded operands independently and checks the live owner and ordered bounds before mutation. Empty blocks do nothing. For one word on either side it saves that word and shifts the other block with memmove. Larger exchanges reuse the shared raw-word reversal routine three times. No allocation or change to aliases is needed. The operation is confined to the standalone backend. Existing gap, overlap and lifetime guards still trigger Python replay.

[Full source scan](../.cache/spanmove/plans.log) found 137 byte-identical recipes of 139. Both rotations use four fewer slots and 31 fewer instructions. The [six-program comparison](../.cache/spanmove/measure.py) checked both full and copied launchers before timing six alternating rounds. [All 216 timed outputs](../.cache/spanmove/times.json) matched. The last four rows are independent interior exchanges. Values are [median milliseconds through exit](../.cache/spanmove/measure.log).

| Input | Stock | Bundled | Daypack fresh | New fresh | Daypack repeat | New repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Forward | 108.18 | 114.00 | 44.99 | 32.64 | 23.50 | 10.60 |
| Reverse | 111.00 | 118.43 | 47.06 | 33.53 | 24.75 | 11.49 |
| Left one | 85.87 | 97.36 | 60.67 | 27.99 | 36.48 | 7.88 |
| Right one | 81.17 | 87.69 | 56.63 | 30.57 | 34.80 | 9.28 |
| Five words | 46.68 | 50.81 | 37.34 | 32.08 | 16.79 | 10.34 |
| Near halves | 42.16 | 40.35 | 36.74 | 28.45 | 15.01 | 8.33 |

The new launcher won 34 of 36 repeat pairs against daypack. The original two losses motivated the change. Their measurements should be confirmed alongside the full panel under stable load.

## Integrated release

[Spanmove archive](../.cache/spanmove/final/recompyler-0.2.0-win-amd64.zip) · SHA-256 `8e4c9ea47124c87e6dcf73dc5a7145fd3af23f523841f0a8fa05fcbeedab7e05`. The [build](../.cache/spanmove/build.log) passed the embedded launch and worker smoke tests. The [archive check](../.cache/spanmove/verified.log) tested ZIP integrity and source identity including the two changed compiler modules. The [serial audit against daypack](../.cache/spanmove/audit.log) retained all 143 resident routes and matched 477 outputs, 168 function records and 114 checks. The [extended run](../.cache/spanmove/extended.log) passed 765 tests including the launcher, isolated workers, package lookup, buffers, reductions, single-call admission, [descriptor validation](../tests/test_native_slice_exchange.py) and [repeated alias exchange](../tests/test_native_run.py).

## Exit training in the complete runtime

The [ordinary launch probe](../.cache/spanmove/admission.py) compared spanmove, Entryproof, stock and bundled Python in four rounds on six inputs. The [144 timed launches](../.cache/spanmove/admission.json) all matched. The [separate diagnostic log](../.cache/spanmove/admission.log) records training and native completions. This comparison includes other changes since Entryproof, so it does not isolate the cost of the counter alone.

- On the two single misses, fresh median waits after process exit fell from 373 and 357 ms to under 0.02 ms. Entryproof's prepared entries immediately deoptimized. Spanmove deferred again on the next identical miss. Repeat foreground times increased from 21.29 to 22.71 ms and from 21.42 to 21.74 ms. Both launchers still trailed stock on these small inputs.
- Two misses still trained. The next process recorded two deoptimizations. A miss followed by success trained and delivered one hit and one deoptimization on repeat.
- Both 5,000 and 120,000 useful calls trained and reported all expected completions on repeat. The larger input took 33.64 ms on repeat against 33.29 ms on Entryproof. Small timing differences here remain inconclusive.

## Whole-process comparison across all 159 applications

The [comparison tool](../tools/kernel_lab/compare_release_processes.py) ran two rounds with alternating order, explicit `run --native`, separate caches, Entryproof as the baseline and spanmove as the candidate. [All 1,908 timed processes](../.cache/spanmove/panel.json) matched on exit status, stdout and stderr. The [six harness tests](../.cache/spanmove/metrics.log) passed. Route classification comes from the separate release audit. Each ratio is the geometric mean of per-program foreground median times divided by spanmove's time. The last column counts repeat wins against Entryproof.

| Group | Stock fresh | Stock repeat | Entryproof fresh | Entryproof repeat | Wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared residents | 2.19× | 7.24× | 1.01× | 1.02× | 48/98 |
| New residents | 2.31× | 9.95× | 1.30× | 4.30× | 45/45 |
| Python fallbacks | 1.21× | 1.54× | 0.98× | 0.95× | 6/16 |
| All | 2.09× | 6.78× | 1.08× | 1.52× | 99/159 |

Spanmove beat stock on 147 fresh and 156 repeat launches by program median. Against bundled Python it measured 2.09× fresh and 6.78× repeat. Both rotations now beat Entryproof on repeat. These measurements cover explicit native mode. They do not establish the same gains for ordinary launches. Two rounds under variable concurrent load give limited resolution for small differences.

Across both rounds, total waiting after fresh process exit fell from 47.505 s to 37.183 s. Fallbacks accounted for 37.167 s of the latter. Three programs accounted for 31.977 s combined, with 13.632 s for deltablue, 11.481 s for barnes_hut and 6.864 s for meteor. Check background compilation and repeat profitability separately before changing admission.

## Direct sequence reuse

The [ordinary-mode probe](../.cache/spanmove/direct.py) matched stock in [24 launches](../.cache/spanmove/direct.log). Both direct list and tuple iterations completed natively on first use. All six warm launches with 1,300 elements then recorded zero hits, 17 deoptimizations and one retirement. Indexed loops and scalar ranges completed natively on the same repeat input. Compare the installed warm entry with the saved cold recipe and check changed input guards before tuning thresholds.

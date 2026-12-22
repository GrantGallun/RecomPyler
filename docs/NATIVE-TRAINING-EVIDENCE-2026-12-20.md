# Training feedback from completed calls

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Callproof](../.cache/callproof/final/recompyler-0.2.0-win-amd64.zip) changes the evidence the ordinary launcher sends to the offline compiler. The comparison release is [Slotguard](NATIVE-SLOT-GUARDS-2026-12-20.md). No new standalone recipes or changes to arithmetic semantics.

## Why a hot function kept missing

The [original replay](../.cache/slotguard/replay_variants.log) found a floating-point comparison hint on two ordinary objects. [First-tier code generation](../src/recompyler/_stencil_compile.py) produced the hint while compiling a speculative numeric layout. Training recorded it upon installation. Every invocation of that layout could fail its argument guards and leave the hint in place. When CPython left the comparison generic, the [feedback merger](../src/recompyler/ir/_adaptive.py) filled in that hint. The resulting numeric entry retired after 16 failed attempts, followed by its backedge.

1. Requiring a completion recovered five independent object filters. [The first experiment](../.cache/hitproof/probes.log) still missed the case where an empty initial input produced one success followed by 11,000 declined calls. A single successful call had reserved the entire function for the initial layout.
2. Considering native dispatches recovered [that sixth case](../.cache/trainhits/probes.log). A [generator caller](../.cache/trainhits/first.log) exposed another path. With monitoring active the dispatcher saw one successful start. Python separately recorded 16 starts for the callee and reached both backedge thresholds. The training code then discarded those counts.
3. [Exit training](../src/recompyler/_run_training.py) now compares completions with the larger of two counts, recorded Python starts and native starts minus completions. The same call may appear in both counts. Read the real counters before inserting synthetic hot locations. If uncovered calls reach the existing hot threshold and outnumber completions, retain the training opportunity and suppress that layout's hints. A tie retains the completed layout. No new sampling runs inside the loop.

## What a completion proves

The fixed [first-tier kernels](../src/recompyler/ir/_typed_tier0.h) expose their existing successful return count as a read-only property. Stencils use the primary body's [observation buffer](../src/recompyler/ir/_typed_stencil_rt.h) because total owner hits include alternate numeric layouts. Direct, inlined and list-subscript hints are collected through one helper before handles close. A direct record takes precedence over an inline record. The observation is per body. It cannot establish that every branch executed. Hints still yield to live CPython specialization and all emitted guards remain necessary.

[Ten independent programs](../.cache/callproof/probes.py) ran once under stock and three times per release with separate caches. [All 70 launches](../.cache/callproof/probes.log) matched output. On prepared launches five object variants went from 32 failed attempts each to 11,000 successful starts each. The variant with an empty seed went from one completed stencil call to 11,001 starts without deoptimization. Integer and floating-point sequence loops each kept 11,000 layout hits. The untaken comparison branch kept all its starts. The wide integer case still retired on all three entries.

[Snapshot comparison](../.cache/callproof/evidence.log) shows the difference. The object filter lost both speculative hints. Its comparison stayed generic and CPython's observed integer addition survived. The untaken branch lost its synthetic integer addition. The wide-integer case had no synthetic hints on either release. CPython recorded integer additions without a bound on their width.

The [late-change driver](../.cache/callproof/late.py) trained three separate caches per release, including a comparison arm that was initially skipped. It then changed the comparison, introduced an exception, replaced iteration and length, switched to wide integers and floats, and returned to the initial object inputs. [All 108 launches](../.cache/callproof/late.json) matched stock output across the four executables. [Entry statistics](../.cache/callproof/late.log) show the callback cases resuming Python and the plain repeat recovering native execution on a later launch.

## Whole processes

The [comparison driver](../.cache/callproof/matrix.py) uses four independent cache rounds per program with rotated release order. Each round has one fresh and three populated launches per release, and three launches each of stock and bundled Python. The driver checks output digests and working files. The first seven workloads are the background compilation sample from the previous study. Six related object-filter variants measure the changed behavior. The last four are controls. Report their geometric means separately to avoid overweighting related programs. Times are foreground medians in milliseconds. Wait is time spent after process exit waiting for descendants, summed across four fresh launches in seconds. [Raw results](../.cache/callproof/matrix.json) and [aggregation](../.cache/callproof/analyze.py) are local.

| Program | Stock | Bundled | Prior fresh | New fresh | Prior repeat | New repeat | Prior wait | New wait |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| tree | 160.95 | 142.84 | 171.99 | 174.28 | 161.30 | 158.76 | 8.58 | 8.66 |
| psro | 68.72 | 53.46 | 67.63 | 64.15 | 56.99 | 55.54 | 2.53 | 2.52 |
| _cpp_embed_headers | 50.15 | 43.27 | 54.69 | 53.85 | 45.29 | 46.58 | 3.35 | 3.29 |
| yaml | 47.17 | 36.66 | 48.78 | 44.51 | 37.01 | 39.44 | 2.69 | 2.72 |
| deltablue | 36.32 | 34.12 | 60.00 | 58.83 | 34.03 | 31.81 | 19.99 | 19.63 |
| barnes_hut | 39.79 | 39.62 | 59.73 | 57.32 | 40.25 | 44.81 | 14.32 | 14.29 |
| meteor | 89.69 | 89.60 | 110.28 | 102.56 | 93.32 | 91.15 | 7.45 | 7.24 |
| dispatch | 70.82 | 73.66 | 99.04 | 100.95 | 69.60 | 38.92 | 1.43 | 1.50 |
| items | 66.84 | 66.97 | 91.55 | 81.82 | 67.36 | 41.30 | 1.43 | 1.58 |
| frozen | 69.47 | 67.08 | 78.80 | 87.78 | 68.42 | 37.67 | 1.43 | 1.56 |
| ordinary | 68.22 | 67.29 | 79.51 | 80.76 | 68.22 | 38.37 | 1.39 | 1.50 |
| same | 52.03 | 50.61 | 63.98 | 61.30 | 50.59 | 31.82 | 1.36 | 1.45 |
| firstempty | 67.44 | 62.62 | 77.41 | 83.20 | 70.83 | 38.09 | 0.00 | 1.43 |
| numbers | 51.11 | 50.38 | 32.01 | 31.25 | 23.02 | 24.00 | 0.00 | 0.00 |
| ints | 52.82 | 51.41 | 32.39 | 30.64 | 24.90 | 24.77 | 0.00 | 0.00 |
| coldarm | 31.33 | 30.34 | 44.70 | 45.43 | 19.20 | 19.36 | 1.51 | 1.54 |
| arith | 23.99 | 20.37 | 32.58 | 31.59 | 23.51 | 23.75 | 1.40 | 1.43 |

Across the six object filters the repeat speedup was **1.741× against Slotguard**, 1.742× against stock and 1.711× against bundled Python. All six won against all three comparisons on populated caches. Fresh ratios were 0.990×, 0.801× and 0.786× respectively. Fresh launches lost to both Python baselines on all six. The cost after exit rose from 7.04 to 9.03 seconds across 24 fresh launches, including 1.43 seconds of new work on the previously skipped empty-seed program.

[Alternating release order](../.cache/callproof/controls.py) across [12 additional independent cache pairs per input](../.cache/callproof/controls.json) confirmed the direction. For the mixed filter and empty-seed case, the [median paired repeat ratios](../.cache/callproof/controls.log) were 1.719× and 1.799× for time and 1.813× and 1.948× for foreground cycles. Both won all 12 repeat pairs by both measures. Fresh elapsed ratios were 0.974× and 0.981×. Integer and float control loops had repeat cycle ratios of 0.993× and 1.017×.

The seven earlier applications measured 1.041× fresh and 0.991× repeat versus Slotguard, 0.866× and 1.071× versus stock, 0.769× and 0.950× versus bundled Python. Their post-exit wait totaled 58.91 and 58.36 seconds respectively for Slotguard and Callproof. The four independent controls measured 1.024× fresh and 0.987× repeat against Slotguard. The Windows jobs ran serially below normal priority with WSL available to the user's other work. Machine load varied during these measurements.

A separate [alternating order check](../.cache/callproof/repeat.py) of [168 populated pairs](../.cache/callproof/repeat.json) on the seven earlier applications gave [median paired foreground cycle ratios](../.cache/callproof/repeat.log) from 0.995× to 1.011×. The evidence supports a gain on the previously misclassified filters. There is no clear overall gain on these seven applications.

## Release verification

[Build and isolated smoke tests](../.cache/callproof/build.log) and [archive verification](../.cache/callproof/verified.log) passed. SHA-256 `27ad334b7737f1b18ab6737d34689aaa05795de7946cff0d64f53b90badfd916`. The [serial audit](../.cache/callproof/audit.log) matched 477 outputs and [168 function work records](../.cache/callproof/parity/work.json). All 114 checks passed. [Worker residency](../.cache/callproof/all_apps.json) stayed at 145 of 159 programs with the same 14 children.

[Backend, cache, launch and feedback tests](../.cache/callproof/backend.log) passed 167 cases, including [the evidence rules](../tests/test_training_feedback.py). [29 focused CLI tests](../.cache/callproof/cli.log) passed, including [late promotion after numeric misses](../tests/test_typed_run_cli.py), restored rows, direct numeric iteration and late sequence feedback. These are selected suites. The [ordinary entry comparison](../.cache/callproof/entries.log) on the earlier seven programs matched all 66 records from Slotguard, with 151,206 attempts, 805 exits and 36 retirements. The [capture](../.cache/callproof/capture.log) used separate fresh and populated caches. Launch statistics can include other calls in addition to typed entries.

## Reassessing integer width

The [arithmetic control](../.cache/callproof/arith.py) loads large integers from a sequence and feeds one addition into another. A [diagnostic replay](../.cache/callproof/width.py) used the observed start and two backedges, preserved the CPython iteration and comparison feedback and varied which of the two additions retained integer specialization. In the [replay results](../.cache/callproof/width.log) each row reports the input shift, retained addition indices, entry count, dispatcher delta, emitted exit counts, and two in-process times in milliseconds for 1,000 calls. The first timing precedes installation. The second follows the dispatcher sample, including any retirements.

At shifts 57 and 118, retaining either specialized addition led to 48 exits and no completions. Letting both use the existing generic arithmetic path restored 1,000 successful entries. At shift zero both paths completed all calls, but the fully specialized loop took 0.23 ms versus 3.59 ms for the generic path. Removing integer specialization unconditionally would sacrifice the small-value fast path. This experiment changes only an in-memory feedback copy and is excluded from all release results.

Next measure a shared fallback for exact integer arithmetic when a value or result exceeds machine width. Keep the fast path for small integers, avoid retry after observable work, test recovery from transient overflow and preserve custom operators. Compare costs with the existing checked and boxed operations before changing entry selection. For the 14 remaining standalone programs, the two permutation drivers still share generator and slice-update requirements.

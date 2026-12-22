# Retain observed recovery jumps after a mixed run

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[MixedEdges archive](../.cache/mixededges/final/recompyler-0.2.0-win-amd64.zip) · [Source manifest](../.cache/mixededges/source-state.json) · [Rearm comparison](NATIVE-START-RECOVERY-2026-12-20.md)

SHA-256 `a9426316f508bb8529f0e05121b2dfb7378326f331331d48d5d4d897954fbfaa`

## Diagnosis and change

A function can first miss on wide inputs, then complete most calls in the first tier. Rearm sampled wide locals at actual backward jumps and on return. Its exit processing discarded the additional jumps once first-tier completions exceeded misses. Both loops in a sequential reduction could run, yet the second jump alone reached the offline compiler. A narrow start needs a wide recovery entry for each reachable loop header. Without the earlier entry, even small inputs ran through boxed arithmetic.

The [prior replay](../.cache/rearm/proof.log) measured the effect of adding just the earlier jump to the recorded profile. The new [regression test](../tests/test_typed_run_cli.py) exercised 60 large then 340 small calls. The [initial result](../.cache/mixededges/before.log) had only one entry for two observed loops. Its control skipped the first loop in the watched call and correctly retained only one.

The [trainer](../src/recompyler/_run_training.py) now merges the existing observed width sites into the synthetic locations independently of the final miss ratio. They still require a real backward jump, a normal return, a nonzero width mask and an intersection with modeled sites. The final miss decision continues to govern layout eligibility and the use of completed first-tier hints. A useful layout can still remove the function from the training set. Existing admission, grouping, code generation and runtime checks are unchanged. There is no additional event, pass over bytecode or feedback format.

## Coverage

[Six arithmetic programs](../.cache/mixededges/cancel.py) matched [840 launches](../.cache/mixededges/cancel.log) across stock, bundled, Rearm and MixedEdges. These included mixed and wide training plus small-only, throwing and transient seeds on two programs. All [entry records](../.cache/mixededges/cancel.json) after the non-mixed seeds matched the prior release. The first tier still completed [1,430 of 1,700 calls](../.cache/mixededges/cancel/inverse/switch/mixededges/0-switch.log) when training the inverse reduction on mixed data.

[Eleven more programs](../.cache/mixededges/cross.py) matched [792 launches](../.cache/mixededges/cross.log) across the same four executables, covering skipped loops, multiple headers, exceptions, empty inputs, changed element types and visible counter updates. The [780 additional controls](../.cache/mixededges/extra.log) and [180 late changes](../.cache/mixededges/late.log) also matched, for 2,592 launches in all.

Seven programs gained a recovery site at a distinct header. On the switching repeat, inverse and weighted each completed 1,414 starts and 286 loop entries. The while, shifted difference, independent accumulator and indexed square variants each completed 984 starts and 216 loop entries. The indices case retained all 1,200 completions through the first loop after 16 failed starts. Rearm completed all these calls at a wide start. Switching the representation and entry mix can save work without increasing total completions.

Reset has two jumps to the same header. Cancellation allowed both paths to be observed. Positive input did not need the additional site. On [negative input](../.cache/mixededges/cancel/reset/switch/mixededges/10-negative.log) the earlier jump handled 1,700 calls with no misses. [Rearm](../.cache/mixededges/cancel/reset/switch/rearm/10-negative.log) recorded 16 failed starts and no loop attempts. Retain per-jump dispatch even when the loop body is shared.

## Whole processes on populated caches

The [fixed-root comparison](../.cache/mixededges/stable.py) used the mixed training cases above. Each mode ran in 24 pairs with launch order alternating and order of modes reversed. Every launch checked stdout. [Raw measurements](../.cache/mixededges/stable.json) and [summary](../.cache/mixededges/stable.log) separate foreground elapsed time and process cycles. The table uses geometric means of median paired ratios, Rearm divided by MixedEdges. Above one favors the new release.

| Header group | Input | Programs | Time ratio | Wins | Cycle ratio | Wins |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Distinct headers | switch | 7 | 1.134 | 143/168 | 1.144 | 150/168 |
| Distinct headers | small | 7 | 1.174 | 149/168 | 1.181 | 162/168 |
| Distinct headers | wide | 7 | 0.999 | 83/168 | 1.003 | 85/168 |
| Distinct headers | waves | 7 | 1.099 | 125/168 | 1.107 | 138/168 |
| Distinct headers | skip | 5 | 0.989 | 49/120 | 0.989 | 54/120 |
| Distinct headers | opaque | 2 | 1.340 | 48/48 | 1.353 | 48/48 |
| Distinct headers | negative | 2 | 0.986 | 21/48 | 0.986 | 19/48 |
| Shared header | switch | 1 | 0.997 | 10/24 | 0.988 | 8/24 |
| Shared header | small | 1 | 0.980 | 9/24 | 0.999 | 12/24 |
| Shared header | wide | 1 | 0.994 | 10/24 | 0.988 | 8/24 |
| Shared header | waves | 1 | 0.998 | 12/24 | 1.002 | 13/24 |
| Shared header | opaque | 1 | 1.001 | 12/24 | 0.998 | 10/24 |
| Shared header | negative | 1 | 1.100 | 18/24 | 1.090 | 22/24 |
| Controls | switch | 3 | 0.987 | 30/72 | 0.998 | 37/72 |
| Controls | small | 3 | 0.994 | 38/72 | 0.999 | 36/72 |
| Controls | wide | 3 | 1.007 | 38/72 | 1.010 | 38/72 |
| Controls | waves | 3 | 1.007 | 41/72 | 1.004 | 35/72 |
| Controls | skip | 2 | 0.999 | 24/48 | 0.998 | 23/48 |
| Controls | opaque | 1 | 0.987 | 10/24 | 0.998 | 12/24 |
| Controls | negative | 1 | 0.955 | 5/24 | 0.987 | 8/24 |

Switch puts small values between two wide phases. Waves repeats five changes. Skip bypasses the first loop. Opaque adds operator callbacks and exceptions after narrowing. Negative reverses signs. The distinct group includes inverse, weighted, indices, while, indexed, shifted and unrelated. Reset has two jumps to a shared header. Controls are carry, triple and fold. Carry already had both loop entries. Triple reused a first-tier layout and fold has one jump.

Weighted improved from 35.98 to 25.63 ms on switching input and from 32.95 to 21.37 ms on small input. Reset won 18 of 24 negative-input pairs at 1.100 in time. The five skip cases as a group measured 0.989 in both time and cycles. Indices won only seven of its 24 switch pairs at 0.965. Its first multiplication uses index zero. The narrow start retires, with the first loop continuing through the whole run.

## Fresh roots and controls

[Eight rounds](../.cache/mixededges/time.py) per program rotated the order of stock, bundled Python, Rearm and MixedEdges and reversed it on alternate rounds. Every root used switch, switch, wide, small, switch. Repeat is the mean of the second and final launches within each round. Values below are medians in ms from the [raw data](../.cache/mixededges/timing-inverse.json) and [summary](../.cache/mixededges/time.log). Drain is elapsed time after foreground exit until the process tree is idle. The WSL project remained available throughout.

| Program | Stock fresh | Bundled fresh | Prior fresh | New fresh | Prior drain | New drain | Stock repeat | Bundled repeat | Prior repeat | New repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| inverse | 27.60 | 29.04 | 35.08 | 36.22 | 444.21 | 445.98 | 29.28 | 27.06 | 26.05 | 22.41 |
| weighted | 36.97 | 36.40 | 36.26 | 35.80 | 543.17 | 528.29 | 35.74 | 34.63 | 32.80 | 23.79 |
| indices | 23.79 | 22.72 | 31.18 | 30.69 | 512.79 | 482.07 | 22.64 | 22.20 | 23.80 | 23.42 |
| while | 26.93 | 23.72 | 32.02 | 30.42 | 440.84 | 423.81 | 26.46 | 25.09 | 22.52 | 20.27 |
| indexed | 26.56 | 24.36 | 33.90 | 34.71 | 544.90 | 528.73 | 27.77 | 25.77 | 28.78 | 22.51 |
| shifted | 28.33 | 24.08 | 37.71 | 38.90 | 561.00 | 560.64 | 27.23 | 25.23 | 25.00 | 23.01 |
| unrelated | 23.26 | 20.26 | 31.84 | 32.64 | 492.37 | 492.72 | 22.30 | 20.80 | 23.55 | 21.25 |
| reset | 30.82 | 29.08 | 35.91 | 36.24 | 463.00 | 447.22 | 30.24 | 29.61 | 24.19 | 24.30 |
| carry | 28.46 | 27.14 | 41.88 | 41.08 | 710.74 | 701.67 | 30.70 | 26.35 | 24.74 | 24.69 |
| triple | 29.87 | 25.00 | 34.58 | 31.54 | 0.04 | 0.04 | 26.94 | 26.35 | 23.11 | 23.72 |
| fold | 27.55 | 23.66 | 34.89 | 35.91 | 419.94 | 411.91 | 25.43 | 22.78 | 24.20 | 24.72 |

For the first seven programs the geometric means of per-program median paired ratios against Rearm were 1.002 fresh and 1.176 repeat, with 26 and 49 wins out of 56. Repeat cycles measured 1.172 with 51 wins. Small repeats measured 1.172 and wide repeats 0.990. Post-exit drain measured 1.023, launch through drain 1.022 and total job CPU 1.006. The indices switch case won six of eight fresh-root repeat comparisons at 1.058. Its loss on fixed roots did not consistently repeat.

Geometric means of ratios of process medians were 0.803 fresh and 1.210 repeat vs stock, 0.745 and 1.142 vs bundled Python, 0.996 and 1.158 vs Rearm. The selection favors sequential loops that trained on mixed data. Fresh launches still cost more than either Python baseline on aggregate. The reset switch paired ratio was 0.990, with a cycle ratio of 0.934. Carry, triple and fold as a group measured 1.017 in switching repeat time and 1.002 in cycles.

## Release

The [serial audit](../.cache/mixededges/audit.log) against Rearm and the parity-1215 fixtures matched all 477 outputs, 168 function records and 114 additional checks. Worker residency stayed at 151 of 159 with no additions or losses. All [37 separate opcode cases](../.cache/mixededges/opcodes.json) retained worker reuse in four rounds with three steady requests. The [packaged source check](../.cache/mixededges/source_check.log) matched 290 files against extraction and the checkout after the [isolated build checks](../.cache/mixededges/build.log). Relative to Rearm, concurrent standalone changes include native bindings, extrema, integer math, stencil operations, dependency handling and launcher inputs. Treat worker results separately from ordinary training.

The [feedback comparison](../.cache/mixededges/profile.log) checked 17 primary and cross-loop inputs. For captured functions, widths and synthetic hints stayed identical and all prior locations remained. Eight acquired an additional jump. [The check](../.cache/mixededges/profile.py) matched added offsets against the source bytecode. The corresponding stored modules totaled 179,117 bytes before and 173,676 after. Six became smaller. Inverse grew by 410 bytes and reset by 22.

[50 selected CLI tests](../.cache/mixededges/cli.log) and [140 related checks](../.cache/mixededges/portable.log) with the launcher enabled passed, including the skipped first loop and shared header controls. In [seven ordinary applications](../.cache/mixededges/mixededges-capture.log), all [66 entry records](../.cache/mixededges/entries.log) matched Rearm with 151,206 attempts, 805 deoptimizations and 36 retirements. Total [stored bytes](../.cache/mixededges/reach.log) went from 1,272,621 to 1,274,636. Across [24 alternating pairs per program](../.cache/mixededges/repeat.log), the paired ratios were 0.996 in time and 1.005 in foreground cycles. There is no broad application speedup claim.

## Missed recovery when the first result is small

A [diagnostic copy](../.cache/mixededges/first.py) inspected the first three jumps at each site. For indices, the [integer masks](../.cache/mixededges/first.log) for the first loop were 0, 16, 16 on wide data. On small data they were 0, 0, 0. The first multiplication has coefficient zero, so no wide accumulator is visible at that first jump. The other four programs showed a wide accumulator immediately. The runtime checks the first fallback after retirement and stops watching if it sees no wide integer.

The first scalar-argument [experiment](../.cache/mixededges/position/mixededges/1.log) was covered by a restored layout. A shorter [control](../.cache/mixededges/coeff/mixededges/1.log) also stayed in the first tier. The [list version](../.cache/mixededges/factor.py) reached typed dispatch. It added then subtracted the same weighted sum, varying the first coefficient in the list on a single cache. The input contained 180 wide calls, 3,900 small calls and 320 wide calls. With coefficient zero all 4,400 calls used the fallback loop after 16 start misses. With coefficient one the start succeeded 3,884 times and the loop completed 516 times. Coefficients −1 and 2 reproduced those counts. All output hashes matched stock and bundled Python.

[24 alternating comparisons](../.cache/mixededges/factor.log) measured 38.13 ms at zero vs 23.50 ms at one on MixedEdges, winning all 24 in time and cycles at one. Rearm measured 38.71 vs 38.96 ms. Treat this as an opportunity estimate from a controlled change to the input. A future recovery scheme must preserve stable wide traffic and bound failed retries. Look for evidence at the failed operation that can distinguish a wide input from its small result without polling every operation.

## Separate arithmetic experiment

An [in-memory compiler trial](../.cache/mixededges/trial.py) used the packaged runtime and saved [Rearm observations](../.cache/rearm/why.log) to extend guarded exact-integer arithmetic to floor division and remainder. It tested nonzero one-digit divisors of either sign, with magnitude below 2³⁰. Larger divisors resume before the operation. The local CPython fork checks for signals in its multidigit division algorithm and can delegate very large division to Python. The trial used the existing Python number APIs and still depends on the runtime.

[Direct medians](../.cache/mixededges/trial.log) cover 1,000 calls in 12 rounds after warmup. The control is the original compiler with the same recorded feedback after retirement. A rolling average took 8.198 ms on the original path, 7.008 ms in uncompiled bundled Python and 5.635 ms in the trial. The quotient sum took 8.358, 7.393 and 6.380 ms respectively. Both trial bodies completed 1,000 native calls. Remainder still lacked any recorded width. Forcing a wide accumulator experimentally reduced it to 3.317 ms from 5.046 ms uncompiled. A large modulus stayed on fallback. The [28 additional controls](../.cache/mixededges/trial-controls.log) checked output, callbacks and deoptimization on zero, subclasses, signed boundaries, non-integers and large operands. Only the explicit forced profile exercised wide remainder in those controls.

Use MixedEdges as the next verified local baseline. The release contains neither the arithmetic experiment nor an additional recovery policy. Prioritize the measured quotient and average cases with real training evidence, fresh launches, changed operands, unsupported shapes, guard re-entry and cache identity. No Git commit was made.

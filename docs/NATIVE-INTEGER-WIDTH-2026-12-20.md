# Integer width in ordinary frame training

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Longslots](../.cache/longslots/final/recompyler-0.2.0-win-amd64.zip) extends the ordinary typed compiler from [Callproof](NATIVE-TRAINING-EVIDENCE-2026-12-20.md). Integer addition, subtraction and multiplication now use width evidence alongside type specialization. Standalone recipe selection is unchanged.

## What the evidence means

The [original replay](../.cache/callproof/width.log) showed that CPython's integer specialization could coexist with values too large for the native representation. Removing both integer additions from specialization restored 1,000 completed calls on wide inputs but cost most of the small-integer speedup. In a [second replay](../.cache/wideprofile/slots.py), marking the accumulator alone [still gave no completions](../.cache/wideprofile/slots.log) for both shifts 57 and 118. At shift 118, adding the loop item recovered only five. Including the other input recovered all 1,000 on both widths.

1. When a start or backward jump reaches the training threshold, the [frame adapter](../src/recompyler/ir/_fork_entry_native.c) checks the matching optimized frame. It skips missing or tagged slots and uses exact integer layout on the pinned fork. At least three base-2³⁰ digits means magnitude at least 2⁶⁰. This is the guard boundary in the frame unboxer. Sampling skips functions with more than 64 locals. No container traversal, Python conversions, local dictionary materialization or retained operand references.
2. [Training](../src/recompyler/_run_training.py) merges the bits for a code object before publishing its observations. [The worker](../src/recompyler/_run_cache_worker.py) reads an optional trailing mask. A complemented local index is negative, disjoint from all bytecode offsets. These hints participate in the existing [training object profile](../src/recompyler/ir/typed_cache.py). Old records with no mask still work. A slot absent from the mask is unknown. All small-integer guards still apply.
3. The [typed planner](../src/recompyler/ir/typed.py) follows wide stores backwards across copies, local bindings, block arguments and specialized integer additions, subtractions and multiplications, including augmented assignments. The existing arbitrary-precision recurrence handling propagates forward. The [shared graph traversal](../src/recompyler/_stencil_analysis.py) also serves typed return selection and the [stencil identity check](../src/recompyler/_stencil_compile.py). Only width analysis follows arithmetic. Indexing stops the backwards walk.
4. [The frame provider](../src/recompyler/_source_frames_native.c) resolves CPython's three exact integer number slots per runtime. The emitter checks both operand types before calling, handles ownership and publishes a failing operation to Python on an error. A user-defined operator resumes Python before the operation runs. Integer subclasses cannot enter these slots using a hint.

## An identity bug exposed by widening

The initial [width experiment](../.cache/wideprofile/probes.log) kept the older generic multiplication shortcut. For `1 * x` on a large integer the shortcut returned its input. The [original identity probe](../.cache/wideprofile/identity.log) reproduced a wrong answer both at the caller and for an in-function `is` test. The final emitter lets the integer slot choose the result. The [same probe](../.cache/longslots/identity.log) now matches both values and identities with two completions and no exits. The intermediate build is excluded from release comparisons.

## Verification and reach

The [candidate archive](../.cache/longslots/verified.log) has SHA-256 `36249499f3df539880823fc15f2eddbe0b4a274fc9bf07df9a4be5026f3d7e38`. Keep Callproof as the accepted reference. The checkout is ahead of it.

- The [serial audit](../.cache/longslots/audit.log) against Callproof matched all 477 outputs, 168 function records and 114 checks. Worker routes stayed at 145 residents of 159. Finishing arithmetic inside an ordinary Python frame does not move a program out of the child process.
- [Backend](../.cache/longslots/backend.log), [selected CLI](../.cache/longslots/cli.log) and [typed](../.cache/longslots/tier.log) suites passed 173, 33 and 115 tests respectively. See the [representation and identity checks](../tests/test_typed_wide_feedback.py) and [launcher regression](../tests/test_typed_run_cli.py).
- The [instrumented probes](../.cache/longslots/probes.log) checked stock output and each release on fresh and twice-populated runs. Callproof retired all available entries on each of ten wide inputs. Longslots completed 50,500 starts across those ten in the last repeat with zero deoptimizations. [Reading the snapshots](../.cache/longslots/evidence.log) shows that a large product of narrow factors, a sum of smaller operands and a transient large item all widened from a single observed accumulator. The index stayed narrow. The two controls exercise all-small inputs and an unrelated large local.
- Three training seeds and 15 launches per seed and runtime in [changing inputs](../.cache/longslots/late.py) produced [180 matching results](../.cache/longslots/late.log) across stock, bundled Python and both releases. These include subclass callbacks, exceptions, changing iteration and length, mixed widths, floats and 500-bit magnitudes. A narrow cache can still retire on wider data.

## Changing widths

[One unchanged script](../.cache/longslots/mixed.py) took its input shift from the command line. Each release trained separate caches on shifts 0 and 118. [Twelve rotating runs per cell](../.cache/longslots/mixed.json) gave the following medians. Cycles are foreground process cycles in millions.

| Training | Use | Callproof ms | Longslots ms | Callproof cycles | Longslots cycles |
|---|---|---:|---:|---:|---:|
| Small | Small | 16.10 | 17.25 | 70.38 | 71.53 |
| Wide | Small | 16.70 | 32.96 | 72.10 | 139.06 |
| Small | Wide | 57.14 | 58.94 | 243.95 | 242.72 |
| Wide | Wide | 55.99 | 49.06 | 246.90 | 218.15 |

The wide-trained version traded about 7 ms saved on a wide launch for 16 ms lost on a small launch. A width observation explains why an unboxed loop failed during training. It does not predict the width of all future inputs.

## Process comparison

The [timing driver](../.cache/longslots/matrix.py) ran four rounds per input, rotating or reversing the order. Each round used three stock and three bundled runs, then one fresh and three populated launches per release in their assigned order. The [records](../.cache/longslots/matrix.json) include stdout digests and separate time to drain descendants. The driver checked exit status, stderr and the file tree after each lane. No stats flags. Times are process medians in milliseconds. Wait columns total the four fresh background waits in seconds. P denotes Callproof and L denotes Longslots.

| Input | Stock | Bundled | P fresh | L fresh | P repeat | L repeat | P wait | L wait |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tree | 128.02 | 120.76 | 132.74 | 131.63 | 127.19 | 129.09 | 6.60 | 6.48 |
| psro | 66.23 | 50.24 | 65.31 | 72.06 | 52.86 | 53.43 | 2.37 | 2.38 |
| _cpp_embed_headers | 48.10 | 41.24 | 54.72 | 65.01 | 44.24 | 45.17 | 3.18 | 3.17 |
| yaml | 46.60 | 35.03 | 43.33 | 44.30 | 35.58 | 37.46 | 2.51 | 2.52 |
| deltablue | 28.20 | 28.89 | 47.34 | 49.56 | 27.29 | 28.47 | 16.02 | 16.03 |
| barnes_hut | 41.42 | 35.62 | 49.03 | 50.99 | 38.59 | 39.00 | 13.19 | 13.42 |
| meteor | 87.69 | 88.68 | 100.69 | 103.48 | 93.72 | 88.13 | 7.39 | 7.10 |
| arith | 24.58 | 21.95 | 35.16 | 36.07 | 22.71 | 24.46 | 1.45 | 1.62 |
| wideadd | 56.44 | 53.87 | 66.96 | 72.03 | 56.18 | 55.70 | 1.44 | 1.59 |
| widesub | 54.13 | 52.67 | 61.86 | 63.74 | 56.16 | 52.39 | 1.39 | 1.55 |
| wideprod | 59.21 | 55.70 | 65.58 | 66.91 | 57.54 | 53.64 | 1.40 | 1.52 |
| widefold | 87.57 | 89.31 | 97.67 | 97.48 | 89.45 | 79.22 | 1.44 | 1.68 |
| partial | 51.62 | 51.91 | 63.49 | 63.59 | 53.20 | 49.13 | 1.44 | 1.50 |
| index | 63.57 | 58.32 | 75.54 | 72.83 | 59.90 | 57.81 | 1.44 | 1.74 |
| offset | 52.12 | 51.73 | 59.00 | 62.61 | 51.93 | 49.79 | 1.42 | 1.50 |
| copied | 56.49 | 53.66 | 69.70 | 64.84 | 56.97 | 53.71 | 1.41 | 1.58 |
| transient | 37.14 | 34.97 | 46.14 | 44.56 | 35.35 | 36.36 | 1.46 | 1.54 |
| narrow | 42.41 | 42.17 | 53.99 | 54.44 | 18.50 | 20.85 | 1.55 | 1.56 |
| unused | 38.40 | 38.82 | 53.39 | 49.54 | 18.59 | 19.23 | 1.60 | 1.57 |

Geometric means of the ratios of input medians, with larger than one favoring Longslots.

| Group | Fresh vs P | Fresh vs stock | Fresh vs bundled | Repeat vs P | Repeat vs stock | Repeat vs bundled | Wait P to L, seconds |
|---|---:|---:|---:|---:|---:|---:|---:|
| Seven applications | 0.945 | 0.831 | 0.731 | 0.987 | 1.079 | 0.950 | 51.26 to 51.11 |
| Ten wide inputs | 0.994 | 0.830 | 0.795 | 1.039 | 1.053 | 1.008 | 14.28 to 15.82 |
| Two controls | 1.034 | 0.777 | 0.779 | 0.926 | 2.016 | 2.021 | 3.14 to 3.13 |

The [seven instrumented application repeats](../.cache/longslots/entries.log) retained 66 matching entries, 151,206 attempts, 805 deoptimizations and 36 retirements. Four fresh samples are weak evidence for changes of a few milliseconds. The wide group consists of related arithmetic filters, so the gain is local to that experiment.

[Alternating release pairs](../.cache/longslots/controls.log) with 12 new cache roots per release per input gave the following repeat results. Ratios are medians of paired ratios. Wins count the pairs favoring Longslots.

| Input | Callproof ms | Longslots ms | Paired speed | Wins | Paired cycle ratio | Cycle wins |
|---|---:|---:|---:|---:|---:|---:|
| Wide addition | 58.13 | 55.96 | 1.017 | 7 | 1.034 | 11 |
| Product | 62.46 | 56.06 | 1.142 | 12 | 1.159 | 12 |
| Transient | 38.73 | 36.86 | 1.038 | 10 | 1.066 | 11 |
| Small | 20.41 | 21.83 | 0.942 | 2 | 0.972 | 3 |

The narrow control also slowed on unchanged input. [Another 24 populated pairs per application](../.cache/longslots/repeat.log) put the seven paired median ratios between 0.985 and 1.015 for elapsed time and between 0.991 and 1.011 for foreground cycles. No broad application gain emerged.

## Separating start and loop entries

The [in-memory trial](../.cache/longslots/split.py) combined the unboxed start with boxed loop entries from the same code and training snapshot. The existing interpreter continuation preserves completed iterations. The next backward jump enters the wide version. In [1,000-call batches](../.cache/longslots/split.log), wide addition recovered all 1,000 completions after 16 start misses. Small-first addition took 0.36 ms with this split and 3.10 ms with all-boxed entries. Small calls after sustained wide traffic took 2.95 ms with the split because the narrow start had already retired. This experiment times functions inside one process.

An initial trial on a copied runtime changed the compiler after packaging. The compiler identity check correctly prevented trained entry delivery. Discard all numbers from `.cache/splittrial`. The [separate source build](../.cache/bw/build.log) includes the experimental [start policy](../.cache/bw/source/src/recompyler/ir/typed.py) before packaging.

The [rebuilt experiment](../.cache/bw/probes.log) delivered entries on all 12 inputs and matched stock output. For the ten wide inputs the final repeat completed 50,495 calls via backedges and five via starts, with 203 start deoptimizations and ten start retirements. The controls both completed 5,500 starts without deoptimizations. The first iterations on the wide path can use Python.

[Another 18 rotating process runs per cell](../.cache/bw/mixed.json) held the script and arguments fixed across all three builds. After wide training, small launches took 18.83 ms on Callproof, 34.59 ms on Longslots and 18.72 ms on the split. Wide launches took 54.74, 48.21 and 49.05 ms respectively. The split restored narrow performance across launches with a small cost on stable wide inputs. This is an experimental build without a release audit. Require a usable loop entry before changing the start policy, then repeat the comparisons against Callproof.

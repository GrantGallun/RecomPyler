# RecomPyler storage across branches and calls

## What the compiler now proves

The planner follows the range induction variable through copies and constant offsets. At a control-flow join it retains an offset only when all incoming paths agree. It separately tracks whether any or all paths wrote the current element. This lets the same proof handle an if/else with two loop backedges, a shared store after a conditional and reads after writes. Inlined list helpers go through the original ownership, escape and identity checks before this optimization. Changing an inlined function or its code still invalidates the installation.

| Future reads | Representation | Required checks |
| --- | --- | --- |
| No observable elements | No backing array during the loop | All writes through the proven index, no escapes |
| One or two previous elements | Raw scalar slots | Original fill on missing writes, minimum length for negative indexing, stage a write when it could destroy a live value |
| Longer history on a large traversal | Power-of-two circular buffer | Every path writes, no read of the old current element, at most 1,024 stored words |
| Shorter input to that same compiled function | Original indexed list loop | Branch before allocation, with all original checks |
| Uncertain index, observable alias or unsupported control flow | Original compiler path | No dependence assumed |

If a loop reads `a[i-k]` after writing `a[i]`, the two indices can refer to the same element when `len(a) == k`. The scalar path restarts in Python if it cannot preserve that behavior. A circular layout keeps the logical length for final negative indices, including non-power-of-two input lengths. It retains a full-size allocation probe to preserve the prior allocation failure path. Only the working storage retained during the loop shrinks. This does not promise a proportional reduction in peak memory.

## Measurements

The baseline is the previous Windows portable build `storage-1215` at 2ff610d2. Times below are paired medians in milliseconds on this machine with alternating process order and a warmup pair removed. The harness checks complete stdout against CPython. Ratios above one favor the candidate.

### Native sessions

The following 12-pair runs used `window-select-1215`. The later changes affected ordinary warm launch selection. The before and after session counters showed the same number of native calls in each row.

| Case | Job before | Job after | Speedup | Job wins | Process speedup |
| --- | ---: | ---: | ---: | ---: | ---: |
| pair | 32.602 | 16.917 | 1.927x | 12/12 | 1.357x |
| branch | 29.478 | 24.206 | 1.218x | 12/12 | 1.056x |
| both | 32.594 | 22.636 | 1.440x | 12/12 | 1.223x |
| cond | 32.477 | 24.938 | 1.302x | 12/12 | 1.132x |
| skip | 22.246 | 21.023 | 1.058x | 11/12 | 0.995x |
| four | 28.759 | 28.553 | 1.007x | 7/12 | 1.010x |
| reread | 26.575 | 20.642 | 1.287x | 12/12 | 1.148x |
| helper_read | 34.454 | 21.183 | 1.627x | 12/12 | 1.286x |
| helper_write | 33.442 | 19.612 | 1.705x | 12/12 | 1.231x |
| rolling | 13.606 | 13.881 | 0.980x | 4/12 | 0.987x |
| scratch | 15.332 | 15.415 | 0.995x | 6/12 | 1.009x |
| delay | 25.886 | 22.871 | 1.132x | 12/12 | 1.034x |
| long_delay | 43.221 | 26.311 | 1.643x | 12/12 | 1.315x |
| mixed_delay | 32.660 | 32.686 | 0.999x | 4/12 | 0.991x |

The four-word scalar prototype took 51.291 ms versus 28.501 ms before the change. An unconditional circular buffer still cost about 6% extra for two 20,000-element jobs. A seven-size sweep comparing the original and circular implementations showed consistent gains on all three tested distances from 131,072 elements onward. The final rule uses that measured cutoff, which may vary by hardware. At exactly 131,072 elements, a follow-up with the size check enabled won 8/8 pairs per workload, with job speedups of 1.604x, 1.787x and 1.656x for distances 4, 15 and 256. In the two-million-element case with distance 256, only 256 elements are logically live in the circular buffer. The runtime reserves its existing 1,024-word inline allocation.

### Ordinary warm launches

These are process times on the final `storage-entry-1215` build including launch, cache lookup and output. Each side trained its own cache. Each case won 12/12 alternating pairs. When a generator has no module-level binding, the launcher watches actual calls with a limited callback budget. It can restore the guarded plan before the first call and avoid unused branches.

| Workload | Baseline ms | Final ms | Process speedup |
| --- | ---: | ---: | ---: |
| Two previous elements | 256.648 | 44.816 | 5.727x |
| Branching recurrence | 245.163 | 53.465 | 4.586x |
| Inlined helper write | 65.652 | 49.642 | 1.323x |
| Two million elements, distance 256 | 356.461 | 54.704 | 6.516x |

The first two baseline programs retired after 16 failed native attempts. The long-delay baseline deoptimized on all ten calls. These gains include avoiding Python fallback. The inlined helper ran natively on both sides.

### Standard suite

Sixteen pairs per workload comparing the final archive's launcher with the previous build gave geometric mean ratios of **0.989x process and 1.003x job**. The 12 cases had unchanged native call counts. There is no measured suite-wide speedup. Word scoring had the largest process slowdown and Mandelbrot had the largest job slowdown.

| Workload | Process ratio | Job ratio | Job wins |
| --- | ---: | ---: | ---: |
| nbody | 0.978x | 0.974x | 5/16 |
| spectral_norm | 0.973x | 0.991x | 8/16 |
| fannkuch | 1.025x | 1.026x | 8/16 |
| mandelbrot | 0.975x | 0.970x | 3/16 |
| dijkstra | 1.026x | 1.009x | 9/16 |
| text_lexer | 1.018x | 0.995x | 7/16 |
| monte_carlo | 0.957x | 0.989x | 5/16 |
| word_score | 0.938x | 0.996x | 7/16 |
| recursion | 1.011x | 1.055x | 10/16 |
| ray_oop | 0.961x | 1.004x | 8/16 |
| dict_int_dp | 0.995x | 1.013x | 7/16 |
| array_math | 1.019x | 1.018x | 7/16 |

## Verification

The compiler, runtime and launcher regression suites passed 1,200 tests and 14 subtests. The 657 generated branch programs each ran on 11 input sizes against CPython. They cover 7,227 comparisons of values or exception messages. Other tests exercise non-power-of-two sizes, shifted accesses, signed zero, helper replacement, the exact size boundary, multiple writes and skipped paths. The packaged launcher passed 2,279 additional differential checks. The extracted ZIP matched all 1,710 staged entries, ran three examples, and produced identical stdout to CPython for the 12 standard programs on both first and repeat launches.

The final source revision is 6a13758e. The Windows archive SHA-256 is `60afaeb1a5a2a9e9175f3b48cc11416bea337d39b50b0115e901d79f620f3189`.

## Reproduction

Run the following from the repository after building the two revisions with matching runtime and compiler settings. Timings vary. These commands run the final launcher for every comparison.

```powershell
$old = 'dist/storage-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$new = 'dist/storage-entry-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
python tools/kernel_lab/bench_storage.py $old $new --pairs 12 --cases pair branch both cond skip four reread helper_read helper_write rolling scratch delay long_delay mixed_delay
python tools/kernel_lab/bench_storage.py $old $new --pairs 8 --elements 131072 --cases four delay long_delay
python tools/kernel_lab/bench_storage.py $old $new --pairs 12 --warm --cases long_delay pair branch helper_write
python tools/kernel_lab/bench_stencil_fusion.py --suite --previous $old --launcher $new --pairs 16
```

The transformation currently requires one private numeric list and a proven full traversal. A helper must already be eligible for guarded inlining. The next substantial extension is handling several buffers with independent lifetimes while preserving aliases and reconstructing observable containers when execution exits to Python.

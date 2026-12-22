# Dictionary coverage, indexed reads and loop-carried registers

December 13, 2026 · Windows x64 · Ryzen 7 9800X3D · CPython 3.14 fork

The previous release candidate was built from the first register fusion pass
(`fusion-1214`, through a9e09dc9). The new candidate (`carry-1214`, through
a638f37f) raised the number of suite workloads with at least one native
completion from **8 to 10 of 12**. Median job time improved by 1.187×
geometric mean and whole-process time by 1.038×. The dictionary workload
accounts for much of the improvement. Removing it leaves **1.061× per job**
and **1.011× per process**.

## Why these workloads changed

- **Dictionary memoization.** The compiler rejected nonempty `BUILD_MAP`.
  A nonescaping local dictionary can now start with integer keys and
  homogeneous integer or float values. The compiler inserts the evaluated
  pairs in order using the existing native dictionary helpers. Duplicate
  keys overwrite their values and keep the original position.
- **Word scoring.** Type inference counted the key in `total += weights[key]`
  as a numeric operand. A key used by a membership test or a mapping write
  now carries that evidence into other lookups. Exact dictionary and key
  guards prevent calls into custom equality or hashing during native reads.
  The read helpers distinguish a missing subscript from a defaulted get.
  Partial resume points preserve previously committed counter updates.
  This workload completed five native calls despite having zero register
  fusion groups.
- **Indexed data and fields.** Guarded native array reads and object-field
  reads now supply register operands. Indexed loads normalize negative
  indices, then check unsigned bounds. Writes remain barriers. Writable
  descriptors still fall back to Python.
- **Loop state.** The x64 stitcher recognizes single-entry unit-step range
  loops with a straight-line body of up to 24 supported operations. It
  keeps the cursor, bound and one accumulator in registers. The body must
  read the incoming accumulator before defining it and write it last.
  The initial bound check skips writeback for an empty range. The loop
  still polls on each iteration and preserves checked failures. Interior
  branch targets, unknown effects, partial resume maps, register pressure
  and larger generated code prevent the loop optimization.

## Direct comparison of the packages

Both launchers used `session --native --stats` with fusion on, one job per
fresh process for the suite, one warm-up per side and 12 alternating pairs.
The benchmark checked complete stdout against stock Python 3.14.4 for each
run and checked stable counters per side. Times are medians in milliseconds.
The job timer includes compilation. Process time also includes startup and
shutdown. Native hits count completed entries, with no claim of full native
coverage for a script. None of these twelve workloads selected the new
register loop. The separate arithmetic tests below exercised it.

| Workload | Native hits old → new | Job ms old → new | Job ratio | Job wins / 12 | Process ratio |
|---|---:|---:|---:|---:|---:|
| N-body | 2 → 2 | 6.697 → 6.098 | 1.098× | 11 | 1.063× |
| Spectral norm | 40 → 40 | 6.120 → 5.498 | 1.113× | 11 | 1.023× |
| Fannkuch | 1 → 1 | 37.724 → 34.389 | 1.097× | 8 | 1.025× |
| Mandelbrot | 1 → 1 | 9.588 → 8.430 | 1.137× | 10 | 0.985× |
| Dijkstra | 0 → 0 | 40.072 → 39.891 | 1.005× | 5 | 1.015× |
| Text lexer | 5 → 5 | 6.221 → 6.259 | 0.994× | 5 | 0.977× |
| Monte Carlo | 1 → 1 | 5.123 → 5.159 | 0.993× | 4 | 0.985× |
| Word score | 0 → 5 | 14.986 → 12.758 | 1.175× | 11 | 1.007× |
| Recursion | 1 → 1 | 80.738 → 75.029 | 1.076× | 11 | 1.069× |
| Ray tracing | 0 → 0 | 9.361 → 9.408 | 0.995× | 5 | 0.974× |
| Dictionary DP | 0 → 1 | 24.659 → 6.048 | 4.077× | 12 | 1.386× |
| Array math | 2 → 2 | 236.170 → 234.779 | 1.006× | 5 | 1.005× |

Controls moved in both directions. Small process differences remain
inconclusive. Dijkstra needs support for seeded, growable local lists and
nested adjacency reads. Ray tracing needs separate layouts for two object
sequences. The static analysis currently only accepts one. Default warm
Tier-1 runs and third-party package benchmarks were outside this experiment.

## Arithmetic and indexed kernels

The first two columns compare the new build against itself with register
fusion disabled and enabled. The same typed program is installed on each
side, installation time is excluded and each result must match Python with
a native hit. The last two columns compare the **previous package to the
new package**, both with fusion enabled, for eight jobs per process over
12 alternating pairs. Every new job installed a register loop.

| Workload | Kernel ms off → on | Kernel ratio (wins / 32) | Eight jobs ratio | Process ratio (wins / 12) |
|---|---:|---:|---:|---:|
| Logistic recurrence | 7.317 → 1.852 | 3.952× (32) | 1.772× | 1.247× (12) |
| Weighted integer sum | 1.642 → 0.903 | 1.819× (32) | 1.083× | 1.020× (8) |
| Masked recurrence | 1.491 → 1.445 | 1.032× (21) | 1.003× | 1.029× (8) |
| Sum of ratios | 4.517 → 1.304 | 3.465× (32) | 1.925× | 1.253× (12) |
| Float list dot product | 1.769 → 0.983 | 1.801× (32) | 1.204× | 1.087× (10) |

The masked recurrence remains effectively flat in the package comparison.
Installation overhead also varies. For the weighted sum the median rose from
6.6 to 17.0 μs with fusion on, so tiny inputs may not recover the cost.

## Reproduction

The targeted test selection passed all 329 cases on the patched runtime.
It includes 480 generated integer and floating-point expressions, 128
randomized slot programs, duplicate dictionary keys, missing keys after
counter updates, aliasing, negative indices, empty and consecutive loops,
overflow and zero division. ZIP integrity and the packaged adapter and
changed Python modules were checked against the checkout.

```powershell
$py = "../cpython-rp-pgo/PCbuild/amd64/python.exe"
$prev = "dist/fusion-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$exe = "dist/carry-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$env:PYTHONPATH = (Resolve-Path src).Path
$env:PYTHON_JIT = "0"
& $py -m pytest -q tests/test_stencil_mappings.py tests/test_stencil_fusion.py tests/test_native_session.py tests/test_session_policy.py tests/test_session.py tests/test_portable_imports.py tests/test_runner_startup.py tests/test_array_loops.py tests/test_typed_run_cli.py tests/test_numpy_fusion_fp.py tests/test_instruction_stream.py tests/test_stencil_expanded.py tests/test_stencil_masked_arithmetic.py tests/test_typed_start_profitability.py
& $py tools/kernel_lab/bench_stencil_fusion.py --pairs 32
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 12 --repeat 8
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 12 --suite
```

The counter triples printed by the benchmark are static groups, native
completions and register loops, in that order. The previous package predates
the last counter. The new ZIP has SHA-256
`a9c284c087a669fea872df60f445c5b6017c6148a7157126fbe3944e8bbdf2e1`.

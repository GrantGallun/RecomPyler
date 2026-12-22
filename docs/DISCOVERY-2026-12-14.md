# Finding hot calls behind setup loops

December 14, 2026 · Ryzen 7 9800X3D · Windows x64 · CPython 3.14 fork

The previous portable build was `layouts-1214` (runtime through e8d2806a).
The new build is `discovery-1214` (runtime through 5240bbeb). Both launchers
used `session --native --stats` with register fusion enabled. These comparisons
measure the change between builds. Stock Python supplied the output reference.

## Paired sessions

The harness checked counters once on each side, then alternated launch
order across 12 pairs per workload. Each process ran one job. Every output
matched the reference byte for byte and the counters were stable within each
build. Job time includes compilation and execution. Process time includes
launcher startup and shutdown. Ratios use old median divided by new median.
Wins count faster jobs within pairs.

| Workload | Job ms | Job ratio | Process ms | Process ratio | Job wins |
|---|---:|---:|---:|---:|---:|
| N-body | 6.179 → 6.161 | 1.003× | 59.923 → 58.612 | 1.022× | 5/12 |
| Spectral norm | 5.489 → 5.421 | 1.012× | 55.746 → 55.888 | 0.997× | 5/12 |
| Fannkuch | 30.114 → 28.624 | 1.052× | 83.288 → 82.106 | 1.014× | 9/12 |
| Mandelbrot | 7.849 → 7.957 | 0.986× | 59.613 → 57.782 | 1.032× | 2/12 |
| Dijkstra | 7.753 → 7.364 | 1.053× | 61.704 → 62.167 | 0.993× | 9/12 |
| Text lexer | 6.588 → 6.662 | 0.989× | 61.056 → 61.032 | 1.000× | 7/12 |
| Monte Carlo | 4.955 → 4.920 | 1.007× | 55.020 → 55.707 | 0.988× | 5/12 |
| Word score | 12.285 → 12.117 | 1.014× | 65.737 → 66.401 | 0.990× | 7/12 |
| Recursion | 76.142 → 24.694 | 3.083× | 126.734 → 75.144 | 1.687× | 12/12 |
| Ray tracing | 4.003 → 4.085 | 0.980× | 57.741 → 54.052 | 1.068× | 4/12 |
| Dictionary DP | 5.785 → 5.859 | 0.988× | 54.794 → 57.660 | 0.950× | 3/12 |
| Array math | 226.765 → 12.324 | 18.400× | 280.311 → 66.370 | 4.223× | 12/12 |
| **Geometric mean** | | **1.410×** | | **1.183×** | |

Removing array math and recursion gives 1.008× per job and 1.005× per
process. The gains are concentrated in those two workloads. With four jobs
in one process and four alternating pairs, total process speedups were 10.225×
for array math and 2.423× for recursion. All four pairs favored the new build.

## What the hit counters hid

Previously, installing a loop region for a list comprehension ended the search
for callees in its wrapper. The two array math hits came from setup. The new
session watches live calls for eligible wrappers and leaves closed-form
reductions and standalone regions alone. Calling the three array kernels now
accounts for 155 whole-function completions (100 SAXPY, 40 convolution,
15 softmax). The recursion case still reports a single completion, but it is
now a function instead of a setup region. Session stats expose both counts.
The session can still miss calls through indirect dispatch or outside its
bounded set of script functions. The normal `run` path already looked for
global callees and uses separate training and warm-cache logic.

## Compiler and runtime

- Two live reductions can cross a backedge in registers, including values
  written before the final operation. Register pressure can force a
  single-accumulator plan or regular stencils.
- Fused groups can finish with a checked store, taking a value and index
  directly from registers. No later array access moves across that write.
- The compiler can lift invariant scalar calculations and read-only array
  loads above a guarded range. Empty loops skip speculative work. Helpers,
  writes, interior branches and partial resume maps block this pass.
- Flat and nested integer inputs use a compact integer fast path with exact
  type checks and checked conversion for wider values. Each call rereads
  mutable inputs.
- Direct helpers can use guarded `len` on borrowed read-only numeric buffers.
  Invalid keyword binding of positional-only parameters returns to Python.
  General recursive call support still has arity and type limits.

## Separate checks

For normal `run` launches, each launcher trained its own cache before timing.
A 12-pair check gave 0.876× on array math and 0.994× on recursion.
A fresh 48-pair check gave 1.056× (28 wins, 37.070 → 35.108 ms) and
1.008× (27 wins, 41.902 → 41.585 ms). The array result changed direction.
There is no reliable evidence here of a repeat-launch improvement.

The AVX2 experiment in `tools/kernel_lab/bench_stencil_simd.py` translates
the slot operations of simple Python loops over double arrays to a vector
schedule. It stays outside the runtime. The comparison used the merged
adapter, 64 alternating pairs after two warmups, and verified every output
byte. It excludes schedule derivation and scalar installation. The vector
time includes kernel compilation, guards, scratch allocation and copy-back.

| Elements | SAXPY scalar → AVX2, µs | Ratio | Blend scalar → AVX2, µs | Ratio |
|---:|---:|---:|---:|---:|
| 2,048 | 3.30 → 6.40 | 0.52× | 3.70 → 6.50 | 0.57× |
| 8,192 | 12.60 → 9.30 | 1.35× | 14.20 → 9.60 | 1.48× |
| 20,000 | 29.50 → 15.55 | 1.90× | 33.60 → 15.60 | 2.15× |
| 65,537 | 100.20 → 42.35 | 2.37× | 115.65 → 43.60 | 2.65× |

This is a single-threaded experiment. The backend releases the GIL and
does not poll for pending interpreter work during a kernel. Integration
needs safe handling of concurrent mutation, pending signals and interrupted
writeback. Small inputs also lose to setup costs.

## Verification and reproduction

379 targeted tests passed. They include 192 generated integer and float
programs combining reductions and stores on empty and nonempty arrays,
and checks that the array and recursion wrappers actually enter whole
functions. The portable ZIP passed its CRC check. Both changed Python files
and the native adapter matched their checkout or build copies byte for byte.
The archive SHA-256 is
`4fcf11be7615af12c61aa537a539e2ad0472c72adbb6a3a804f0f76e76908e35`.

```powershell
$py = "../cpython-rp-pgo/PCbuild/amd64/python.exe"
$prev = "dist/layouts-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$exe = "dist/discovery-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$env:PYTHONPATH = (Resolve-Path src).Path
$env:PYTHON_JIT = "0"
& $py tools/build_ir_fork_entry.py
$tests=(Get-ChildItem tests/test_stencil*.py).FullName
& $py -m pytest -p no:cacheprovider -q @tests tests/test_native_session.py tests/test_session_policy.py tests/test_session.py tests/test_portable_imports.py tests/test_runner_startup.py tests/test_array_loops.py tests/test_typed_run_cli.py tests/test_numpy_fusion_fp.py tests/test_instruction_stream.py tests/test_typed_start_profitability.py
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 12 --suite
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 4 --repeat 4 --suite --cases 12_array_math 09_recursion
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 48 --settled --runs 12_array_math 09_recursion
& $py tools/kernel_lab/bench_stencil_simd.py --pairs 64
```

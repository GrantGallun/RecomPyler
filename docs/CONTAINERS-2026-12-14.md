# Native container loops and integer shifts

December 14, 2026 · Windows x64 · Ryzen 7 9800X3D · CPython 3.14 fork

Compared the portable `carry-1214` build through a638f37f with
`layout-shift-1214` through 98b3b254. The suite went from **10 to 12 of 12**
workloads with at least one native completion. This count says how often a
workload reached native code. It leaves setup, Python calls and fallback
paths in the measurement.

## What changed

- Numeric scratch lists grow beyond 1,024 elements and support append.
  A conditional selection gets its own result slot to keep both inputs live.
  Read-only integer rows can have different lengths. Packing copies the rows
  on each call and declines on non-exact integers, overflow or unsafe aliases.
- Object list arguments have independent field layouts. Inlined methods
  require the expected class, method binding, code, defaults and instance
  lookup. Mixed numeric results preserve their Python types. The compiler
  leaves multiple writable layouts to Python.
- A suspended probe can retry when an actual list supplies the receiver class.
  A successful layout stencil records its caller and target in the cache
  generation. A repeat run watches those script callers only and rebuilds
  guards using the new process's objects. The hint contains no code or pointers.
  The ordinary compiled pack remains available to other functions.
- Signed floor division and remainder by a positive constant power of two
  lower to arithmetic right shift and bitwise AND. The register emitter checks
  variable counts before using the x64 shift instruction. Negative counts and
  counts above 63 return to Python. Other divisors retain ordinary semantics.

## Paired native sessions

Twelve alternating pairs per workload after a counter check on both builds.
Each process ran one job with `session --native --stats`. Job time includes
script execution and stencil setup. Process time also includes starting
and exiting the launcher. The harness compared all stdout bytes against
stock Python and required stable counters. Ratios divide old medians by new
medians. Wins compare individual job times within a pair.

| Workload | Native hits before → after | Job ms before → after | Job ratio | Process ratio | Wins |
|---|---:|---:|---:|---:|---:|
| N-body | 2 → 2 | 6.361 → 6.576 | 0.967× | 0.942× | 4 |
| Spectral norm | 40 → 40 | 5.837 → 6.361 | 0.918× | 0.974× | 3 |
| Fannkuch | 1 → 1 | 34.742 → 31.683 | 1.097× | 1.059× | 5 |
| Mandelbrot | 1 → 1 | 8.410 → 8.591 | 0.979× | 0.974× | 6 |
| Dijkstra | 0 → 10 | 40.099 → 8.300 | 4.831× | 1.486× | 12 |
| Text lexer | 5 → 5 | 7.016 → 6.712 | 1.045× | 1.027× | 5 |
| Monte Carlo | 1 → 1 | 5.518 → 5.083 | 1.086× | 0.997× | 9 |
| Word score | 5 → 5 | 12.224 → 12.384 | 0.987× | 0.998× | 4 |
| Recursion | 1 → 1 | 76.355 → 81.560 | 0.936× | 0.969× | 2 |
| Ray tracing | 0 → 1 | 9.417 → 4.074 | 2.311× | 1.087× | 12 |
| Dictionary DP | 1 → 1 | 6.042 → 5.836 | 1.035× | 1.003× | 9 |
| Array math | 2 → 2 | 233.115 → 228.542 | 1.020× | 1.004× | 8 |
| **Geometric mean** | | | **1.228×** | **1.036×** | |

Excluding Dijkstra and ray tracing gives **1.005× per job and 0.994× per
process**. The benefit is concentrated in those two newly covered workloads.
Spectral norm also lagged in two earlier runs, including a 24-pair run with
four jobs per process before the shift change. Fannkuch and word score changed
direction or approached parity between runs.

## Normal script launches

Eight alternating pairs, a new cache for each side of every pair. Timing
excludes the wait for the detached compiler to finish before launching the
same script again. Every output matched stock Python.

| Workload | Launch | Previous ms | New ms | Ratio | Wins |
|---|---|---:|---:|---:|---:|
| Dijkstra | First | 78.264 | 46.956 | 1.667× | 8/8 |
| Dijkstra | Repeat | 50.195 | 52.303 | 0.960× | 2/8 |
| Ray tracing | First | 51.289 | 46.540 | 1.102× | 7/8 |
| Ray tracing | Repeat | 45.030 | 46.266 | 0.973× | 3/8 |

The initial implementation let the warm entry displace Dijkstra's working
stencil and deoptimize ten times. Repeat performance fell to 0.650× in eight
pairs. The mixed cache restored all ten native completions while keeping
graph preparation eligible for the warm compiler. Rebuilding each layout
still costs time on every process launch.

A second protocol reused one trained cache per launcher for 32 alternating
pairs. Before narrowing the warm rule, Dijkstra measured 48.555 → 48.017 ms
(1.011×, 17 wins) and ray tracing measured 40.590 → 43.040 ms (0.943×, 12 wins).
This puts Dijkstra close to parity and exposes a remaining repeat-process cost
for ray tracing.

## Isolated integer lowering

To isolate the change, the same final adapter installed the compiler output
from 7044b4c0 and 98b3b254 in alternation. Each install had one untimed call
and one timed call, with two warmup pairs and 24 measured pairs. Both calls
had to complete natively and both outputs had to agree. With 600 elements,
`mult_Av` went from 1.0934 to 1.0469 ms (17 wins) and `mult_Atv` from 0.9065
to 0.8570 ms (22 wins). These kernels exclude script setup and use larger
inputs than the suite's 160 elements.

The following loop with 800,000 iterations went from 2.3340 to 0.5651 ms
(4.13×, 24 wins) including both transformations. Replacing only the shift
with its original floor division while retaining the fused remainder gave
a smaller 2.60× difference. These are arithmetic microbenchmarks.

```python
def score(n):
    total = 0
    for j in range(n):
        total += ((j - 17) // 8) ^ ((j * 37 - 9) % 256)
    return total
```

## Final package verification

The full test selection caught lost warm entries in the offline method test.
The final build (`layouts-1214`, e8d2806a) keeps the existing training rules
for dictionary helpers and single layouts. Only nested integer rows and
multiple object layouts use the new cache hints. The timing tables above
precede this runner-only correction. The session compiler and kernels are
unchanged.

All 348 targeted tests passed. A two-pair smoke comparison on the packaged
build confirmed the same hit counts on all 12 workloads and byte-identical
stdout. A fresh 32-pair settled-cache check on that build measured Dijkstra
at 42.395 → 42.405 ms (16 wins) and ray tracing at 38.867 → 39.225 ms
(15 wins). Treat steady-state performance as approximately flat here. The
two-pair smoke comparison is too small for a new speed estimate.

The ZIP passed the CRC check. The archived runner, stencil compiler and native
adapter matched the checkout and local build byte for byte. SHA-256
`21ed97fff6c07757e140fedbdcc681f629ef1c67d056b686b6673e94a80d4624`.

## Reproduction

Use the fork interpreter for the native tests and stock Python for the
launcher comparisons. Supply the previous portable release in `$prev`.

```powershell
$py = "../cpython-rp-pgo/PCbuild/amd64/python.exe"
$prev = "dist/carry-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$exe = "dist/layouts-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$env:PYTHONPATH = (Resolve-Path src).Path
$env:PYTHON_JIT = "0"
& $py -m pytest -p no:cacheprovider -q tests/test_stencil_containers.py tests/test_stencil_mappings.py tests/test_stencil_fusion.py tests/test_native_session.py tests/test_session_policy.py tests/test_session.py tests/test_portable_imports.py tests/test_runner_startup.py tests/test_array_loops.py tests/test_typed_run_cli.py tests/test_numpy_fusion_fp.py tests/test_instruction_stream.py tests/test_stencil_expanded.py tests/test_stencil_masked_arithmetic.py tests/test_typed_start_profitability.py
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 12 --suite
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 8 --runs 05_dijkstra 10_ray_oop
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $exe --pairs 32 --settled --runs 05_dijkstra 10_ray_oop
```

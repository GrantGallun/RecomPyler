# Register fusion in Tier-0

December 13, 2026 · Windows x64 · Ryzen 7 9800X3D · CPython 3.14 fork

Tier-0 can now compose scalar stencils directly from the compiler's existing typed
slot instructions. On the 12 workloads in `tools/bench_suite.py`, seven installed
at least one fused group. The geometric mean speedup across all twelve was
**1.094× inside the session job** and **1.011× including process startup**.
Five controls without any fusion moved in both directions. The process result
is small enough to treat as inconclusive.

## What changed

Each supported operation describes its register bank, input slots, destination,
commutativity and failure checks. The stitcher tracks last use in windows of at
most 24 operations, forwards values in four registers, and removes a store only
when a later instruction overwrites that slot inside the same group. Every
remaining live output is in the slot frame at the boundary. On excess register
pressure the planner retries shorter prefixes. It keeps the original stencils
if forwarding saves no reads or would increase code size. The bounded lookahead
keeps total planning work linear in instruction count.

One validation and relocation path now serves whole functions and backedge
programs. Branch targets start fresh groups. Calls, memory operations, polls,
control flow and unknown effects stop forwarding. Programs with partial resume
maps keep the old path because an interpreter resume can observe intermediate
slots. The kernel never assumes that a Python object is a number. The original
entry guards still check inputs.

Checked integer operations decline on overflow. Masked operations use the
existing compiler's proof of safe low-bit arithmetic. Division tests both signs
of zero. Double operations preserve source order and rounding, including
separate multiply and add. Clearing the destination before integer conversion
broke an unnecessary upper-lane dependency. The ratio loop had measured 0.919×
in an earlier 24-pair trial and reached 1.502× in the final kernel trial.

## Measurements

All ratios are median time with fusion disabled divided by median time with
fusion enabled. Each pair alternates which side goes first. Both sides use the
same build with `RECOMPYLER_STENCIL_FUSION` set to 0 or 1. The earlier masked
arithmetic optimization remains active on both sides. These ratios measure the
incremental contribution of register fusion.

The kernel test installs the same instruction stream on each side, verifies the
result against the uninstalled Python function, and requires one native
completion. It excludes installation. Median installation times ranged from
6.2–17.2 μs off and 7.3–19.1 μs on. The separate launcher test times a fresh
process running eight jobs with `session --native --stats`. It checks full
stdout against stock Python and verifies native completion and fusion selection
on each job. Both tests discard one warm-up per side.

| Workload | Kernel ms off → on | Speedup | Wins / 32 | Eight-job process ms off → on | Speedup | Wins / 12 |
|---|---:|---:|---:|---:|---:|---:|
| Logistic recurrence | 7.319 → 3.613 | 2.026× | 32 | 118.18 → 85.78 | 1.378× | 12 |
| Weighted integer sum | 1.641 → 0.986 | 1.665× | 32 | 68.44 → 63.06 | 1.085× | 10 |
| Masked integer recurrence | 1.396 → 1.406 | 0.993× | 15 | 66.80 → 66.41 | 1.006× | 7 |
| Sum of ratios | 4.393 → 2.924 | 1.502× | 32 | 91.44 → 77.64 | 1.178× | 11 |
| Float list dot product | 1.810 → 1.421 | 1.274× | 31 | 78.54 → 74.53 | 1.054× | 10 |

The first four loops use 1.2 million iterations. The dot product uses 300,000
elements and includes input construction in the process measurement. The
masked recurrence removes four static slot reads but remains flat. Counters
describe instructions installed, so they cannot predict elapsed time alone.

### Existing suite

Each workload runs as a script calling `print(run())` in one native shared
session job per fresh process. Each side gets one warm-up and 12 measured
launches. The harness checks stdout against stock Python and verifies stable
group counts. Job time comes from the session timer and includes compilation.
Process time includes the launcher and shutdown. The default warm Tier-1 cache
and third-party package workloads are outside this measurement.

| Workload | Groups | Job ms off → on | Job speedup | Job wins / 12 | Process speedup |
|---|---:|---:|---:|---:|---:|
| N-body | 22 | 8.633 → 6.974 | 1.238× | 12 | 1.006× |
| Spectral norm | 8 | 7.501 → 5.967 | 1.257× | 12 | 1.040× |
| Fannkuch | 8 | 34.954 → 34.816 | 1.004× | 6 | 0.991× |
| Mandelbrot | 7 | 13.046 → 8.590 | 1.519× | 12 | 1.020× |
| Dijkstra | 0 | 40.492 → 39.960 | 1.013× | 7 | 1.003× |
| Text lexer | 8 | 7.348 → 7.521 | 0.977× | 7 | 0.982× |
| Monte Carlo | 10 | 6.846 → 5.494 | 1.246× | 11 | 1.066× |
| Word score | 0 | 15.359 → 15.691 | 0.979× | 5 | 1.011× |
| Recursion | 0 | 87.656 → 85.148 | 1.029× | 8 | 1.041× |
| Ray tracing | 0 | 9.059 → 8.950 | 1.012× | 8 | 0.972× |
| Dictionary DP | 0 | 22.822 → 23.748 | 0.961× | 6 | 0.978× |
| Array math | 2 | 235.401 → 230.669 | 1.021× | 10 | 1.023× |

## Reproduction

From the checkout with the Windows fork and release built, run these PowerShell commands.

```powershell
$py = "../cpython-rp-pgo/PCbuild/amd64/python.exe"
$exe = "dist/fusion-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$env:PYTHONPATH = (Resolve-Path src).Path
$env:PYTHON_JIT = "0"
& $py tools/kernel_lab/bench_stencil_fusion.py --pairs 32
python tools/kernel_lab/bench_stencil_fusion.py --launcher $exe --pairs 12 --repeat 8
python tools/kernel_lab/bench_stencil_fusion.py --launcher $exe --pairs 12 --suite
```

The next coverage target is the boundary around guarded container operations.
Dijkstra, word score, ray tracing and dictionary DP saw no native completions
in the one-job probe. Measure where compilation declines and which live slots
must be available for partial resume before extending forwarding to those paths.

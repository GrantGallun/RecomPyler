# Generalized NumPy loop compilation

December 13, 2026 · Windows x64 · Ryzen 7 9800X3D · CPython 3.14.4 · NumPy 2.4.4

The experimental array path now lowers straight-line loop bodies into a schedule of NumPy operations. It replaces the [single-formula matcher](ARRAY-LOOPS-2026-12-13.md). All scripts run unchanged. The option remains off by default.

## End-to-end results

Median process times in milliseconds include startup, imports, input generation and writing the complete results. Both portable builds have `RECOMPYLER_ARRAY_LOOPS=1`. The previous build is `array-1214` and the new one is `chains-1214`. Both report version 0.2.0.

| Workload | Stock Python | Previous | New | vs previous | vs stock | Wins vs previous |
|---|---:|---:|---:|---:|---:|---:|
| Logistic map | 231.19 | 212.83 | 137.08 | 1.55× | 1.69× | 6/6 |
| Nested expression | 411.68 | 400.45 | 148.08 | 2.70× | 2.78× | 6/6 |
| Coupled 2D updates | 607.26 | 585.32 | 172.95 | 3.38× | 3.51× | 6/6 |
| Previously supported sine loop | 491.77 | 151.45 | 150.57 | 1.01× | 3.27× | 2/6 |
| Small sine loop, fallback | 110.18 | 98.58 | 100.06 | 0.99× | 1.10× | 2/6 |

The three new cases won all 18 paired comparisons with the previous release. The original sine case was effectively tied. The small case stayed in Python and took about 1.5 ms longer than before. These are selected numerical workloads on one machine. They do not measure gains across general Python applications.

## Inside the loop

These medians include entry checks, worker setup, array copies and assembly of the final results. Separate statistics probes confirmed eight workers on each accelerated case. The buffer column counts private work arrays per worker, excluding immutable inputs and final output assembly.

| Workload | Stock ms | Previous ms | New ms | vs previous | Operations per iteration | Buffers |
|---|---:|---:|---:|---:|---:|---:|
| Logistic map | 106.62 | 107.86 | 28.35 | 3.80× | 3 | 2 |
| Nested expression | 291.10 | 295.05 | 41.21 | 7.16× | 7 | 3 |
| Coupled 2D updates | 472.87 | 467.59 | 51.63 | 9.06× | 12 | 5 |
| Previously supported sine loop | 362.31 | 38.12 | 36.94 | 1.03× | 3 | 2 |
| Small sine loop | 0.40 | 0.56 | 0.57 | 0.99× | — | — |

The logistic and nested loops process 524,288 doubles for 64 steps. The coupled case runs 48 steps over 512×1,024 arrays with aliased initial inputs and three final outputs. The sine cases run 80 steps over 1,000,000 and 2,049 elements.

## Implementation and constraints

The compiler follows the bytecode stack, records ordered assignments and resolves dependencies between them. It preserves named results, reuses temporary slots after their last read, and can overwrite a private copy of a target once its incoming value is dead. Each worker binds the scheduled operations to its own buffers and runs all steps on one independent slice. The operations still call NumPy ufuncs. The pass avoids repeated allocation and parallel dispatch at every step. It does not emit a single native machine-code loop.

The pass supports up to 32 operations and eight assigned arrays. Exact finite, equal-shaped C-contiguous float64 arrays need at least 65,536 elements and four million element updates. The loop must use a one-argument range with 8–4,096 steps. It needs an unambiguous line after the loop. Branches inside the body, reductions, indexing, in-place mutation, unsupported bindings and custom floating-point settings stay in Python. A worker exception leaves the original loop to reproduce Python warnings and errors. The experimental path relies on CPython 3.14 monitoring and assumes no competing mutation, tracing or observation of intermediate state.

## Verification

All 90 timed process outputs matched independent stock runs byte for byte. The comparison rotates all six execution orders with fresh caches and waits for background compilation outside the process timer. Statistics probes run separately. The regression suite passed 129 tests, including a seeded test of 100 generated expression trees. An extracted copy passed both cold and warm-cache checks on a 997×257 array with three aliased inputs. The disabled and `--no-jit` paths also produced identical output.

Archive SHA-256 is `6569efe258c68c57e0bd078264e006069cbaf10fc5768626716b8e7d29586ca5`.

## Reproduction

Run the benchmark from the checkout with stock Python 3.14.4 and both portable builds available.

```powershell
$old = "dist/array-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/chains-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
python -B tools/kernel_lab/bench_chains.py --previous $old --launcher $new --pairs 6
$env:RECOMPYLER_ARRAY_LOOPS = "1"
& $new run --stats script.py
Remove-Item Env:RECOMPYLER_ARRAY_LOOPS
```

The regression tests use the project's CPython fork with the checkout's `src` directory on `PYTHONPATH`.

```powershell
$env:PYTHONPATH = "$pwd\src"
$env:PYTHON_JIT = "0"
& ..\cpython-rp-pgo\PCbuild\amd64\python.exe -m pytest -q -p no:cacheprovider tests/test_array_loops.py tests/test_typed_run_cli.py tests/test_numpy_fusion_fp.py tests/test_instruction_stream.py
```

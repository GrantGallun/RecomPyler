# RecomPyler

**RecomPyler** is an automatic, multi-tier native compiler and fusion engine for Python 3.14 and NumPy. Run ordinary Python scripts with **zero code changes, zero decorators, and zero flags** — RecomPyler automatically accelerates hot loops, object-attribute kernels, generator pipelines, and NumPy expression chains while preserving strict CPython 3.14 semantics.

```sh
recompyler script.py [args...]
```

---

## Quick Start

### Portable Windows Bundle (Drop-In)
Download or build the standalone release (`recompyler-0.2.0-win-amd64`), which bundles the patched CPython 3.14 runtime, prebuilt native adapter, and CLI launcher (`recompyler.exe`):

```sh
recompyler doctor                    # verify runtime, native hooks, and cache
recompyler examples/workload.py      # drop-in replacement for `python script.py`
recompyler run --stats script.py     # show which functions ran natively / fused
recompyler cache info                # inspect cached native artifacts
recompyler cache clean               # clear compiled cache
```

### Tuning a repeatable workload after saving

Run `recompyler tune benchmark.py [args...]` as an explicit build or editor task
for a representative **replay-safe** batch workload. The command can execute the
script up to 13 times, with closed stdin and captured stdout. File writes and
other external effects happen on every execution. Use a disposable output
directory when the benchmark writes files.

The command trains a missing cache once, verifies both warm routes and checks
that stdout matches throughout five alternating timing pairs. If one route wins
every pair, ordinary launches with the same arguments and working directory use
that route. Mixed timings keep the prior choice. A rebuilt cache generation
starts fresh. If the contents of an input file change while its name stays the
same, rerun tuning for the new workload. Tuning compares whole-process warm
times against the bundled runner's passthrough mode.

### Installing from Source / Wheel
```sh
python -m pip install .
# Optional: LLVM & NumPy for Tier-1/Tier-2 LLVM compilation and NumPy DAG fusion
python -m pip install ".[fusion]"
```

On stock CPython, `recompyler` supports `profile`, `map`, `run --plan`, and `optimize()`. Running with the RecomPyler CPython 3.14 fork (or the portable bundle) enables automatic zero-flag native execution across all tiers.

---

## How It Works (3-Tier + Automatic Fusion)

| Tier / Engine | Cold Startup Cost | What It Accelerates | Exactness |
|---|---:|---|---|
| **Tier-0 C Kernels & Copy-and-Patch Stencils** | **< 1.5 ms** (zero LLVM) | Numeric loops, branches, ASCII strings, 1D `list`/`array`/`memoryview`, local arrays, pure helper inlining, homogeneous object-attribute lists — across both user scripts and installed `site-packages` dependencies | **100% bit-exact** (`-fma`, transactional shadow buffers, exact `int64` overflow/div-by-zero/OOB bailout) |
| **Automatic General Stream Deforestation** | **< 1.5 ms** (zero LLVM) | Generators (`sum`/`max`/`min`/`any`/`all`, filters, closures, nested & chained), non-escaping list comprehensions (`xs = [...]; ys = [... for y in xs]; sum(ys)`, `len([...])`), `zip`, `enumerate`, `map`, `filter` (with `lambda`/builtins/user fns) | **100% bit-exact** (exact CPython 3.14 Neumaier `sum()`, escape & mutation analysis, empty/NaN/shadowed-builtin fallbacks) |
| **Automatic NumPy Expression-Chain DAG Fusion** | ~15–35 ms (lazy LLVM) | Non-escaping `float64` (4-wide AVX2) & `float32` (8-wide AVX2) ndarray DAGs (`+ - * / **2 sqrt exp sin cos log maximum minimum where < <= == != > >= & \| ~ y[mask]` into arrays, `.sum`/`.mean`/`.max`/`.min`/`.any`/`.all`, `np.dot`) with automatic multicore execution (`>= 262,144` elements, zero GIL) | **100% bit-exact by default** (fused AVX2 + exact NumPy `.sum()`/`.mean()`, NEP 50 `float32` scalar-promotion guard, exact `np.errstate`/FP-exception & in-place mutation guards); `--fast` enables register-fused SIMD `.sum`/`.mean`/`np.dot` & `float32` transcendentals |
| **Tier-1 Auto-JIT & Tier-2 Warm Cache** | Auto after 250 ms / background at exit | General typed Python functions (including installed third-party `site-packages` dependencies, while skipping stdlib and import hooks) compiled with LLVM `-O3` (`-fma`) and cached across runs | **100% bit-exact** with deoptimization back to CPython |

---

## Measured Speedups

Measured on Windows x86-64 (CPython 3.14.4 PGO baseline, zero CLI flags):

### 12-Workload Pure-Python Suite (`tools/bench_suite.py`)
*In-process `m.run()` timings (excluding Python startup/imports):*
- **Warm Geomean across all 12 workloads:** **`14.05×`** (`12/12` exact, `0` rejections)
- **Zero-LLVM Cold Run #1** (`7/12` workloads accelerated on the very first call):
  - `07_monte_carlo`: **42.5× cold** / **121.6× warm**
  - `06_text_lexer`: **26.7× cold** / **86.1× warm**
  - `12_array_math`: **23.9× cold** / **57.5× warm**
  - `02_spectral_norm`: **14.9× cold** / **22.6× warm**
  - `03_fannkuch`: **13.1× cold** / **13.6× warm**
  - `04_mandelbrot`: **11.1× cold** / **66.1× warm**
  - `01_nbody`: **9.7× cold** / **10.5× warm**

*Whole-process CLI timings (`recompyler.exe script.py`, including startup and imports):*
- **Tiny 200-item JSON script:** `85.9 ms` vs `93.9 ms` stock Python 3.14 (zero startup penalty)
- **N-body (25,000 steps mutating `Body` objects):** `98 ms` Cold #1 vs `195 ms` stock Python 3.14 (~2× whole-process speedup, bit-exact final energy)
- **Long one-shot compute script:** `202 ms` Cold #1 / `178 ms` Warm #2 vs `3,345 ms` stock Python 3.14 (**16.6×** / **18.8×**)

### Automatic General Stream Deforestation (200k `array('d')`, zero LLVM)
| Pattern | Plain CPython 3.14 | Fused Tier-0 | Speedup |
|---|---:|---:|---:|
| `len([x for x in a if x > 2.0])` (listcomp deforested) | 9.72 ms | 0.41 ms | **23.6×** |
| `sum(i * x for i, x in enumerate(a, 1))` | 13.77 ms | 0.60 ms | **22.9×** |
| `sum(map(lambda x: x*x, filter(lambda x: x > t, a)))` | 21.60 ms | 0.98 ms | **22.1×** |
| `sum(x * y for x, y in zip(a, b))` | 15.11 ms | 0.70 ms | **21.6×** |
| Chained listcomps `xs = [...]; ys = [... for y in xs]; sum(ys)` | 13.87 ms | 0.82 ms | **17.0×** |
| `sum(x * x for x in a if x > 2.0)` | 9.52 ms | 0.50 ms | **19.2×** |
| `max(x * x - x for x in a)` | 11.92 ms | 0.51 ms | **23.2×** |
| `any(x > 999.0 for x in a)` | 8.01 ms | 0.34 ms | **23.4×** |

### Automatic NumPy Expression-Chain Fusion (1M–4M `float64` / `float32`, vs. Eager NumPy 2.4.4)
| Pattern | Eager NumPy 2.4.4 | Fused AVX2 (+ Multicore) | Speedup |
|---|---:|---:|---:|
| `y = np.sqrt(a*a + b*b); y[y > t].mean()` (1M `f64`) | 9.46 ms | 0.41 ms | **23.1×** |
| `y = np.sqrt(a*a + b*b); y[y > t].max()` (1M `f64`) | 12.57 ms | 0.89 ms | **14.1×** |
| `np.dot(a + b, a - b)` (1M `f64`, `--fast`) | 3.30 ms | 0.26 ms | **12.9×** |
| `y = np.sqrt(a*a + b*b); y[y > t].sum()` (1M `f64`) | 11.02 ms | 0.86 ms | **12.8×** |
| `np.where(a > b, np.exp(-a), np.exp(-b))` (4M `f64`, multicore) | 68.41 ms | 8.22 ms | **8.3×** |
| `np.sqrt(a * a + b * b)` (4M `f32`, 8-wide AVX2 + multicore) | 15.65 ms | 1.94 ms | **8.1×** |
| `np.sqrt(a * a + b * b)` (4M `f64`, 4-wide AVX2 + multicore) | 26.93 ms | 4.63 ms | **5.8×** |
| `(a * b + c * d) / (a + b + 1.0)` (1M `f64`) | 9.59 ms | 1.71 ms | **5.6×** |

---

## CLI Reference

| Command | Description |
|---|---|
| `recompyler script.py [args...]` | Drop-in shorthand for `recompyler run script.py [args...]` |
| `recompyler run [flags] script.py [args...]` | Run a script with automatic Tier-0/1/2 compilation and fusion |
| `  --stats` | Print native acceleration summary (`stencils`, `numpy_fused`, `tier1_jit`, `warm-cache`, wall time) to `stderr` |
| `  --fast` | Opt in to register-fused SIMD reassociation for NumPy `.sum()`/`.mean()`/`np.dot()` (maximum speed) |
| `  --jit` / `--no-jit` | Force eager mid-run Tier-1 JIT or disable mid-run JIT |
| `  --cache-dir PATH` | Override the compiled artifact cache directory |
| `recompyler doctor` | Inspect Python runtime, native fork adapter capabilities, optional dependencies, and cache status |
| `recompyler cache [info\|clean]` | Inspect or clear the compiled script cache |
| `recompyler profile script.py` | Profile hotspots and verify single-function speedups (`--json`, `--no-compile`) |
| `recompyler map script.py` | Print the dependency and compilation eligibility map |
| `recompyler --version` | Print the installed RecomPyler version |

Environment variables:
- `RECOMPYLER_STATS=1`: always print `--stats` summary to `stderr`
- `RECOMPYLER_FAST=1`: same as `--fast`
- `RECOMPYLER_THREADS=N`: set thread count for multicore NumPy DAG fusion (`1` disables multithreading; default: up to 8 hardware threads)
- `RECOMPYLER_STRICT_NP_REDUCE=1`: force bit-exact NumPy reductions (default)
- `RECOMPYLER_JIT=0|1`: disable or force eager mid-run Tier-1 JIT
- `RECOMPYLER_CACHE` / `RECOMPYLER_LIBRARY_CACHE`: override cache location

---

## Building a Standalone Release & Running Tests

```sh
# Rebuild the 61 build-time Copy-and-Patch stencils (only if tools/gen_stencils.py changed)
python tools/gen_stencils.py

# Rebuild the native fork adapter (_recompyler_fork)
python tools/build_ir_fork_entry.py

# Build a self-contained portable Windows release in dist/recompyler-0.2.0-win-amd64/ (+ .zip)
python tools/build_release.py

# Build a standard Python wheel
python -m pip wheel --no-deps --no-build-isolation -w dist .

# Run test suites
python -m pytest tests/test_typed_run_cli.py tests/test_typed_tier.py tests/test_typed_native_cache.py tests/test_typed_loop_entries.py tests/test_typed_entry_toll.py tests/test_ir_fork_entry.py
```

Additional architecture and contribution notes live in [docs/README.md](docs/README.md) and [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md).

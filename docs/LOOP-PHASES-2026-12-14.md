# Loop dependencies, native returns and standalone scalar execution

Measured December 14, 2026 on Windows x64. Branch `perf/refinement`.
These are focused experiments on one machine.

## Standalone execution

From the checkout with CPython 3.14, llvmlite and MSVC x64 build tools installed,
use a new output path. The compiler leaves an existing executable untouched.

```powershell
python tools/build_standalone.py examples/scalar_kernel.py --check
python tools/build_standalone.py examples/scalar_kernel.py -o checksum.exe
.\checksum.exe 12000 42
```

The example prints `2966759866`. It accepts a count and a seed. The executable
is 157,184 bytes. Its only direct DLL import is `KERNEL32.dll`. The test runs
it from an otherwise empty directory with an empty PATH and no Python variables.

The build reads a single function definition with 1–16 positional arguments
annotated `int` or `float`. It compiles the code object without executing module
statements. The dependency classifier checks arguments, guard flags, metadata
and an allowlist of 50 stencil opcodes. This first target admits a subset of
scalar arithmetic, branches, loops and returns, with fixed `range` and `abs`.
The host compiler still handles arbitrary scripts. Python calls, object and
buffer arguments, globals, resume maps and unknown operations block this target.

The linker turns the existing copy-and-patch LLVM templates into one control
flow graph and runs LLVM optimization before emitting COFF. Native guard exits
remain explicit. An invalid decimal input or argument count yields exit code 2.
Integer overflow, division by zero or an unsupported runtime value can produce
exit code 3 with no stdout. Inputs use signed 64-bit integers or finite doubles.
Float output uses 17 significant digits for round trips. Formatting can differ
from Python. There is no interpreter available to resume or raise Python exceptions.
The standalone builder is a separate checkout tool. The normal launcher and
the portable ZIP keep their Python runtime.

### Process time

```powershell
$exe = "dist/records-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/scalar-cost-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/bench_standalone.py --launcher $new --output checksum-bench.exe --rounds 4
```

The standalone measurements used the scalar-1214 launcher, before the final
change to opt-in array scheduling. The script runs the same masked recurrence
with seed 42. CPython and the launcher
use a Python CLI wrapper for argument conversion and printing. The executable
uses its C driver. Each row measures 24 fresh processes per implementation after
warmup, cycling all six launch orders four times and checking stdout every time.
The one-time executable build took 1.325 seconds and is excluded from the medians.

| Iterations | CPython | RecomPyler run | Standalone | Speedup vs run | Wins vs run |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 28.57 ms | 33.43 ms | 3.09 ms | 10.80× | 24/24 |
| 10,000 | 29.54 ms | 30.66 ms | 2.99 ms | 10.26× | 24/24 |
| 1,000,000 | 82.19 ms | 30.84 ms | 3.34 ms | 9.24× | 24/24 |

Startup dominates this workload. These ratios include process creation and CLI
work. They do not measure a 10× arithmetic speedup. The build pays back after
roughly 44–49 invocations at these median deltas, assuming the source stays fixed.

## Loop scheduling

The shared loop graph now versions writes, recognizes loop-carried values and
partitions operations into invariant and repeated phases. Scalar range hoisting,
stencil interchange and the opt-in NumPy path use this information. The latter
requires `RECOMPYLER_ARRAY_LOOPS=1`.

* Keep invariant AVX2 work before the backedge when it fits the six volatile
  registers with mask constants and the slot schedule is safe.
* If the whole loop cannot use AVX2, evaluate invariant NumPy operations once
  and retry the smaller recurrence on AVX2, then NumPy. Limit added full-size
  scratch space to one buffer. Preserve live outputs and isolate speculative
  writes so the original loop can replay on a floating-point guard.
* The selection model uses structural limits. Calibrating costs across CPUs,
  trip counts, spill traffic and kernel variants is still open.

### Phase measurements

The comparison uses the records-1214 launcher as the previous version and
scalar-cost-1214 as the final candidate. Each case rotates through all six launch
orders of stock Python, previous and candidate. The harness checks raw array
output against Python and verifies backend and hoist counters.

```powershell
python tools/kernel_lab/bench_chains.py --previous $exe --launcher $new --compare-phases --pairs 6
```

| Case | Previous loop | Candidate loop | Loop speedup | Whole process speedup | Loop wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| Invariant sine | 32.67 ms | 3.81 ms | 8.57× | 1.31× | 6/6 |
| Named tanh output | 47.55 ms | 4.88 ms | 9.74× | 1.24× | 6/6 |
| Changing tanh, fixed cosine | 54.86 ms | 46.63 ms | 1.18× | 1.07× | 5/6 |
| Short loop | 15.91 ms | 2.91 ms | 5.47× | 1.08× | 6/6 |
| Cheap arithmetic | 2.00 ms | 2.10 ms | 0.95× | 0.99× | 2/6 |
| Nested square roots | 7.12 ms | 2.20 ms | 3.24× | 1.11× | 6/6 |
| Original control | 37.83 ms | 37.94 ms | 1.00× | 1.00× | 3/6 |
| Logistic control | 2.41 ms | 2.23 ms | 1.08× | 0.99× | 3/6 |
| Coupled control | 43.05 ms | 43.73 ms | 0.98× | 1.00× | 1/6 |

On the earlier scalar-1214 candidate the cheap control lost all six region
comparisons (1.88 to 2.19 ms) despite the faster process median. The revised
model leaves one inexpensive independent SIMD operation in
the loop, where it can overlap the recurrence. Square root, division, reciprocal
and longer invariant chains still qualify for the prefix. This restriction
applies only to the register schedule. Expensive NumPy calls can still be split.
The final 0.10 ms arithmetic deficit deserves a larger sample before attributing
it to any single cause. The two runs had different baseline timings.

All 180 original randomized cases matched NumPy after the cost change, but
none used the register prefix. The coverage check caught this. The final
generator preserves those cases and adds 120 with division, square root and
longer expressions. It checks both register decisions, the materialized path
and byte-for-byte agreement with the reference.

## Returns and resumption

Untouched numeric arguments retain their Python identity on direct return
and partial resume. Recursive scalar calls consume raw bits from the same
return stencil. Arithmetic and rebound values still need materialization.
The native adapter shares boxing rules across return values, pairs, locals
and the resume stack, and validates resume metadata before narrowing fields.
A loop test overflows after visible list appends and checks exactly-once writes.
Reads using `LOAD_FAST_CHECK` stay hosted until the compiler proves assignment
on every path, including zero-trip loops.

## Verification

The final combined selection passed 692 tests in 89.73 seconds with the fork-built
guard extensions first in the package search path. An LLVM template test verified all
50 admitted opcodes. The patched interpreter must use its matching heap and flat
guards for frameless tests. Mixing stock guards from the source directory with
the fork disabled vectorcall installation in four tests. Rebuild the adapter
after compiler changes so warm-cache stamps match.

From the checkout, the following commands reproduce the guard selection for
the frameless and standalone tests without replacing stock extensions.

```powershell
$py = (Resolve-Path ../cpython-rp-pgo/PCbuild/amd64/python.exe).Path
$env:PYTHONPATH = 'src'
$env:PYTHON_JIT = '0'
& $py tools/build_ir_fork_entry.py --portable-guards
& $py -c "import recompyler,pytest; recompyler.__path__.insert(0, r'$(Resolve-Path .cache/ir-fork-entry/lib/recompyler)'); raise SystemExit(pytest.main())" -q -p no:cacheprovider tests/test_ir_frameless_deopt.py tests/test_standalone.py
```

A separate seeded differential run (seed 1987) compared three additional executables
(branching masked integers, a floating recurrence, and a signed shift/modulo
while loop) with CPython for 150 inputs each. All 450 values matched, with
binary64 results compared bit for bit.

The portable archive passed its smoke test and ZIP integrity check. Compiler
files and native binaries were compared to the source or build staging area.

| Artifact | SHA-256 |
| --- | --- |
| recompyler-0.2.0-win-amd64.zip | `cada872391e41b656f2753de34bc293b08d15f8c419d0e18138fa18d7c69ee3b` |
| checksum.exe | `79dfa3ea668d98077e1d32fbcd60b19d726e2dc609421bfd4a05aa1e7d76a038` |

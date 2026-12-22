# Standalone numeric compiler

The experimental builder takes a file of typed Python function definitions
and emits a Windows x64 console executable. It links the numeric code and a
static C driver. The portable launcher uses bundled CPython by default.
[Native repeat launches](NATIVE-RUN-2026-12-14.md) can skip interpreter
startup for eligible scripts after one run.

## Try the examples

In the prebuilt demo directory, run these commands from PowerShell.

```powershell
.\linked_checksum.exe 12000 42
.\weighted_sum.exe values.bin weights.bin 0.5
.\prime_sieve.exe 1000000
```

Expect `2966759866`, `15.75` and `37550402023`. Both demo vectors contain 1.5, −2 and 3.

To build from the checkout, use CPython 3.14 with llvmlite and MSVC x64 build
tools. The builder refuses to overwrite an existing output file.

```powershell
python tools/build_standalone.py examples/linked_checksum.py --check
python tools/build_standalone.py examples/linked_checksum.py -o linked_checksum.exe
python tools/build_standalone.py examples/weighted_sum.py --entry main -o weighted_sum.exe
python tools/build_standalone.py examples/prime_sieve.py -o prime_sieve.exe
```

For a module with several functions, the default entry is `main`. Select an
alternative with `--entry NAME`. A lone function is its own default entry.
The checker verifies the reachable numeric stencils. The build additionally
verifies LLVM IR and checks the executable's direct DLL imports with dumpbin.

## Input and output

| Python argument | CLI argument |
| --- | --- |
| `int` | Decimal signed 64-bit integer |
| `float` | Finite decimal binary64 number |
| `list[int]` | Path to packed little-endian signed int64 data |
| `list[float]` | Path to packed little-endian finite binary64 data |

Each input file holds a single vector with no header. The executable checks
that its byte count is a multiple of eight. Empty files are valid. A headerless
file carries no type metadata, so choose the matching element format. For example,
write the two demo vectors from Python with the following snippet.

```python
from pathlib import Path
from struct import pack

for name in ("values.bin", "weights.bin"):
    Path(name).write_bytes(pack("<3d", 1.5, -2.0, 3.0))
```

A successful call prints one scalar. Float formatting uses 17 significant
digits for round trips. Failures produce a diagnostic on stderr and no result.

| Exit code | Meaning |
| ---: | --- |
| 0 | Success |
| 2 | Incorrect arguments or unreadable, malformed or nonfinite input |
| 3 | Arithmetic, bounds or other native guard failed |
| 4 | Native call depth exhausted |
| 5 | List size overflow or allocation failure |

## Scope and implementation

* Define functions with 1–16 annotated positional parameters. A module docstring
  is allowed. Module statements, imports, nested code, decorators and default
  arguments are unsupported. Building creates code objects without executing
  the supplied file.
* Direct calls support positional and named arguments with exact numeric types.
  A helper returns an integer, float or None. The compiler infers a single result type
  from emitted returns, or checks the declared type against every return path.
  Annotate recursive results explicitly. Each call gets a separate frame and
  passes failures up the call chain. The depth budget is 256 for functions
  that can call another function.
* Each array argument gets its own private file copy even when paths repeat.
  Indexed writes are visible to aliases and helpers in the program. Files are
  never written back. Helpers borrow the pointer and length and cannot resize
  the array. Negative indices, iteration and `len` work on both kinds of lists.
* Local lists support `[]`, `[value]`, `[value] * n`, `list(range(n))` and
  `append`. Each list stores either integers or doubles. The compiler rejects
  mixed types and list returns. A function can own up to eight lists. Capacity
  doubles on growth and repeated execution of a list initializer reuses storage.
  Every return path releases the frame's allocations, including guard failures.
  The allocator test forces a move on every successful growth and then injects
  a failure at each allocation site to check cleanup.
* This is a subset of Python arithmetic. In particular, checked overflow can
  exit before Python would have promoted a value to arbitrary precision. There
  is no interpreter fallback. Use the regular launcher for general scripts.

## Measured performance

Windows x64, December 14, 2026. Each cell is the median of 24 fresh processes
after warmup. Each six-way order rotation was repeated four times. The harness
checked every process's stdout against CPython. Times include argument conversion,
file reads, computation and printing. Build and data generation time are excluded.

| Example | Count | CPython | RecomPyler run | Standalone | Speedup vs run |
| --- | ---: | ---: | ---: | ---: | ---: |
| Prime sieve | 0 | 30.10 ms | 31.61 ms | 2.99 ms | 10.57x |
| Prime sieve | 10,000 | 30.62 ms | 31.90 ms | 3.10 ms | 10.30x |
| Prime sieve | 1,000,000 | 100.50 ms | 37.75 ms | 6.04 ms | 6.25x |
| Weighted sum | 0 | 29.30 ms | 31.06 ms | 3.18 ms | 9.76× |
| Weighted sum | 10,000 | 29.70 ms | 31.87 ms | 3.24 ms | 9.83× |
| Weighted sum | 1,000,000 | 70.45 ms | 35.83 ms | 6.57 ms | 5.45× |
| Linked checksum | 0 | 28.57 ms | 31.16 ms | 2.94 ms | 10.59× |
| Linked checksum | 10,000 | 30.64 ms | 29.26 ms | 2.89 ms | 10.12× |
| Linked checksum | 1,000,000 | 94.48 ms | 43.97 ms | 3.27 ms | 13.44× |

Standalone won all 24 comparisons against the launcher in each row. These are
whole-process ratios for three examples using warm file caches. The largest
weighted sum reads 16,000,000 bytes. The hosted wrapper uses `array.array('d')`
and `fromfile` for the same data. The sieve, weighted sum and checksum took
1.353, 1.378 and 1.315 seconds to build. All three programs imported only
KERNEL32.dll. The linked and manually inlined checksums produced identical
484-byte COFF kernel objects on this toolchain. Their SHA-256 was
`cfa3ce69a64d2e5faba26d28c2165f7616df2a509aaf5bb7142164fff04b67a8`.

The sieve rows were rerun after adding automatic list compilation. The other
two examples retain their earlier measurements. The previous launcher took
105.27 ms for the million-item sieve after training on small inputs and
reported zero native hits. The new launcher takes 37.75 ms, 2.66x faster
than CPython here. At 0 and 10,000 elements CPython still finishes first
among the two hosted options. Standalone requires an explicit build.

To reproduce, set `$launcher` to a built recompyler.exe and run the following
from the checkout with unused output names.

```powershell
python tools/kernel_lab/bench_standalone.py --workload prime_sieve --launcher $launcher --rounds 4 --output test-sieve.exe
python tools/kernel_lab/bench_standalone.py --workload linked_checksum --launcher $launcher --rounds 4 --output test-checksum.exe
python tools/kernel_lab/bench_standalone.py --workload weighted_sum --launcher $launcher --rounds 4 --output test-weighted.exe
python -m pytest -q -p no:cacheprovider tests/test_standalone.py
```

## Automatic list compilation in run

The normal launcher can compile a scalar loop and its numeric helpers as one
native stencil. Copy `examples/prime_sieve.py`, add `print(main(1000000))`
and run `recompyler run --stats` twice on the copy. With a fresh cache,
the first run reports `stencils=1(main)` and `hits=1`. The next run also
reports `stencil_reused=1`. Both print `37550402023`. Removing the annotations
gives the same result and route.

This path runs after the existing fast paths decline. It accepts one level
of inlined helpers with the same globals and builtins, no defaults or closure,
and a body small enough for the inliner. Lists must stay within the compiled
region. The compiler checks initialization on all paths, element types across
aliases, and whether a returned number might need its original Python identity.
It reuses the standalone dependency checks, then lowers list allocation
and growth to the hosted runtime. Cached plans fingerprint helper definitions
and restore guards against live functions in each process. A failed check
can restart in Python because mutations remain private.

### Paired launcher comparison

Each script starts with one million items. These measurements disable the
user site, enable `--stats` and alternate launcher order. Each side has a
separate cache. Cold runs use a new cache for every pair. Warm runs prime
each side on the full workload before timing. The three-way comparison
above starts at zero and uses normal user-site settings. Times measure
the foreground process. The harness waits for background compilation
outside the timed interval and checks stdout against CPython on every launch.

| Workload | Cache | Previous median | Current median | Speedup | Wins |
| --- | --- | ---: | ---: | ---: | ---: |
| Sieve | Cold | 451.30 ms | 30.15 ms | 14.97x | 6/6 |
| Sieve | Warm | 43.32 ms | 23.29 ms | 1.86x | 12/12 |
| Histogram | Cold | 66.65 ms | 24.35 ms | 2.74x | 6/6 |
| Histogram | Warm | 76.69 ms | 19.25 ms | 3.98x | 12/12 |

Every timed warm run reused the stencil. The previous build was
`lists-1214` and the new one was `hosted-lists-1214`. Set the two variables
to their respective launcher paths to reproduce the comparison.

```powershell
python tools/kernel_lab/bench_delivery.py $previous $current --cases prime_sieve histogram --pairs 12
python tools/kernel_lab/bench_delivery.py $previous $current --cases prime_sieve histogram --pairs 6 --cold
```

# Interpreter-free repeat launches on Windows x64

Use the portable launcher for a trusted numeric script that takes numbers or text,
prints one result, and can run without site initialization. No annotations,
installed Python, LLVM toolchain or separate build command are required.

```powershell
.\recompyler.exe run --native --stats examples/sum.py 1000000
.\recompyler.exe run --native --stats examples/sum.py 2000000
```

With a fresh cache these print `17999987` and `35999948`. The first process
uses the bundled interpreter for planning. After `native_plan=saved`, the
launcher rechecks the source and can run the new plan immediately. Look for
`mode=native-cold` if this succeeds. A warm
`mode=native-run` means the launcher ran the script before loading Python.
Use `$env:RECOMPYLER_NATIVE_RUN = "1"` to opt in for regular `run` and
direct `.py` launches in this shell. Remove the variable to restore the
default. `--no-jit` and `RECOMPYLER_STENCIL_CACHE=0` bypass this route.

When a source cannot be planned, an authenticated marker lets repeat
launches skip analysis. `native_plan=cached-unsupported` still runs the
original Python program. Editing the source or changing the compiler
invalidates the marker. `native_plan=guard-fallback` means a native plan
exists but this execution declined. Python handles these arguments and
the next invocation can still use the original plan.

## What qualifies

- The driver ends in a single print of a supported result. It
  can call a fixed-arity function or contain its own numeric loop. An
  optional `if __name__ == "__main__":` guard and plain `import sys` work.
- Pass numeric literals or use `int(sys.argv[i])` and `float(sys.argv[i])`
  with literal indices 1 through 16. The launcher accepts signed decimal
  integers up to 19 digits within the signed 64-bit range and finite
  decimal doubles, including scientific notation. Python handles other
  forms such as digit separators, Unicode digits and nonfinite inputs.
  If arithmetic on finite inputs produces infinity or NaN, the launcher
  prints `inf`, `-inf` or `nan` directly.
  Finite float output uses Python's shortest round-tripping representation,
  including signed zero and the exponent thresholds at -5 and 16.
- For text, pass `sys.argv[i]` directly. The launcher reads each new
  argument as Unicode code points. Literal text up to 512 characters can
  also be traversed. Supported operations include repetition by an integer,
  `len`, indexing, character comparisons and `ord`. Each iterator uses its
  own position. Repeated text shares one copy of the input.
  `examples/text_scan.py map-42 100000` checksums 600,000 characters and
  took 5.98 ms warm versus 34.51 ms for ordinary run and 93.26 ms for
  CPython (12 samples each, minimal build).
- The final result may be a comparison, `str(scalar)` or a float with a
  literal fixed-point format like `f"{estimate:.6f}"`. Fixed precision
  ranges from 0 through 17 digits after the decimal point. These conversions
  must feed the final print directly. Using the resulting string inside the
  program still requires Python.
- A helper may return up to four numeric tuple fields, including through
  early exits with the same shape and types. The entry can print a numeric
  tuple directly or combine numeric values and printable ASCII literals
  in an f-string. Output is limited to 12 fields and 512 bytes of format
  metadata. All fields are buffered before any output is written.
- The native launcher can inline up to eight levels of small same-module
  helpers within its instruction and slot limits. A direct module helper
  can have up to 2,048 bytes of bytecode and nested helpers up to 256.
  Direct self-recursion in an inlined helper can use up to 64 native
  frames with one to four integer parameters, an optional leading
  read-only integer list or array and an integer result. Pure scalar calls
  can reuse prior results within the same launch at the same depth. Calls
  with an array always read current data. Excess depth and arithmetic
  failures restart under Python. Recursive plans disable SIMD scheduling
  and instruction fusion to keep each call target independently reachable.
  On the bundled runtime, `math` is built in. Plain `import math` and
  direct imports of `sqrt`, `fabs`, `exp`, `log`, `sin` and `cos` work.
  Domain errors and overflow return to Python for the original exception. Unsupported calls,
  external side effects, decorators, defaults and other imports keep
  the script on Python.
- Private numeric lists support `append`, `pop()`, `pop(i)`, `reverse()`
  and `clear()`. The compiler can also materialize `list(range(...))`
  with one to three arguments, including negative steps. Inlined helpers
  see the same list through aliases, even after it grows.
- Built-in `array.array` with typecode `"q"` or `"d"` can take over
  storage from a fresh list comprehension or repeated singleton list.
  Elements must already be integers or doubles respectively. Constructing
  from an existing list still uses Python to preserve copy semantics.
- Helpers that build one fresh integer row per iteration and return the
  completed rows can use flat data with a separate offset list. Each row
  supports length and indexed reads, including negative indices. Retained
  aliases and updates after publication require Python.
- A plan can allocate up to four private dictionaries and sets in total.
  Dictionary keys and set members may be signed 64-bit integers. Each
  dictionary has one value type, either integer or float. Use indexed
  reads and writes, `get(key, default)` with a matching numeric default,
  membership, `len` or iteration over keys, values and items. Updating an
  existing key preserves its position. Sets support `add`, membership and
  `len`. Iterating a set requires Python to preserve its iteration order.
  Inlined helpers may borrow a dictionary or set. Returning one or saving
  a second local reference makes the planner decline.
- Private dictionaries can also use literal string keys or keys generated
  from one integer field with fixed text on either side, such as
  `f"item_{i}"`. A program can use one such pattern. Literal lookups must
  match its exact decimal spelling. Keys stay private to lookup, membership
  and updates. Numeric and string keys cannot mix in one native map.
  Single-loop dictionary comprehensions and `enumerate` can supply entries.
- The launcher can keep instances of simple same-module classes in
  numeric slots. Comprehensions, appends and list literals can create
  private lists of fresh records, stored in one numeric array per field.
  Inlined helpers can return these lists. Repeated references to the same
  object in a literal still require Python.
- Larger programs can reuse the same physical slot for values whose
  lifetimes do not overlap. The analysis follows branches and loop edges,
  keeps array descriptors separate and accounts for formatted output.
  N-body fits 192 virtual slots into 70 of the 128 launcher slots.
- Warm hits skip Python startup hooks, including user-site packages.
  They use OS signal handling. Leave this option off for scripts that
  depend on startup hooks, instrumentation or custom builtins. A nonempty
  `PYTHONPATH` or `PYTHONIOENCODING` prevents a warm hit. The launcher
  also requires AVX2, Windows data protection and a source of at most 256 KiB.

The planner inspects the whole script without executing its module body.
It uses the compiler's dependency checks and emits relocatable instructions
and input slots. The launcher's cache key covers script bytes and compiler
version. Windows protects the recipe for the current user. The launcher
checks the digest, operands and allowed operations, patches its own native
templates and switches the memory from writable to executable. It reads
fresh arguments on every invocation. Failed checks and arithmetic overflow
fall back to Python before printing. Missing keys, dictionary size changes
during iteration and invalid pop indices also take this route. The launcher
discards private containers before Python reruns the original script.
Keep the runtime directory for misses and unsupported scripts.

## Numeric classes and lists of objects

```powershell
.\recompyler.exe run --native --stats examples/particle.py 1000000 0.001
.\recompyler.exe run --native --stats examples/particle_cloud.py 250000 0.01
```

The first example advances one damped oscillator and prints
`0.003375236800723787`. The second builds a list of 250,000 particles,
updates each through a method, then passes the list to a function that
sums their energies. It prints `40685791545905.27`.

The planner reads the class definition and extracts method code without
executing the class body. It inlines the constructor and methods. A local
alias points to the same fields as the original. Reading a field saves
its current value, so `c.value + c.bump(1)` uses the old value on the
left even when the call changes it.

- Define a class without explicit bases, decorators or class-level code.
  A docstring and a literal `__slots__` tuple matching the fields are fine.
  Define a fixed-arity `__init__` that assigns each field once in straight-line
  code. Numeric constants, arguments and arithmetic on previously initialized
  fields work. Later writes must preserve the field type.
- Constructors and methods share the eight-level call limit and the
  256-byte helper bytecode limit. The planner allows up to 16 fields on
  a single object within the 128-slot program budget. Inheritance,
  properties, dynamic attributes and returning an object for printing
  require Python.
- For a list, construct a new object for each iteration in the entry
  function, as in `particles = [Particle(i * 0.5, 0.0) for i in range(n)]`.
  Each integer or float field uses one of the eight private array
  descriptors shared with other numeric lists. The constructor executes
  eagerly for each row. Iteration, `len`, signed integer indexing and
  writes to existing fields work. Nested loops and subscripts can access
  the same row. Start with an empty list or a comprehension and append
  fresh objects directly, as in `particles.append(Particle(x, v))`.
  This also works in conditional loops and inlined functions. Each append
  must keep the same class and field types. Appending an existing object,
  replacing elements, clearing or reversing the list requires Python.

`examples/particle_batch.py 60000 60 0.01` filters 60,000 candidates,
appends 40,000 particles and performs 60 updates before summing energy.
The scalar native path took 11.47 ms warm versus 160.77 ms for CPython
and 173.06 ms for ordinary run (24 samples per mode).

For a comprehension over `range(stop)` without a filter, the launcher
allocates the exact output length once and writes each row by index.
Filtered comprehensions and ranges with an explicit start keep incremental
growth. On the particle cloud example with 400,000 particles and a 0.01
step, sizing reduced the warm median from 11.05 to 7.43 ms in separate
24-run measurements on minimal builds.

### Independent element updates

The opt-in launcher can build ordinary integer and float lists from range
comprehensions, or transform a private numeric list with a second
comprehension. For both private lists and object fields, it recognizes
unit-stride updates with float addition, subtraction, multiplication,
negation and absolute value.
It checks lengths and current allocation addresses on each entry. Reads
after a store to the same row see the new value. Cross-index reads,
branches and checked division keep the scalar loop. At least one final
scalar iteration preserves values used after the loop.

`--stats` reports the number of vectorized loop executions and elements.
Set `RECOMPYLER_STENCIL_SIMD=0` to compare with the same scalar plan.
The following benchmark rotates process order and verifies stdout.

```powershell
python tools/kernel_lab/bench_native_run.py --launcher $exe --compare-simd examples/particle_batch.py 60000 60 0.01
```

On a minimal Windows x64 build, 60 vectorized loops covered 2,399,760
elements. Warm medians were 6.16 ms with SIMD, 11.29 ms scalar and
160.33 ms CPython. SIMD won 24 of 24 comparisons against scalar.

### Ordered sums

For a read-only loop ending in `total += expression` or `total -= expression`,
the launcher can evaluate the independent terms in groups of four and
accumulate in input order. It uses a fixed 256-double buffer. If any
term depends on the running total, execution stays scalar. The particle
batch now reports one additional vectorized loop for its energy sum.

```powershell
python tools/kernel_lab/bench_native_run.py --launcher $exe --compare-simd examples/squared_error.py 50000 60 0.01
```

The minimal build took 7.01 ms warm versus 7.55 ms scalar and 117.82 ms
CPython. Ordered SIMD beat scalar in 20 of 24 paired runs. This is a
smaller benefit than for independent stores.

Direct iteration also works, as in `for value in readings`. With separate
transformation and reduction loops on a million values, the deviations
example took 9.00 ms warm versus scalar 12.16 ms and CPython 147.85 ms.
The minimal launcher won 22 of 24 SIMD comparisons.

If the only use of a numeric comprehension over a private sequence is
one unconditional traversal, the planner can stream each result directly
to that loop. The source must stay stable. Reading the list again, storing
it elsewhere or changing a captured value keeps materialization. On the
same example this removed one million temporary doubles (8 MB of payload).
One combined loop took 7.62 ms warm versus 9.46 ms with SIMD disabled.
It won all 24 paired comparisons and matched CPython (131.84 ms).

```powershell
python tools/kernel_lab/bench_native_run.py --launcher $exe --compare-simd examples/deviations.py 1000000 7.0123
```

### Measurements

Windows x64, December 14, 2026. Median elapsed times for fresh processes
using minimal development builds and the same procedure as the container
benchmarks below. All outputs matched CPython.

| Workload | Cache | CPython 3.14 | Ordinary run | run --native | Speedup vs CPython |
| --- | --- | ---: | ---: | ---: | ---: |
| One particle, 10 steps | Cold | 30.69 ms | 33.18 ms | 42.64 ms | 0.72x |
| One particle, 10 steps | Warm | 30.11 ms | 33.56 ms | 4.81 ms | 6.27x |
| One particle, 1,000,000 steps | Cold | 104.52 ms | 114.94 ms | 49.29 ms | 2.12x |
| One particle, 1,000,000 steps | Warm | 102.28 ms | 132.67 ms | 11.56 ms | 8.85x |
| 250,000 particles, one step | Cold | 91.84 ms | 93.45 ms | 48.62 ms | 1.89x |
| 250,000 particles, one step | Warm | 89.59 ms | 108.14 ms | 9.66 ms | 9.27x |

These ratios include startup. The tiny cold job lost all 12 comparisons
with ordinary run. Each larger workload won all 12 cold and 24 warm
comparisons with ordinary run.

```powershell
foreach ($n in 10, 1000000) {
    python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 2 --cold examples/particle.py $n 0.001
    python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 4 examples/particle.py $n 0.001
}
python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 2 --cold examples/particle_cloud.py 250000 0.01
python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 4 examples/particle_cloud.py 250000 0.01
```

## Coverage on the existing benchmark functions

For each of the 12 entries in `tools/bench_suite.py`, the probe appends
only `print(run())`. All twelve qualify for the interpreter-free launcher.
The timings below include process startup on Windows x64. The minimal
build used all six orders of execution, with 24 warm samples per mode
for spectral norm, Mandelbrot, Monte Carlo and integer dictionary DP
and 12 per mode for the other workloads. All outputs matched
CPython. Each native workload beat ordinary run in every pair.

| Function set | CPython 3.14 | Ordinary run | Native | Speedup vs ordinary |
| --- | ---: | ---: | ---: | ---: |
| N-body | 110.59 ms | 40.38 ms | 9.78 ms | 4.13x |
| Spectral norm | 125.78 ms | 37.27 ms | 8.06 ms | 4.62x |
| Fannkuch | 520.62 ms | 76.37 ms | 36.69 ms | 2.08x |
| Ray tracing | 42.18 ms | 36.90 ms | 5.82 ms | 6.34x |
| Text lexer | 156.92 ms | 34.79 ms | 9.85 ms | 3.53x |
| Mandelbrot | 106.94 ms | 35.95 ms | 11.12 ms | 3.23x |
| Monte Carlo | 221.51 ms | 37.28 ms | 8.18 ms | 4.56x |
| Array math | 269.53 ms | 38.49 ms | 10.45 ms | 3.68x |
| Dijkstra | 65.05 ms | 35.46 ms | 7.68 ms | 4.62x |
| Recursion | 98.85 ms | 40.53 ms | 6.02 ms | 6.73x |
| Word scoring | 43.56 ms | 42.40 ms | 6.65 ms | 6.37x |
| Integer dictionary DP | 55.31 ms | 38.92 ms | 9.56 ms | 4.07x |

To repeat the measurements from the checkout, set `$exe` to the
portable launcher and run the following from PowerShell.

```powershell
@'
from pathlib import Path
from runpy import run_path
import subprocess, sys, tempfile
suite = run_path("tools/bench_suite.py")["WORKLOADS"]
with tempfile.TemporaryDirectory() as root:
    for name in suite:
        script = Path(root) / (name + ".py")
        script.write_text(suite[name] + "\nprint(run())\n", encoding="utf8")
        subprocess.run([sys.executable, "tools/kernel_lab/bench_native_run.py",
                        "--launcher", sys.argv[1], "--rounds",
                        "2" if name.startswith(("01_", "03_", "05_", "06_", "08_", "09_", "10_", "12_")) else "4", script], check=True)
'@ | python - $exe
```

## Private container benchmarks

The sparse counter uses an inlined helper to count 4,093 possible keys
and checksums the entries in insertion order. The graph walk performs
depth-first traversal using a growing list as a stack and a set of
visited vertices. For the larger inputs below the scripts print
`1178851107` and `31429680`, respectively.

Windows x64, December 14, 2026. These are median foreground times for
fresh processes, including startup, using minimal development builds
without optional packages. Each cold cell used 12 empty caches. Each
warm cell used 24 launches after priming. The harness rotated all six
command orders and checked every stdout against CPython. Background
compilation waits were outside the timer.

| Script and input | Cache | CPython 3.14 | Ordinary run | run --native | Speedup vs CPython |
| --- | --- | ---: | ---: | ---: | ---: |
| Sparse counts, 10 | Cold | 36.50 ms | 39.82 ms | 48.21 ms | 0.76x |
| Sparse counts, 10 | Warm | 29.32 ms | 34.26 ms | 4.79 ms | 6.12x |
| Sparse counts, 1,000,000 | Cold | 137.46 ms | 143.44 ms | 47.77 ms | 2.88x |
| Sparse counts, 1,000,000 | Warm | 135.36 ms | 112.09 ms | 9.46 ms | 14.32x |
| Graph walk, 250,000 | Cold | 117.10 ms | 121.00 ms | 63.34 ms | 1.85x |
| Graph walk, 250,000 | Warm | 119.52 ms | 80.11 ms | 21.18 ms | 5.64x |

The tiny first invocation lost to ordinary run in all 12 trials. Both
larger inputs beat ordinary run in all 12 cold and 24 warm trials each.
These gains include startup and apply to these two integer workloads.

To reproduce, set `$exe` to the launcher path and run from the checkout.

```powershell
foreach ($n in 10, 1000000) {
    python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 2 --cold examples/sparse_counts.py $n
    python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 4 examples/sparse_counts.py $n
}
python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 2 --cold examples/graph_walk.py 250000
python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 4 examples/graph_walk.py 250000
```

## Mixed numeric benchmark

`examples/integral.py` uses the midpoint rule to integrate
`1 / (1 + x*x)` from zero to a floating-point upper bound. The outer loop
calls a sample function, which calls a second function to evaluate the
profile. Run the following twice from the bundle directory.

```powershell
.\recompyler.exe run --native --stats examples/integral.py 1000000 1.0
```

Both runs print `0.7853981633974411`. The launcher uses one 29-instruction
program for all three functions. With the earlier two-stage implementation,
Python still ran the script after saving the plan. That took 124.85 ms
on the first million-step run. The launcher now reopens the plan once
on a cache miss. If a cached computation already ran and hit a guard,
it goes directly to Python without trying the computation natively again.

Windows x64, December 14, 2026. Each cell is a median across fresh processes.
The benchmark rotated all six execution orders and checked stdout bytes
against CPython on each launch. Cold samples used separate empty caches
for 12 trials per command. Warm samples used primed caches for 24 trials.
The harness timed foreground execution with ordinary user-site settings
and waited for background workers outside each interval.

| Steps | Cache | CPython 3.14 | Ordinary run | run --native | Speedup vs CPython |
| ---: | --- | ---: | ---: | ---: | ---: |
| 10 | Cold | 32.93 ms | 40.98 ms | 49.32 ms | 0.67× |
| 10 | Warm | 32.67 ms | 36.14 ms | 5.23 ms | 6.25× |
| 1,000,000 | Cold | 107.89 ms | 127.46 ms | 50.57 ms | 2.13× |
| 1,000,000 | Warm | 107.75 ms | 34.58 ms | 7.33 ms | 14.70× |

The first small launch pays for planning and publication. This is a poor
trade for a one-off, short script. For the larger workload the native option
won every timed comparison against ordinary run. These numbers apply to this
numeric workload, including startup time.

From a checkout, set `$exe` to the portable launcher and run the following.

```powershell
foreach ($n in 10, 1000000) {
    python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 2 --cold examples/integral.py $n 1.0
    python tools/kernel_lab/bench_native_run.py --launcher $exe --rounds 4 examples/integral.py $n 1.0
}
```

## Earlier integer measurements

These tables describe the first integer-only version, before immediate
execution of a newly published plan.

Windows x64, December 14, 2026. Medians of fresh processes, including
startup, file reads, computation and printing. Every stdout was compared
with CPython. The first comparison used the same launcher on both sides,
independent caches, alternating order, `--stats` and disabled user site.
Cold samples used a fresh cache per launch. Warm samples followed one
full-size launch per side. Background worker waits were outside the timer.

| One million items | Cache | Ordinary run | With --native | Native option wins |
| --- | --- | ---: | ---: | ---: |
| Sieve | Cold | 32.73 ms | 36.58 ms | 0/6 |
| Sieve | Warm | 21.27 ms | 9.77 ms | 12/12 |
| Histogram | Cold | 29.02 ms | 32.46 ms | 1/6 |
| Histogram | Warm | 17.12 ms | 5.91 ms | 12/12 |

The extra planning cost was 3.85 ms and 3.44 ms respectively. A single
warm hit recovered that cost at these medians. All 24 warm trials hit
the native cache.

The second comparison used standard user-site settings and no timed
statistics. After priming and checking the route, the harness rotated
all six orders four times, giving 24 measurements per cell. Explicit
standalone compilation took 1.46 s and 1.34 s respectively, excluded
from launch times.

| Workload | Count | Stock CPython 3.14 | Warm --native | Explicit standalone |
| --- | ---: | ---: | ---: | ---: |
| Sieve | 0 | 30.41 ms | 5.12 ms | 3.20 ms |
| Sieve | 10,000 | 32.72 ms | 5.18 ms | 3.19 ms |
| Sieve | 1,000,000 | 98.44 ms | 10.19 ms | 6.23 ms |
| Linked checksum | 0 | 29.09 ms | 4.68 ms | 2.86 ms |
| Linked checksum | 10,000 | 30.31 ms | 4.79 ms | 2.88 ms |
| Linked checksum | 1,000,000 | 94.21 ms | 5.65 ms | 3.13 ms |

These are specialized numeric workloads. The ratios include avoided
startup work and do not predict performance for general Python programs.

To reproduce from a checkout, set `$exe` to the portable launcher. Use
unused output names for the standalone builds.

```powershell
python tools/kernel_lab/bench_delivery.py $exe $exe --cases prime_sieve histogram --native-run --cold --pairs 6
python tools/kernel_lab/bench_delivery.py $exe $exe --cases prime_sieve histogram --native-run --pairs 12
python tools/kernel_lab/bench_standalone.py --launcher $exe --native-run --rounds 4 --workload prime_sieve --output sieve.exe
python tools/kernel_lab/bench_standalone.py --launcher $exe --native-run --rounds 4 --workload linked_checksum --output checksum.exe
$env:RECOMPYLER_TEST_LAUNCHER = (Resolve-Path $exe).Path
python -m pytest tests/test_native_run.py
```

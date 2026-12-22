# RecomPyler on Windows x64, December 13, 2026

## Current build fields-1213

The default portable build beat CPython 3.14.4 on **12 of 12 warm workloads**
and 8 of 12 cold workloads. The warm geometric mean speedup was **3.78x
end to end** and **13.44x inside the workload**. All printed results matched
and no warm cache entries were rejected. These results cover one Windows x64
machine and a small set of programs. Small changes in launch time can flip
the result on the shortest ones.

```powershell
python tools/bench_suite.py --launcher dist/fields-1213/recompyler-0.2.0-win-amd64/recompyler.exe --pairs 8
```

One independent cold launch per program, followed by eight alternating
stock and warm pairs after cache publication. Times are in milliseconds.
Stock and warm columns show medians. Some programs round their output.

| Workload | Stock process | Cold process | Warm process | Warm speedup | Stock compute | Warm compute | Compute speedup |
|---|---:|---:|---:|---:|---:|---:|---:|
| N-body | 95.83 | 50.33 | 25.24 | 3.80x | 80.80 | 8.47 | 9.54x |
| Spectral norm | 107.94 | 51.32 | 20.75 | 5.20x | 90.99 | 3.96 | 22.97x |
| Fannkuch | 435.82 | 66.11 | 46.44 | 9.39x | 420.01 | 29.92 | 14.04x |
| Mandelbrot | 88.64 | 44.19 | 19.82 | 4.47x | 74.35 | 1.91 | 38.83x |
| Dijkstra | 52.74 | 74.86 | 25.55 | 2.06x | 37.86 | 8.93 | 4.24x |
| Text lexer | 143.57 | 41.31 | 20.85 | 6.88x | 126.44 | 1.37 | 92.34x |
| Monte Carlo | 199.62 | 37.99 | 19.04 | 10.48x | 184.24 | 1.81 | 101.66x |
| Word score | 29.74 | 51.24 | 21.35 | 1.39x | 15.02 | 4.54 | 3.31x |
| Recursion | 86.89 | 61.61 | 29.47 | 2.95x | 69.70 | 9.08 | 7.68x |
| Ray tracing | 22.01 | 45.45 | 21.70 | 1.01x | 7.03 | 4.67 | 1.50x |
| Integer dictionary DP | 34.48 | 59.67 | 21.85 | 1.58x | 20.37 | 5.44 | 3.75x |
| Array math | 250.65 | 44.23 | 23.77 | 10.54x | 232.58 | 4.56 | 51.03x |

The separate long script measured 2,030.5 ms on stock Python, 152.1 ms cold
and 107.2 ms warm for computation alone. Each is a single observation.

### Direct comparison against startup-1213

Each round ran both builds and stock Python in shuffled order with the same
script. The table shows median warm process times in milliseconds and how
often the new build finished first in each two-way comparison. The four
suite workloads used a runner printing the result and its computation time.
The last program builds 500,000 three-field objects and prints the last
object's fields in insertion order. Every output matched after excluding
the timing field.

| Workload | Previous | New | Stock | Wins vs previous | Wins vs stock |
|---|---:|---:|---:|---:|---:|
| Ray tracing | 24.89 | 23.51 | 23.73 | 42/60 | 37/60 |
| Dijkstra | 26.30 | 25.67 | 50.49 | 17/24 | 24/24 |
| Word score | 22.60 | 20.44 | 29.56 | 19/24 | 24/24 |
| Integer dictionary DP | 21.84 | 21.18 | 36.88 | 20/24 | 24/24 |
| 500k field-only constructors | 62.26 | 54.72 | 56.92 | 22/24 | 19/24 |

Ray tracing went from 20 deoptimizations and one retired entry to four
deoptimizations and no retirements. The new build's median lead over stock
was only 0.23 ms in this comparison. For the field-only constructor test,
the new build used Python passthrough, so its timing includes differences
between the bundled and stock interpreters.

### Changes and checks

- The portable executable embeds bytecode for two private modules and four
  startup codec modules. The encodings package remains on disk. If
  `PYTHONPATH` or `PYTHONOPTIMIZE` is set, the executable keeps regular
  imports. The wheel uses normal imports in all cases.
- Initial writes to inline instance fields now record insertion order through
  CPython's own helper. Attribute guards still handle changes to the class,
  descriptors and materialized dictionaries.
- A trial compiling a simple three-field constructor reduced interpreter
  exits but slowed a million iterations from 90.85 to 94.51 ms. Automatic
  compilation now skips constructors that only copy fields. Computed
  fields and explicit native compilation remain supported.
- A computed constructor with eight fields completed 129,998 of 130,000
  calls natively in a warm diagnostic. In 20 exploratory rounds its median
  loop time was 24.60 ms versus 31.47 ms previously and 26.02 ms on stock
  Python. Median process time was 44.67 ms versus 42.35 ms on stock Python.
  Regression tests were running during this experiment.
- 254 focused tests passed across 11 files. The relocated ZIP, installed
  wheel and portable import fallback matched stock Python on ordered fields,
  program arguments and seven encodings. The wheel needs the fork and
  `llvmlite` for native warm compilation. With the dependency hidden, the
  sample ran in passthrough mode.

## Previous build startup-1213

The local `startup-1213` build based on `7d11d3a8` beat stock CPython 3.14.4 on
**11 of 12 programs** with a trained cache. The warm geometric mean speedup
was **3.66x for the whole process** and **13.45x for the timed computation**.
8 programs finished faster on the first launch with an empty cache.
No per-function tuning was applied. Results describe these workloads on one machine.

### Default runner

Run from the checkout with stock CPython and the rebuilt portable executable.

```powershell
python tools/bench_suite.py --launcher dist/startup-1213/recompyler-0.2.0-win-amd64/recompyler.exe --pairs 8
```

Each workload starts with a fresh cache and a single cold observation.
After publication, eight pairs alternate launch order. Times are in milliseconds.
Process times include startup, imports and shutdown. Compute times cover
only `m.run()`. Stock and warm times are medians. Ratios use unrounded times.
Every printed result matched and there were zero rejected cache entries
on measured warm launches. Some programs round their answers before printing.

| Workload | Stock process | Cold process | Warm process | Warm speedup | Stock compute | Warm compute | Compute speedup |
|---|---:|---:|---:|---:|---:|---:|---:|
| N-body | 92.05 | 42.63 | 24.46 | 3.76x | 78.04 | 7.67 | 10.18x |
| Spectral norm | 98.87 | 49.26 | 22.39 | 4.42x | 83.55 | 3.59 | 23.27x |
| Fannkuch | 413.20 | 63.48 | 47.15 | 8.76x | 397.50 | 29.21 | 13.61x |
| Mandelbrot | 81.59 | 44.15 | 18.86 | 4.32x | 67.45 | 1.85 | 36.47x |
| Dijkstra | 52.76 | 69.87 | 25.79 | 2.05x | 37.23 | 8.84 | 4.21x |
| Text lexer | 128.54 | 39.13 | 17.99 | 7.14x | 114.49 | 1.31 | 87.55x |
| Monte Carlo | 181.55 | 38.14 | 18.99 | 9.56x | 167.78 | 1.83 | 91.65x |
| Word score | 28.46 | 46.25 | 20.09 | 1.42x | 14.41 | 4.29 | 3.36x |
| Recursion | 89.37 | 74.33 | 28.14 | 3.18x | 71.75 | 8.49 | 8.45x |
| Ray tracing | 20.44 | 43.07 | 21.94 | 0.93x | 6.84 | 4.74 | 1.44x |
| Integer dictionary DP | 37.38 | 61.96 | 23.63 | 1.58x | 21.79 | 4.97 | 4.38x |
| Array math | 239.41 | 42.08 | 23.84 | 10.04x | 223.02 | 4.54 | 49.12x |

The separate long script took 1922.0 ms on stock Python, 138.4 ms cold
and 114.2 ms warm for the timed computation, with one sample per mode.

### First launch versus the previous build

```powershell
python tools/bench_startup.py dist/tuned-1213/recompyler-0.2.0-win-amd64/recompyler.exe dist/startup-1213/recompyler-0.2.0-win-amd64/recompyler.exe --pairs 5
```

Each pair alternates which build runs first. Each launch uses a separate
empty cache. The benchmark checks cold and warm stdout against stock Python
and verifies both execution modes with `--stats`. Cold time is the median
foreground process duration. Ready time starts at launch and ends when the
background compiler publishes its cache, sampled at 100 ms intervals.
Other tests were running during these comparisons, so small differences
are uncertain. The table shows the second run. An initial five-pair
check with the same workload scripts and 25 ms polling recorded 17 wins
in 20 pairs. Across both runs the candidate won 37 of 40 comparisons
against the previous build. The default runner table above compares each workload with stock Python.

| Workload | Previous ms | New ms | New wins | Previous ready s | New ready s |
|---|---:|---:|---:|---:|---:|
| Ray tracing | 50.64 | 38.88 | 5/5 | 1.96 | 1.86 |
| Dijkstra | 85.73 | 69.00 | 5/5 | 6.95 | 5.62 |
| Word score | 56.17 | 46.79 | 5/5 | 0.96 | 0.96 |
| Integer dictionary DP | 58.72 | 51.37 | 5/5 | 0.56 | 0.66 |

### Warm launches versus both baselines

A separate check reused one trained cache per build and workload. It ran
all six orders of the previous build, new build and stock CPython five
times each. Each program printed only its answer. All 30 timed launches
per runner matched. Wins compare the new build to the previous build.

| Workload | Previous ms | New ms | Stock ms | New wins |
|---|---:|---:|---:|---:|
| Ray tracing | 22.46 | 21.79 | 21.53 | 21/30 |
| Dijkstra | 26.38 | 26.01 | 49.25 | 17/30 |
| Word score | 21.42 | 20.6 | 27.77 | 19/30 |
| Integer dictionary DP | 21.03 | 21.83 | 32.99 | 14/30 |

The largest reliable gains in this comparison are on first launch. Even with
121 fewer exits, warm Dijkstra only went from 26.38 to 26.01 ms, with 17
wins out of 30. Integer dictionary DP was 0.80 ms slower than the previous
build in the warm comparison, with 14 wins out of 30.

### What changed in startup-1213

- The compiler decodes a function once per stencil compilation and reuses
  that result across type and container choices. It skips redundant retries
  and the separate list-comprehension pass when there is no list append opcode.
- The training snapshot reads method identities from the copied adaptive
  bytecode. This removes the shutdown import of `ctypes` and the frame
  layout extension. The warm path also skips the `types` import and the
  training-only table of built-in descriptors.
- Dijkstra recorded 121 exits at bytecode offset 694, the lookup of
  `h_d.append`. The compiler now restores temporary numeric lists before
  this lookup, invalidates cached buffer pointers and handles numeric
  arguments directly. The diagnostic fell from 122 exits and three retired
  entries to one exit and zero retired entries. That last exit was in
  `build_graph` at its backward jump.

### Validation

The focused fork suite passed 234 tests across ten files. A separate list
growth check compared 1,132 lines of output against stock Python on a
cold launch and two warm launches. It included shared and separate lists,
subclasses that override append, and exceptions during growth. Both release
archives passed integrity checks and the wheel was installed and smoke-tested.

### Remaining overhead

In a separate 30-run ray-tracing probe, the new build reached the first
timestamp in 13.52 ms versus 11.71 ms on stock Python. Importing the
workload took 0.81 versus 0.33 ms, and computation took 4.71 versus
6.83 ms. Median total times were 21.43 and 21.46 ms respectively.
The phase medians are independent. Small shifts in startup time can
reverse the result. Focus the next experiment on the time before the
first user instruction and on repeated constructor exits in `Vec3.__init__`.

### Earlier fixes in the same branch

The exit hook now merges sequence observations from all eligible functions
before handing a single snapshot to the detached compiler. The worker starts
later, so an immediate second launch can still encounter an incomplete cache.
The runner also monitors calls from imported wrappers invoked directly by the
script, allowing native execution during a kernel's first call.

The warm loaders previously used one placeholder for both `array.array` and
`itertools.count` when neither module was imported. This broke an identity
check and caused seven rejections in Dijkstra, two in N-body and one in word
score. Distinct placeholders preserve the check without importing either
module. Branches that jump to the same loop header can now share compiled
code and identical cache payloads while retaining separate dispatch state.

In a separate Dijkstra comparison with `--stats`, the new build won 11 of 12
alternating warm pairs against the earlier `review-1213` build. Median process
time fell from 55.50 to 30.04 ms and computation from 35.57 to 8.80 ms.
The typed module shrank from 784,112 to 493,051 bytes (37% smaller).
Time from first launch to cache publication fell from 12.14 to 7.22 seconds
in one trial per build. Background compilation continues after the cold
process exits, so publication time is separate from cold process time.

### Optional per-function tuning in the earlier build

For a repeatable program, `recompyler tune --functions 4 benchmark.py`
tests up to four large cached functions. This can execute the script up to
57 times. Only use it when repeating all side effects is safe. Normal
launches never replay the program. The tuner requires matching stdout and
a win in all five pairs before accepting a function exclusion. It then
compares the selected combination with the bundled runtime's passthrough mode.
Mixed results preserve the previous setting.

With the following program, leaving string matching in Python and keeping
the checksum native reduced median process time from 45.13 to 38.53 ms
during the exclusion trial. The final comparison measured 39.3 ms for
that combination versus 110.9 ms in passthrough. The tuner kept both
Dijkstra functions native and left ray tracing unchanged after mixed results.

```python
def count_matches(samples):
    count = 0
    for x in samples:
        if x.startswith("ab") or x.endswith("7"):
            count += 1
    return count

def checksum(n):
    acc = 0
    for i in range(n):
        acc = (acc + i * i) % 100000007
    return acc

print(count_matches(["abc", "xyz", "a77", "ok"] * 150000))
print(checksum(2000000))
```

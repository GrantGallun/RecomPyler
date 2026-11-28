# RecomPyler 0.2.0 Windows release check

Tested November 28, 2026 on Windows x86-64 with stock CPython 3.14.4. The final portable release was built from `a201e311` on `perf/refinement`. The starting build was the local portable bundle available before this work, including uncommitted changes on top of `d8fb0621`.

## Whole-process timings

Each cell is median milliseconds across five interleaved process launches. The two RecomPyler builds used independent caches and had a separate training run before timing. Timings include startup, imports and output. All 12 programs matched the expected stdout or generated file on every timed launch. The speedup column divides stock time by final release time.

| Program | Stock CPython | Starting build | Final release | Speedup |
|---|---:|---:|---:|---:|
| Euler 78, integer partitions | 1059.0 | 102.8 | 105.9 | 10.00× |
| Merge sort | 333.1 | 276.3 | 287.5 | 1.16× |
| Euler 5, least common multiple | 17.6 | 31.5 | 25.3 | 0.70× |
| Euler 25, Fibonacci numbers | 53.8 | 62.8 | 61.4 | 0.88× |
| Euler 40, decimal digit product | 100.7 | 100.7 | 96.0 | 1.05× |
| Simpson integration | 152.8 | 159.8 | 159.4 | 0.96× |
| IIR filter | 223.5 | 235.4 | 226.9 | 0.99× |
| Euler 44, pentagonal numbers | 2971.4 | 3494.5 | 3413.0 | 0.87× |
| Euler 49, prime permutations | 175.0 | 132.2 | 136.4 | 1.28× |
| Euler 22, name scores | 26.3 | 33.2 | 34.2 | 0.77× |
| Pygments, Python to HTML | 436.0 | 475.2 | 488.0 | 0.89× |
| Python-Markdown, tables and table of contents | 521.0 | 555.5 | 533.3 | 0.98× |

The merge-sort driver sorted 16 lists of 12,000 seeded integers and checked each against Python's sorted output. Simpson integration evaluated 16 intervals with 65,536 subdivisions each. The order-eight IIR filter processed 262,144 samples. Pygments read 255,174 bytes of Python source and Python-Markdown read 503,691 bytes of Markdown. Both renderers were checked against the digest of the entire HTML file. The runs disabled user-site packages and fixed the Python hash seed.

On its single first launch with an empty cache and diagnostics enabled, the final binary took 1063 ms on partitions, 356 ms on merge sort, 636 ms on Pygments and 1008 ms on Markdown. The headline 10× partitions result requires the trained cache.

## Why CPython still wins some cases

Running the bundled interpreter directly took 13.7 ms on Euler 5. Invoking the same runtime through RecomPyler took 25.3 ms. The runner found no work to accelerate, so its setup added about 12 ms.

On Euler 44 the bundled interpreter took 3106.7 ms directly, the final runner took 3413.0 ms, and stock took 2971.4 ms. The final runner beat the starting build in all five pairs. It still recorded 1.83 million native completions and 65 deoptimizations on its diagnostic launch. Native completions alone do not measure time saved.

Pygments took 445.3 ms directly on the bundled interpreter and 488.0 ms through the runner. Markdown took 537.7 ms directly and 533.3 ms through the runner, which reported zero accelerated entries. The merge-sort regression against the starting build also reproduced in 12 additional alternating pairs, with a median paired cost of 12.0 ms. Its cause remains open.

## Additional workloads

Two programs were selected after the changes. Each was run for three interleaved rounds with a fresh cache per round. Both matched stock's full-output digest every time. Neither reported native acceleration or produced a ready cache within the three-second observation window.

| Workload | Stock | First launch | Repeat launch |
|---|---:|---:|---:|
| Aggregate 220,000 CSV invoices and format a JSON report | 360.5 ms | 352.9 ms | 337.8 ms |
| Canonicalize an XML catalog with 30,000 items | 475.1 ms | 467.5 ms | 485.3 ms |

## Verification

The nine release-focused test files passed all 196 tests. The installed wheel passed its CLI smoke test on stock CPython, and its native adapter loaded on the matching fork. Both archives passed ZIP integrity checks. The portable binary loaded a 260-character cache path on a long-path-enabled Windows host. On the exact same integer-partition program the earlier launcher missed that cache and took approximately 1.09 seconds per launch.

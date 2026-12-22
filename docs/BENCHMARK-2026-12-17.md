# Fixed execution costs, December 17, 2026

The comparison uses the portable Windows builds in `.cache/warmfront/final` and `.cache/fixedcosts/final`. Each uses the bundled CPython fork with the interpreter JIT disabled. All evidence paths below are relative to `.cache/fixedcosts`.

## Running multiple jobs in one process

Previously a job copied `os.environ` through its Python mapping API, constructed two key views and decoded every value again during restoration. On CPython the runner now copies the underlying dictionary and compares the current dictionary to that snapshot. It decodes only changed keys and values during restoration. It still uses the public mapping to restore the process environment inherited by children. Custom mappings keep the public mapping path. The runner takes a fresh snapshot per job. This still costs a dictionary copy and comparison proportional to the size of the environment.

The `sessions.py` harness ran 300 jobs per process on a single logical CPU. Eight alternating pairs followed a separate instrumented warmup. It checked every reply against the bundled Python result. Process times include startup, output and shutdown with statistics disabled. Job medians use the instrumented process and exclude startup. The default environment had 139 entries. The larger case added 256 entries.

| Workload | Previous process ms | Current process ms | Reduction | Median job µs before / after |
|---|---:|---:|---:|---:|
| Small sum | 42.53 | 22.76 | 46.5% | 67 / 8 |
| Imported function | 51.25 | 31.07 | 39.4% | 81 / 22 |
| Native reduction | 74.28 | 43.79 | 41.1% | 109 / 56 |
| Change, remove and add variables | 58.87 | 42.41 | 28.0% | 120 / 72 |
| Larger environment | 93.80 | 30.09 | 67.9% | 262 / 17.5 |
| Local module isolation | 170.23 | 145.24 | 14.7% | 526.5 / 378 |

The candidate won all eight pairs in each row. The imported function had zero native hits, which isolates a gain that also applies to ordinary Python work. The native reduction completed through a stencil. The local isolation case continued to discard and reload application modules. See `sessions.json`, `sessions.log` and the per-case `.stats` files. The [session tests](../tests/test_session.py) cover exception cleanup, environment replacement, inherited values and ordinary unchanged jobs.

## Warm loading and dispatch

The launcher now reads the manifest before taking the source stamp, so a matching absolute script input can reuse that fresh observation. The tuner, worker and array setup keep separate checks. File validation groups expected compiler inputs by name length and then compares full names and stamps. The loader resolves qualified frame helpers on demand. It retains separate namespaces for helpers and ordinary exports.

The GIL-held borrowed entry path compares weak referent identities to the function and code held by the active frame. It also verifies that the function still points to that code. The generator anchor and owned-reference paths keep their lifetime and scope checks. The builtins guard shares the same exact-string key check as module binding. An unexpected key defers loading without invoking user comparisons.

The mapped-call experiment ran eight paired fresh processes per build on a single logical CPU after the other tests finished. Each process timed 13 batches of 300,000 calls per expression, discarded the first two and verified 3.9 million native completions for each expression. Times include iteration and summation. See `entry/probe.py`, `entry/quiet.log` and `entry/view.py`.

| Call | Previous ns | Current ns | Pairs improved |
|---|---:|---:|---:|
| Integer addition | 38.32 | 37.05 | 7/8 |
| Float affine | 42.02 | 40.58 | 8/8 |
| Integer polynomial | 38.37 | 36.55 | 8/8 |
| Larger integer expression | 42.62 | 41.26 | 7/8 |

The reductions range from 3.2% to 4.7%. In a separate run overlapping the tier tests, one case lost 5.3% and won only four pairs out of eight. The other three improved. That run remains in `entry/final.log`.

The binding experiment opened warm packs for already imported modules and included one verified call per module. It alternated eight process pairs, each measuring 33 sessions per module count. The table uses medians of process medians. See `bind/release.py`, `bind/timings.py` and `bind/release.log`.

| Check | Previous µs | Current µs | Pairs improved |
|---|---:|---:|---:|
| Compiler signature, explicit root | 81.48 | 45.22 | 8/8 |
| Compiler signature, search path | 125.38 | 87.88 | 8/8 |
| One module through first call | 174.05 | 137.75 | 7/8 |
| Four modules through first calls | 276.70 | 236.70 | 7/8 |
| Sixteen modules through first calls | 691.35 | 651.35 | 5/8 |

The absolute savings are similar across module counts. The sixteen-module measurement was noisy. The loader still validates every requested file and binding.

## Standalone process costs

These process medians in ms use 28 alternating rounds after two warmups on one logical CPU, after the concurrent validation runs finished. Each invocation launches a new process against a trained cache. The Python control uses the earlier bundle's interpreter directly. All outputs were compared with that control. Separate statistics runs checked native hits. See `compare.py`, `quiet.log` and `launch-quiet.json`.

| Workload | Python | Previous | Current | Pairs improved vs previous |
|---|---:|---:|---:|---:|
| Package, 4,000 calls | 18.34 | 20.01 | 20.17 | 11/28 |
| Main, 4,000 calls | 17.41 | 18.68 | 19.18 | 9/28 |
| Package, 400,000 calls | 47.93 | 45.79 | 45.38 | 18/28 |
| Main, 400,000 calls | 46.79 | 44.46 | 44.08 | 18/28 |
| Package, 24 functions × 4,000 calls | 24.39 | 26.26 | 25.91 | 15/28 |

The two shortest examples regressed by 0.16 and 0.50 ms. Neither beat Python. Improvements on longer calls were small and cannot establish a general startup win. The first screen overlapping the tier tests showed mixed results too. Its data is in `compare.log`, `launch-paired.json` and `apps.log`.

## Experiments left out

A scratch launcher executing a frozen entry via a bootstrap command slowed the empty process from 19.68 to 19.99 ms over 44 measured rounds. The release kept the existing launcher. A separate experiment delaying discovery imports into monitored code exposed internal imports to application hooks. The release binds the helpers before executing application code and keeps the normal fallback. See `pilotbench.log` and [the setup regression tests](../tests/test_launch_setup.py).

## Verification

The portable audit matched all 159 outputs and 168 native function records from the preceding release. All 114 focused checks passed. The debug selection passed 1,204 tests and 20 subtests with seven optional skips and one existing deprecation warning. The tracking runtime passed 317 including those seven. The typed tier passed 108 and the CLI passed 95. These selections overlap.

The live NumPy session returned 128 byte-identical replies, including 112 AVX2 jobs and 16 fallback jobs. Both module naming schemes emitted six, zero, two and zero objects through cold, move, edit and rollback. The isolated runtime loaded its own NumPy and LLVM. The archive passed CRC checks for 1,663 entries. Evidence is in `live.log`, `final-*.log` and `parity/work.json`.

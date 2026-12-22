# Choosing which dependencies to compile

Windows x64, CPython 3.14.4, December 13, 2026. Build `density-1213`.

Across the original nine workloads, total background wait dropped from
**91.6 to 3.8 seconds**. The repeat geometric mean stayed near parity with
stock Python (1.019x here, 1.021x previously). The biggest remaining
user-visible cost is the first launch. All nine first launches took longer
than the corresponding median stock times.

## What changed

The detached worker used to prioritize modules by the number of observations.
Two large PyYAML emitter functions took 3.90 and 6.23 seconds to compile in a
diagnostic run. The entire emitter took 12.18 seconds, just beyond the normal
12-second worker timeout. The module could lose all its compiled entries.
The scanner took another 8.65 seconds. In the previous benchmark the global
20-second budget ran out and PyYAML got an empty cache.

The new worker screens installed dependencies when more than eight of their
code objects have hot observations. It keeps synthetic feedback from the
first tier. Otherwise it looks for arithmetic or specialized indexing in
observed loops and at least two specialized arithmetic operations in straight
line code. It estimates complexity by counting branches plus twice the
number of calls, allowing 12 plus one per two arithmetic operations. A loop that takes more
than eight calls to reach 16 backedges is usually too short to repay
native entry costs. The runner captures that count as the loop becomes
hot. Measuring it at exit loses the distinction because both counters
stop at 16. A function with several loops keeps the most favorable count.
The filter uses these as heuristics. A complex loop can be profitable even if this
filter declines it.

The worker leaves the main script and local project modules on the existing
planner. It retains skipped functions as potential callees with their
bindings and feedback. When every candidate in a module is skipped, a
change to that module's source still invalidates the cached decision.
The per-module timeout and global budget are unchanged.

## Reproduce

Run these from the repository with the same packages available to both
interpreters. The original nine workloads and versions are described in
[the earlier report](EXTERNAL-2026-12-13.md).

```powershell
$exe = "dist/density-1213/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/bench_external.py --launcher $exe --pairs 8
python tools/bench_external.py --launcher $exe --pairs 8 --cases toml bs4 pycparser
python tools/bench_suite.py --launcher $exe --pairs 8
```

For a comparison with the original selection strategy, set
`$env:RECOMPYLER_DEPENDENCIES = "full"` before running a benchmark.
This keeps the two caches separate. Unset the variable to restore automatic
selection. To see individual warm entries, set
`$env:RECOMPYLER_ENTRY_STATS = "1"`. The runner reads existing counters at
process exit. It reports the file, function, source line, entry kind, bytecode
offset, attempts, deoptimizations and retirement status for live code. File
paths appear in stderr. The diagnostic is off by default.

## Where the fallbacks happened

On the mpmath workload, the full planner recorded 785 deoptimizations and
11 retirements. Of those deoptimizations, 548 came from 1,117 attempts
at `_normalize1`. The fraction for that function stayed just below the runtime's
50% retirement threshold. Automatic selection recorded 32
deoptimizations, all in `mpf_besseljn`. Its start and backedge both
retired without any successful native completions. There is still some
unproductive compilation here.

The first prototype screened for code complexity alone. PyYAML then
reported 6,296 native completions, all on two scanner backedges. However,
it lost all eight repeat comparisons with CPython. A longer run performing
four load/dump cycles measured 228.36 ms for the work versus 219.55 ms with
native execution disabled. Excluding individual functions did not isolate a
single culprit.

Each of the selected PyYAML loops took 10–16 calls to reach 16 backedges.
With the additional loop-length check, PyYAML now chooses passthrough
without waiting for the compiler budget to expire. A separate controlled
test ran the same installed package function 200 times. One element per
call selected passthrough. With 32 elements per call the function recorded
200 native completions. Both outputs matched CPython.

## Whole-process benchmarks

Each case starts with a fresh cache and one cold launch. After publication,
the harness checks the execution mode, then alternates the order of eight
paired launches. The stock and repeat columns are median milliseconds.
The two wait columns measure time from the first process exiting to cache
publication, sampled every 100 ms. That wait is independent of the foreground
process time. A dash means no cache was published. Speedup is stock divided
by repeat. The harness verifies the full stdout of every launch.

| Package | Stock | First | Repeat | Speedup | Wins | Earlier wait | New wait | Repeat mode |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| markdown | 130.48 | 189.69 | 120.52 | 1.083x | 7/8 | 20.1s | 1.6s | warm-cache |
| yaml | 93.98 | 138.86 | 94.18 | 0.998x | 5/8 | 20.1s | 0.2s | warm-passthrough |
| jinja2 | 97.19 | 144.98 | 100.53 | 0.967x | 3/8 | 5.3s | 0.1s | warm-passthrough |
| pygments | 126.79 | 151.53 | 124.87 | 1.015x | 5/8 | 10.1s | 0.2s | warm-passthrough |
| networkx | 245.22 | 319.78 | 218.98 | 1.120x | 8/8 | 13.4s | 0.4s | warm-passthrough |
| dateutil | 115.86 | 145.13 | 116.05 | 0.998x | 4/8 | 12.4s | 0.6s | warm-cache |
| packaging | 104.07 | 105.65 | 104.57 | 0.995x | 3/8 | - | - | cold |
| mpmath | 59.20 | 88.05 | 60.25 | 0.983x | 3/8 | 10.2s | 0.7s | warm-cache |
| numpy | 147.94 | 150.39 | 144.22 | 1.026x | 6/8 | - | - | cold |
| toml | 43.84 | 71.59 | 40.88 | 1.072x | 6/8 | n/a | 0.1s | warm-passthrough |
| bs4 | 197.00 | 186.37 | 143.04 | 1.377x | 8/8 | n/a | 0.4s | warm-cache |
| pycparser | 76.37 | 125.66 | 78.58 | 0.972x | 5/8 | n/a | 0.5s | warm-passthrough |

The first nine rows use the same workloads as the previous build. The
last three were added after the first selection rules were drafted.
They parse and serialize a 400-host configuration with toml 0.10.2,
extract links from 800 articles with Beautiful Soup 4.15.0, and parse
and regenerate 180 C functions with pycparser 3.0. The two panels measured
1.019x and 1.128x on repeat. Combined, the 12 external cases measured
**1.046x on repeat** and **0.766x on first launch**. Six repeat medians
were faster than stock. Small differences can reverse on another run.

Waiting for an empty cache to be published can still have value. A
passthrough launch skips profiling. The NetworkX win in passthrough
does not demonstrate faster native graph traversal. Likewise, a
warm-cache label by itself does not prove that any native entry completed.

## Same-build comparison

The following experiment used independent caches for automatic and full
dependency selection in the same executable. First-run publication delays
were measured while regression tests ran, so machine load could affect
them. The 16 paired repeat launches ran after the test suite and other
benchmarks finished. Their order alternated, and all outputs matched stock.
Repeat columns are median whole-process times in milliseconds.

| Case | Auto wait | Full wait | Auto repeat | Full repeat | Auto wins |
|---|---:|---:|---:|---:|---:|
| PyYAML | 0.20 s | 20.05 s | 102.24 | 94.28 | 5/16 |
| mpmath | 0.76 s | 10.41 s | 58.10 | 61.46 | 14/16 |
| toml | 0.05 s | 15.42 s | 43.33 | 42.40 | 8/16 |
| Beautiful Soup | 0.36 s | 20.05 s | 140.86 | 147.78 | 12/16 |
| pycparser | 0.46 s | 16.02 s | 77.90 | 82.11 | 13/16 |

PyYAML ran in passthrough for both modes. A further 24 alternating pairs
reversed the initial result (94.17 ms automatic, 97.21 ms full, 18 automatic
wins). The clear gain is avoiding an expensive background build. A repeat
speed difference for PyYAML is inconclusive.

## Release checks

The main run passed 262 tests across 11 test files. Two additional integration
cases with one and 32 elements passed separately. The portable ZIP and wheel
passed archive integrity checks. The relocated executable and the extracted
wheel on the fork both retained an accelerated numeric loop alongside 20
installed wrapper functions, matching the stock result.

All 12 built-in benchmarks matched the reference output with zero warm cache
rejections. Warm process speedup was 3.88x and warm compute speedup was 13.28x
by geometric mean. All 12 repeat process medians were lower, although ray
tracing was effectively tied (19.98 versus 20.07 ms). Eight first launches
were faster. The separate long computation took 1,939.2 ms stock, 147.9 ms
cold and 106.7 ms warm, with one measurement per mode.

## Next measurement

The [first-launch follow-up](STARTUP-2026-12-13.md) compares this build with
the next portable release on all 12 installed-package workloads.

Separate first-launch time into import monitoring, candidate discovery,
compilation and shutdown costs. The new policy mostly changes work that
happens after exit. For instance, NetworkX still took 320 ms on the first
launch versus 245 ms stock. Test any reduction in monitoring with the
mixed-package and loop-density cases to ensure the runner can still discover
useful numeric loops.

# Worker L warm-cache fixed cost

The Worker L implementation is on `codex/fixed-cost`, based on `8bb8153e`.
The optional console built-in is committed as `cde08c2` on the fork branch `rp/pgo`.

The Windows launcher imports `_recompyler_fork` directly. The separate
extension works with the existing console, and the optional built-in removes
the extension DLL load. Both versions link the frame helpers they need and
leave the compiler packages and frame-provider module out of warm imports.
The existing package import resolves to the same adapter when compiler or
explicit-install callers use it.

Format 3 packs carry the loaded Python DLL build ID, the adapter build ID, the
exact build-time compiler and frame-provider digest, and a snapshot of the
input file identities, sizes and change times. Training verifies the digest
against the compiler and provider on disk. Training also checks that the
provider and bundled helpers were compiled from the same frame ABI sources.
The console uses its loaded PE build ID, so relinking invalidates prior packs.
Warm startup compares the stored identity and inspects directory metadata for
the first compiler directory on the search path. A same-size compiler edit followed
by restoration of its last-write time still changes the NTFS change time.
Format 2 packs require retraining.

The loader verifies each payload before unmarshaling it. Trusted local packs
use hardware CRC32C where available, with SHA-256 support on other CPUs. The
index and code fingerprint still use SHA-256. Code, dependency, object and
builtin checks still gate execution. Incompatible packs and entries fall
back to interpretation, and entries that never run remain unloaded.

The console was profiled on all four warm workloads and linked with PGUpdate.
The link used profile data for all 244 functions. The existing optimized
`python314.dll` remained byte-for-byte identical. The fork's standard-library
bytecode cache was refreshed after installing the console.

## Timing results

The eight cohort medians put warm fixed cost at **0.341 to 0.669 ms**, down
from **3.35 to 4.02 ms** in Worker K's report. Warm beat stock in all eight
paired medians by **12.80 to 76.22 ms**. Much of the whole-process advantage
came from the fork's shared startup and workload improvements. Against
the same plain PGO fork, the warm path gained most on statistics and
colorsys at REPS=50. Textwrap's workload phase stayed essentially flat
and its whole process was about 0.65 to 0.84 ms slower than plain PGO.

The final difflib REPS=3 import trace attributed **32 microseconds** to
`_recompyler_fork` and showed zero imports of the compiler packages or
frame provider. The launcher measured an adapter-import median of
32.2 to 33.2 microseconds across cohorts. The trace's first pack access took 3.74 ms.
Across the ten-trial cohorts the pack/index median was 0.109 to 0.130 ms,
including the per-process open, map and index validation.
5 of 80 individual warm runs exceeded 1 ms fixed time. The highest was 20.63 ms, including 20.34 ms of pack/index time.

The development comparison against Worker K put difflib's extension
import median at 2.15 ms for the package import and 0.90 ms for the
standalone adapter. The separate three-pair difflib REPS=3 checksum
probe used both profiled consoles with the same optimized DLL and
matched stdout. Median checksum time fell from 190,100 ns with SHA-256
to 78,000 ns with CRC32C. Median total first-use time was 476,600 ns
and 347,200 ns respectively.

### Whole-process wall time (ms)

Ten trials per workload and repetition count. Each trial ran fresh stock,
plain PGO fork, and warm PGO fork processes, rotating the six execution
orders. Difference columns are medians of the within-trial differences.
All 240 stdout captures matched within their cohorts. Warm processes
registered/loaded 5/6 entries for difflib, 4/6 for statistics, 2/2 for
textwrap, and 1/1 for colorsys. They rejected zero images.

| Reps | Workload | Stock | PGO | Warm | Warm minus stock | Warm minus PGO |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | 69.20 | 50.80 | 49.83 | -19.57 | -0.98 |
| 50 | statistics | 456.79 | 453.43 | 380.98 | -76.22 | -70.54 |
| 50 | textwrap | 132.58 | 117.40 | 118.31 | -13.08 | +0.84 |
| 50 | colorsys | 322.03 | 302.36 | 295.13 | -26.52 | -6.01 |
| 3 | difflib | 61.46 | 42.78 | 43.32 | -18.11 | +0.68 |
| 3 | statistics | 86.78 | 67.45 | 64.23 | -22.59 | -3.32 |
| 3 | textwrap | 60.51 | 46.93 | 47.54 | -12.80 | +0.65 |
| 3 | colorsys | 71.94 | 56.86 | 56.71 | -15.26 | -0.17 |

### Process account (ms)

Each column is the median of the corresponding phase. Workload time
subtracts first-use work. Exit includes cache close, account output,
and process shutdown.

| Reps | Workload | Mode | Startup | Imports | Setup | First use | Workload | Exit |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | stock | 43.073 | 0.152 | 0.001 | 0.000 | 22.045 | 3.994 |
| 50 | difflib | fork | 30.903 | 0.150 | 0.001 | 0.000 | 15.658 | 3.897 |
| 50 | difflib | warm | 30.831 | 0.184 | 0.272 | 0.364 | 14.183 | 3.951 |
| 50 | statistics | stock | 43.273 | 0.152 | 0.001 | 0.000 | 408.246 | 5.307 |
| 50 | statistics | fork | 31.499 | 0.154 | 0.001 | 0.000 | 415.672 | 5.321 |
| 50 | statistics | warm | 31.523 | 0.185 | 0.278 | 0.346 | 343.331 | 5.392 |
| 50 | textwrap | stock | 43.630 | 0.152 | 0.001 | 0.000 | 81.653 | 4.876 |
| 50 | textwrap | fork | 31.842 | 0.152 | 0.001 | 0.000 | 80.915 | 4.733 |
| 50 | textwrap | warm | 31.941 | 0.189 | 0.263 | 0.270 | 80.705 | 5.024 |
| 50 | colorsys | stock | 42.859 | 0.155 | 0.001 | 0.000 | 272.470 | 5.070 |
| 50 | colorsys | fork | 31.333 | 0.152 | 0.001 | 0.000 | 265.988 | 5.110 |
| 50 | colorsys | warm | 31.165 | 0.184 | 0.233 | 0.074 | 258.509 | 5.186 |
| 3 | difflib | stock | 41.958 | 0.151 | 0.001 | 0.000 | 15.354 | 3.986 |
| 3 | difflib | fork | 30.567 | 0.151 | 0.001 | 0.000 | 8.209 | 3.771 |
| 3 | difflib | warm | 30.613 | 0.185 | 0.269 | 0.351 | 8.080 | 3.831 |
| 3 | statistics | stock | 42.547 | 0.152 | 0.001 | 0.000 | 39.564 | 4.348 |
| 3 | statistics | fork | 30.866 | 0.151 | 0.001 | 0.000 | 32.136 | 4.330 |
| 3 | statistics | warm | 31.026 | 0.183 | 0.278 | 0.359 | 27.937 | 4.304 |
| 3 | textwrap | stock | 42.370 | 0.154 | 0.001 | 0.000 | 13.921 | 3.913 |
| 3 | textwrap | fork | 30.896 | 0.151 | 0.001 | 0.000 | 12.084 | 3.929 |
| 3 | textwrap | warm | 30.774 | 0.186 | 0.260 | 0.250 | 12.118 | 3.927 |
| 3 | colorsys | stock | 43.175 | 0.153 | 0.001 | 0.000 | 24.162 | 4.314 |
| 3 | colorsys | fork | 30.978 | 0.152 | 0.001 | 0.000 | 21.587 | 4.200 |
| 3 | colorsys | warm | 30.978 | 0.184 | 0.233 | 0.075 | 21.013 | 4.207 |

### Warm loader stages (ns)

Fixed total is the within-process sum of adapter import, setup and
first use, reported as the median across ten runs. Checksum time is
included in the payload stage. Fingerprint and helpers includes the
live file snapshot, build identity checks, and frame helper addresses.
Close is timed separately.

| Reps | Workload | Adapter import | Hook | Pack/index | Fingerprint and helpers | Enroll | Code | Payload | Checksum | Bind | Map | First use total | Fixed total | Close |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | 32,800 | 8,900 | 126,100 | 106,100 | 29,100 | 24,650 | 140,400 | 77,450 | 89,200 | 99,000 | 363,950 | 668,900 | 42,950 |
| 50 | statistics | 32,350 | 9,050 | 129,850 | 106,350 | 31,400 | 25,350 | 106,100 | 56,300 | 122,100 | 82,450 | 346,250 | 662,600 | 53,350 |
| 50 | textwrap | 33,200 | 9,250 | 128,450 | 106,550 | 18,200 | 14,800 | 127,250 | 58,500 | 50,350 | 71,600 | 269,650 | 570,850 | 44,900 |
| 50 | colorsys | 32,500 | 8,800 | 108,750 | 101,450 | 12,300 | 8,650 | 16,450 | 10,100 | 27,300 | 20,250 | 74,100 | 340,550 | 15,150 |
| 3 | difflib | 32,400 | 8,850 | 124,600 | 104,850 | 29,000 | 24,600 | 134,800 | 76,250 | 89,700 | 91,000 | 351,250 | 654,600 | 40,400 |
| 3 | statistics | 32,200 | 9,050 | 130,150 | 107,150 | 30,900 | 26,700 | 113,450 | 58,650 | 125,600 | 80,700 | 359,250 | 668,900 | 38,150 |
| 3 | textwrap | 32,600 | 9,050 | 123,050 | 105,500 | 18,050 | 14,150 | 114,700 | 58,150 | 47,950 | 65,450 | 249,700 | 535,800 | 30,300 |
| 3 | colorsys | 32,450 | 9,000 | 108,750 | 102,150 | 12,400 | 9,050 | 16,650 | 10,050 | 27,050 | 21,300 | 75,050 | 342,600 | 10,900 |

## Reproduction

Use the four unmodified scripts from the brief and train one pack per
workload at REPS=50. Reuse those packs at REPS=3. Set `PYTHONPATH=src`,
`PYTHON_JIT=0`, and `PYTHONDONTWRITEBYTECODE=1`. The adapter build command is
`python tools/build_ir_fork_entry.py -b <scratch>/b -t <scratch>/t`. Add `--builtin-header <scratch>/builtin` to build the matching provider and emit
the console header and frame-source digest file without rebuilding
the separate adapter.

For the Windows x64 built-in, set `RPWarmSource` to the absolute
`src/recompyler` directory and `RPWarmHeader` to the generated header
directory. The fork's PGO build supports these MSBuild settings. For a
console-only build, set `RPWarmCoreLib` to the existing optimized core's
`python314.lib`, and run PGInstrument then PGUpdate on `PCbuild/python.vcxproj` in a
scratch output directory with a copy of that core DLL. Train and run
warm workloads in the instrumented build to generate console profile
data, then train the acceptance packs with the final console beside
the production DLL. The binding guard compares builtin DLL identities,
including their loaded paths.

Use `tools/launch_typed_cache.py` with `train SCRIPT MODULE CACHE`, `warm SCRIPT MODULE CACHE` or `plain SCRIPT MODULE`.
The final profile and acceptance ran on logical CPU 14 in the timing
lock window 03:14:01 to 03:14:36 UTC on 2026-11-20. No pytest or build processes
were active. The coordination log records each release.
Raw data and build logs are in `.cache/l/` in this worktree.

## Verification

- PGO typed tier, entry toll, loop entries, and native cache passed
  105 tests in each file order. The stock typed gate passed 80 tests
  and skipped 25 fork-only tests.
- All eight native cache tests passed with the separate extension via
  the original console. Coverage includes trained-only delivery, cold
  and warm processes, input type changes, code and payload damage,
  builtin and observer guards, idle entries, stale build IDs, a changed
  compiler with its last-write time restored, and a changed provider
  following a verified hit. An incomplete earlier package on the
  import path also forces interpretation.
- The fork native registration and owned-call suites passed all 43
  tests. The staged setuptools package and the in-place upgrade each
  loaded the expected standalone adapter. An MSBuild negative test
  rejected a frame stamp from different source files.
- The broad stock comparison matched all 73 failing test IDs in
  Worker K's baseline. It recorded 6,163 passes, 32 skips, and five
  expected failures. The final stock typed gate used the rebuilt frame
  provider.

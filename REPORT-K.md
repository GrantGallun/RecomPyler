# Worker K native warm-cache loader

The commit titled "Load trained typed caches in the fork adapter" on
`codex/c-loader` contains the implementation, regressions, and report.
The branch starts at `57ce3c8d`.

Warm delivery now maps packs read-only on Windows. At import completion,
a C finder enrolls matching functions and nested generators from the
selected module's index. At the first eligible entry, C checks the source
code and the payload checksum, resolves live object and builtin identities,
and uses the existing executable image mapper to relocate the body. The
fork's frame, observer, recursion, and audit guards govern dispatch. An interpreted execution is available on a miss or failed
check. The trained-only launcher path uses one adapter import and one
session-open call and collects statistics when the script ends.

The C loader reads version 2 packs. It validates the index checksum,
the loaded CPython DLL's CodeView build ID, the Python version, and the
exact digest of the same compiler sources and native providers as before.
Packs stamped with the previous adapter binary require retraining. A
registered reader can retain its original mapped pack through replacement.
The explicit Python `install_module` API also supports offline packs.

The fork exposes per-code registration. Its existing dispatch interface
requires enrollment when the corresponding imported module is ready, so
the warm loader scans only that module's functions and looks up their
selectors in the index. It leaves executable bodies unloaded until they
are entered. The loader covers ordinary source and sourceless file
imports and already imported modules. Enrollment follows module initialization. Entry-script and child-interpreter cache delivery
are outside this change.

## Timing results

The measured fixed cost is **3.35?4.02 ms**, above the 1 ms target. The
adapter import accounts for 1.96?2.10 ms and the exact compiler fingerprint
and frame providers account for 1.01?1.32 ms. Hook insertion, pack/index,
enrollment, and first-use load together range from about 0.23 to 0.65 ms
using the stage medians. Worker J previously reported about 8.4 ms of
fixed cost. The final importtime profile for difflib REPS=3 attributed
882 ?s to `recompyler`, 718 ?s to `recompyler.ir`, 512 ?s to the
adapter itself, and 648 ?s to the frame provider import during
fingerprinting. That individual profile also recorded a 3.93 ms pack
access. The ten-trial pack stage medians were 0.12?0.13 ms.

At REPS=50 the paired warm wall median beat stock on difflib, statistics,
and colorsys. Textwrap remained about 2 ms slower. At REPS=3 warm beat
stock on difflib and statistics. Colorsys was within 0.27 ms of stock in
the paired median. The measured textwrap workload phase was roughly flat
against stock, consistent with the brief's assignment to the loader.

### Whole-process wall time (ms)

Ten trials for each workload and repetition count. Each trial runs three
fresh processes and rotates the six order permutations of stock CPython,
plain PGO fork, and the trained warm PGO fork. The difference columns use
the median of differences within each trial. All 240 stdout captures
matched within their cohorts. Warm processes registered/loaded 5/6
entries for difflib, 4/6 for statistics, 2/2 for textwrap, and 1/1 for
colorsys. They reported zero rejected images.

| Reps | Workload | Stock | PGO | Warm | Warm minus stock | Warm minus PGO |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | 68.46 | 61.00 | 64.42 | -4.20 | +3.61 |
| 50 | statistics | 458.06 | 465.48 | 398.76 | -58.66 | -66.56 |
| 50 | textwrap | 128.83 | 128.24 | 130.74 | +2.01 | +2.97 |
| 50 | colorsys | 321.98 | 317.79 | 308.00 | -14.33 | -8.94 |
| 3 | difflib | 64.60 | 56.84 | 60.83 | -3.68 | +3.88 |
| 3 | statistics | 89.45 | 82.07 | 81.84 | -7.28 | -0.14 |
| 3 | textwrap | 61.04 | 59.36 | 63.24 | +1.18 | +3.99 |
| 3 | colorsys | 71.53 | 68.96 | 72.05 | +0.27 | +2.92 |

### Process account (ms)

Each column is a median of the corresponding phase. The workload phase
subtracts measured first-use work. Exit includes closing the session,
printing the account, and process shutdown. The setup timing includes
hook insertion, pack/index validation, signature verification, and
enrollment. The workload phase also includes application imports and
finder/delegation calls surrounding the application loader.

| Reps | Workload | Mode | Startup | Imports | Setup | First use | Workload | Exit |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | stock | 42.846 | 0.153 | 0.001 | 0.000 | 21.715 | 3.744 |
| 50 | difflib | fork | 40.380 | 0.149 | 0.001 | 0.000 | 16.848 | 3.647 |
| 50 | difflib | warm | 40.581 | 2.113 | 1.406 | 0.462 | 16.104 | 3.772 |
| 50 | statistics | stock | 44.418 | 0.151 | 0.001 | 0.000 | 408.019 | 5.127 |
| 50 | statistics | fork | 42.284 | 0.153 | 0.001 | 0.000 | 417.347 | 5.177 |
| 50 | statistics | warm | 42.086 | 2.239 | 1.240 | 0.431 | 346.409 | 5.235 |
| 50 | textwrap | stock | 43.667 | 0.150 | 0.001 | 0.000 | 81.086 | 3.896 |
| 50 | textwrap | fork | 40.929 | 0.150 | 0.001 | 0.000 | 83.355 | 3.866 |
| 50 | textwrap | warm | 41.290 | 2.196 | 1.193 | 0.318 | 81.780 | 3.935 |
| 50 | colorsys | stock | 45.371 | 0.153 | 0.001 | 0.000 | 271.036 | 5.268 |
| 50 | colorsys | fork | 44.228 | 0.155 | 0.001 | 0.000 | 267.413 | 5.335 |
| 50 | colorsys | warm | 43.222 | 2.249 | 1.196 | 0.095 | 254.950 | 5.449 |
| 3 | difflib | stock | 44.940 | 0.152 | 0.001 | 0.000 | 15.217 | 4.159 |
| 3 | difflib | fork | 42.352 | 0.152 | 0.001 | 0.000 | 10.340 | 3.958 |
| 3 | difflib | warm | 42.311 | 2.240 | 1.491 | 0.471 | 10.212 | 4.132 |
| 3 | statistics | stock | 44.872 | 0.153 | 0.001 | 0.000 | 39.778 | 4.395 |
| 3 | statistics | fork | 42.558 | 0.154 | 0.001 | 0.000 | 34.815 | 4.514 |
| 3 | statistics | warm | 43.045 | 2.242 | 1.202 | 0.425 | 30.451 | 4.539 |
| 3 | textwrap | stock | 43.404 | 0.154 | 0.001 | 0.000 | 13.809 | 3.696 |
| 3 | textwrap | fork | 41.534 | 0.150 | 0.001 | 0.000 | 13.879 | 3.710 |
| 3 | textwrap | warm | 41.414 | 2.211 | 1.192 | 0.320 | 13.752 | 3.971 |
| 3 | colorsys | stock | 43.607 | 0.150 | 0.001 | 0.000 | 23.771 | 4.139 |
| 3 | colorsys | fork | 41.531 | 0.150 | 0.001 | 0.000 | 23.310 | 3.954 |
| 3 | colorsys | warm | 41.740 | 2.235 | 1.159 | 0.088 | 22.343 | 4.315 |

### Warm loader stages (ns)

Fixed total is the median of extension import plus setup plus first-use
time in each process. Close is reported separately. The first-use total
also includes bookkeeping around the individual stages.

| Reps | Workload | Extension import | Hook | Pack/index | Fingerprint/providers | Enroll | Code | Payload | Bind | Map | First use total | Fixed total | Close |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | 1,962,500 | 9,850 | 125,100 | 1,239,150 | 33,450 | 26,950 | 248,250 | 83,950 | 96,250 | 462,200 | 3,855,900 | 39,100 |
| 50 | statistics | 2,083,550 | 10,150 | 129,500 | 1,060,600 | 37,000 | 25,100 | 190,850 | 115,100 | 86,900 | 430,600 | 3,768,500 | 46,400 |
| 50 | textwrap | 2,040,650 | 10,000 | 123,300 | 1,036,550 | 20,950 | 12,600 | 198,550 | 37,550 | 63,700 | 317,700 | 3,591,950 | 31,500 |
| 50 | colorsys | 2,096,350 | 10,200 | 123,450 | 1,043,400 | 14,200 | 11,400 | 37,850 | 19,850 | 22,100 | 95,000 | 3,441,700 | 15,600 |
| 3 | difflib | 2,084,900 | 10,350 | 133,550 | 1,315,900 | 32,450 | 26,850 | 249,450 | 86,200 | 107,300 | 470,950 | 4,023,700 | 40,600 |
| 3 | statistics | 2,086,100 | 10,500 | 133,250 | 1,022,900 | 37,550 | 25,050 | 185,450 | 116,400 | 80,650 | 424,550 | 3,730,650 | 36,600 |
| 3 | textwrap | 2,057,800 | 10,100 | 123,750 | 1,033,600 | 21,050 | 13,000 | 201,300 | 37,950 | 64,650 | 320,350 | 3,618,400 | 29,550 |
| 3 | colorsys | 2,078,750 | 10,000 | 118,000 | 1,013,900 | 14,350 | 11,150 | 35,700 | 18,800 | 19,700 | 87,950 | 3,354,900 | 10,900 |

## Reproduction

Use unchanged `w_*.py` scripts from the brief's scratchpad and the
precompiled PGO fork. Set `PYTHONPATH=src` and `PYTHON_JIT=0`. Build the
adapter using the PGO fork, then train a separate pack per workload at
REPS=50. Reuse those packs at REPS=3.

~~~powershell
$env:PYTHONPATH = 'src'
$env:PYTHON_JIT = '0'
$env:REPS = '50'
$pgo = '../cpython-rp-pgo/PCbuild/amd64/python.exe'
$stock = 'C:/Python314/python.exe'
$script = '.cache/k/w_difflib.py'
$pack = '.cache/k/packs/difflib'
& $pgo tools/build_ir_fork_entry.py
& $pgo tools/launch_typed_cache.py train $script difflib $pack
& $pgo tools/launch_typed_cache.py warm $script difflib $pack
& $pgo -X importtime tools/launch_typed_cache.py warm $script difflib $pack
& $pgo tools/launch_typed_cache.py plain $script difflib
& $stock tools/launch_typed_cache.py plain $script difflib
~~~

The final profile and acceptance runs used logical CPU 14. The workspace
lock was acquired separately for the import profile and each cohort from
22:43:34 to 22:44:11 UTC on 2026-11-19. The coordination log records each
acquisition and release. The process check before the cohorts found no
compiler or pytest process. Individual process accounts and import
traces are in `.cache/k/cohort-*.json` and
`.cache/k/importtime-difflib-*.txt` in this worktree.

## Verification

- PGO fork. 104 passed in each file order across the typed tier, entry
  toll, loop entry, and native cache suites.
- Stock CPython. 80 passed and 24 fork-only skips across the same files.
- PGO native cache alone. Seven passed. The trained-cache regression
  verifies cross-process type changes, damage and stale fingerprints,
  unchanged output on fallback, replacement with a reader, and zero
  first-use loads for a target that is imported and left idle.
- Broad stock suite. Four below-normal shards collected 6,273 tests.
  The run recorded 6,163 passes, 73 failures, 32 skips, and five expected
  failures. All 73 failing IDs matched the Worker J baseline. Logs and
  the comparison are in the worktree's `.cache/k/stock-full` directory.

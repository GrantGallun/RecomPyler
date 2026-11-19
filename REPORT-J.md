# Worker J trained typed cache

The branch is `codex/warm-cache`, based on `cceb29b1`. The commit titled
“Train typed native caches from live feedback” contains the implementation,
regressions, and this report.

## Training and warm delivery

The launcher’s train mode runs the workload with CPython monitoring for
function starts, generator starts and resumes, and backward jumps. Eight
hits at an entry qualify it for inspection. Compilation reads the live
adaptive bytecode after monitoring stops. A candidate needs a specialization
used by its native region, or the guarded direct ratio leaf. Cold starts,
unobserved loops and generator resumes, and entries without relevant
feedback stay in the interpreter. The compiler emits selected entries into a
fresh private object directory, then publishes each module index and payload
by atomic replacement.

Warm mode accepts packs stamped by training. It installs a target’s entries
after its ordinary file loader executes the module, or directly for a module
already imported. Untouched target names incur no pack I/O or compiler
imports. The loader reads each pack into a snapshot so a Windows process
can retain its registered entries while a new training run replaces the
file. Payload validation, relocation, executable mapping and binding
imports happen on first use. The offline prepare mode and explicit
legacy loader APIs remain available.

The cross-process regression trains float arithmetic, then checks results
and exact types for floats, Decimal inputs, strings, and rebound integer
globals. It also checks the original mixed-type TypeError. Warm delivery
exposed a lowering bug where two integers could be promoted to double
before arithmetic and returned as a float. Arithmetic now requires an
actual float operand where the result depends on that type. Narrowed
container elements, float locals and inlined arguments verify exact
floats before storing the narrowed value. A separate fork regression
checks that integer list and tuple elements keep their integer result.
The cache suite also covers cold packs, unused targets, generator resume
selection, replacement with a registered reader, and retraining to an
empty pack.

## Reproduction

Use the PGO fork at cpython-rp-pgo/PCbuild/amd64/python.exe from the shared
workspace and stock CPython at C:/Python314/python.exe. Set PYTHONPATH to
this worktree’s src and PYTHON_JIT=0. The PGO stdlib already had bytecode
caches. The original w_*.py fixtures were copied into .cache/j and were
used unchanged.

~~~powershell
$env:PYTHONPATH = 'src'
$env:PYTHON_JIT = '0'
$env:REPS = '50'
$pgo = '../cpython-rp-pgo/PCbuild/amd64/python.exe'
$stock = 'C:/Python314/python.exe'
$workload = '.cache/j/w_colorsys.py'
$pack = '.cache/j/trained/colorsys'
& $pgo tools/launch_typed_cache.py train $workload colorsys $pack
& $pgo tools/launch_typed_cache.py warm $workload colorsys $pack
& $pgo tools/launch_typed_cache.py plain $workload colorsys
& $stock tools/launch_typed_cache.py plain $workload colorsys
~~~

Use the same REPS=50 packs for the REPS=3 runs. Training published five
code objects for difflib, four for statistics, two for textwrap and one
for colorsys.

## Whole-process timings

Times are in milliseconds. Each workload and repetition count uses ten
trials of three fresh processes, rotating the six permutations of stock,
plain PGO and trained warm PGO. Children ran on logical CPU 14. All 30
stdout outputs matched exactly in each cohort. All warm samples linked at
least one entry, with zero rejected images. The timing lock was held once
per cohort from 21:25:43 through 21:26:21 UTC in the shared
COORD/messages.log. The process check at the start found the job service
and zero pytest processes.

| Reps | Workload | Stock | PGO | Warm | Paired warm minus stock | Paired warm minus PGO |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | 69.10 | 61.88 | 69.94 | +0.90 | +8.18 |
| 50 | statistics | 457.50 | 465.25 | 402.37 | -55.46 | -63.11 |
| 50 | textwrap | 130.04 | 129.07 | 136.62 | +6.10 | +7.79 |
| 50 | colorsys | 320.01 | 313.16 | 307.32 | -12.75 | -6.91 |
| 3 | difflib | 62.39 | 55.52 | 64.13 | +1.63 | +8.68 |
| 3 | statistics | 86.72 | 80.47 | 84.20 | -2.71 | +3.84 |
| 3 | textwrap | 60.93 | 59.03 | 66.92 | +6.14 | +8.25 |
| 3 | colorsys | 71.71 | 69.63 | 75.92 | +3.92 | +6.05 |

| Reps | Workload | Mode | Startup | Imports | Registration | First-use loads | Run | Exit |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | stock | 43.18 | 0.16 | 0.00 | 0.00 | 21.81 | 3.87 |
| 50 | difflib | fork | 41.22 | 0.16 | 0.00 | 0.00 | 16.90 | 3.77 |
| 50 | difflib | warm | 41.26 | 3.69 | 2.64 | 2.09 | 16.17 | 4.15 |
| 50 | statistics | stock | 44.64 | 0.16 | 0.00 | 0.00 | 407.63 | 5.05 |
| 50 | statistics | fork | 42.42 | 0.17 | 0.00 | 0.00 | 417.16 | 5.27 |
| 50 | statistics | warm | 42.63 | 3.61 | 2.57 | 1.94 | 345.87 | 5.47 |
| 50 | textwrap | stock | 43.89 | 0.16 | 0.00 | 0.00 | 81.90 | 4.13 |
| 50 | textwrap | fork | 41.62 | 0.17 | 0.00 | 0.00 | 83.04 | 3.96 |
| 50 | textwrap | warm | 41.78 | 3.72 | 2.52 | 1.87 | 81.79 | 4.46 |
| 50 | colorsys | stock | 44.46 | 0.16 | 0.00 | 0.00 | 270.11 | 5.09 |
| 50 | colorsys | fork | 42.14 | 0.17 | 0.00 | 0.00 | 265.76 | 5.03 |
| 50 | colorsys | warm | 42.41 | 3.67 | 2.50 | 1.26 | 251.55 | 5.49 |
| 3 | difflib | stock | 43.19 | 0.16 | 0.00 | 0.00 | 15.09 | 3.81 |
| 3 | difflib | fork | 41.47 | 0.16 | 0.00 | 0.00 | 10.16 | 3.72 |
| 3 | difflib | warm | 41.17 | 3.64 | 2.60 | 2.11 | 10.09 | 4.14 |
| 3 | statistics | stock | 43.37 | 0.16 | 0.00 | 0.00 | 39.17 | 4.08 |
| 3 | statistics | fork | 41.67 | 0.16 | 0.00 | 0.00 | 34.55 | 4.08 |
| 3 | statistics | warm | 41.53 | 3.59 | 2.57 | 1.94 | 30.10 | 4.27 |
| 3 | textwrap | stock | 43.17 | 0.16 | 0.00 | 0.00 | 13.76 | 3.71 |
| 3 | textwrap | fork | 41.29 | 0.16 | 0.00 | 0.00 | 13.76 | 3.75 |
| 3 | textwrap | warm | 40.94 | 3.68 | 2.53 | 1.83 | 13.69 | 4.19 |
| 3 | colorsys | stock | 43.57 | 0.16 | 0.00 | 0.00 | 23.66 | 4.09 |
| 3 | colorsys | fork | 41.56 | 0.16 | 0.00 | 0.00 | 23.48 | 4.19 |
| 3 | colorsys | warm | 41.28 | 3.66 | 2.44 | 1.26 | 22.49 | 4.55 |

| Workload | Registered code objects | Entered code objects | Loaded entries |
| --- | ---: | ---: | ---: |
| difflib | 5 | 5 | 6 |
| statistics | 4 | 4 | 6 |
| textwrap | 2 | 2 | 2 |
| colorsys | 1 | 1 | 1 |

Startup is the parent’s subprocess start through the launcher’s first
timestamp. Imports include the launcher and any deferred loader import.
The registration column includes insertion of the import finder, pack
validation, scanning and fork registrations. The run column includes
the workload’s own imports and script work, with first-use loads excluded
per sample. Exit includes closing registrations, writing the account
and interpreter shutdown. Phase medians are computed independently.
Per-process accounts and the timing driver are in .cache/j. The plain
and warm launchers both preserve target import order.

## Loader cost and remaining gaps

Three alternating difflib pairs at REPS=3 under -X importtime compared
the cceb29b1 launcher and cold pack against this launcher and a trained
pack. The median cumulative typed_loader import fell from 5.75 to 3.62 ms.
Binding imports cost about 1.10 ms at first use. The median total of
loader import, registration, and first-use load fell from 10.15 to
8.41 ms. The comparison saw 30 to 5 registered code objects and 12 to 6
loaded images. The report’s JSON account kept its format and dropped the
general-purpose json import, which had cost about 2.7 ms in the original
launcher. Both warm loader traces were compiler-free. The development
comparison overlapped two below-normal typed tests on CPUs 0–13.

At 50 repetitions, statistics and colorsys beat stock. The colorsys
script phase fell from 265.76 ms plain PGO to 251.55 ms warm, after
excluding 1.26 ms spent loading the image. In a separate non-timed
inspection, trained rgb_to_hsv bytecode contained float subtract and
compare opcodes. The optimized IR had seven fsub instructions versus
three cold, and two calls to numeric subtract, true divide or rich
comparison APIs versus fourteen cold. The IR and bytecode are in
.cache/j/colorsys-*-1-None.ll and .cache/j/colorsys-*-bytecode.txt.

Difflib’s 50-repetition run phase was 5.64 ms faster than stock, with
about 8 ms of warm import, registration and first-use costs. That left
warm 0.90 ms slower in the paired wall median. Textwrap’s run phase
was within 0.11 ms of stock, so its fixed costs remained visible at
both lengths. At three repetitions, statistics beat stock by 2.71 ms
while plain PGO remained faster. Colorsys saved about 1 ms of run time
over plain PGO at that length, leaving the fixed loader costs larger
than the gain. The all-four stock target remains open at both lengths.

Training covers named modules reached in the launcher process. Code
defined in the entry script and work performed in separately spawned
interpreters require their own cache delivery support. Import-time calls run before registration. Warm import
enrollment covers ordinary source and bytecode file loaders plus
modules already present in sys.modules. A custom finder that loads a
target ahead of PathFinder retains normal interpreted execution.

## Verification

- PGO fork, typed tier, entry toll, loop entries and native cache, forward
  and reverse file order. 104 passed in each order.
- Stock CPython, same typed and cache gate. 80 passed and 24 fork-only
  skips.
- PGO native cache file in isolation. Seven passed.
- Broad stock suite, 6,273 collected tests in four below-normal shards.
  6,163 passed, 73 failed, 32 skipped and five xfailed. All 73 failure
  IDs also occurred in the earlier stock run by Worker H. The sharded
  result had ten fewer failed IDs than that serial run. The shard logs
  and failure-ID comparison are in .cache/j/stock-full.

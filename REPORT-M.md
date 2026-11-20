# Worker M textwrap performance

The optimization is in bc7855b2 (Specialize guarded list operations in typed loops).
It is based on e5e97ac9, Worker L's warm-cache implementation. The workload is
the unchanged w_textwrap.py from the brief, which fills 3,000 seeded random
words at width 40. The acceptance results below use fresh trained packs and
the original profiled CPython core DLL.

## Where the time went

Worker L measured 81.65 ms stock, 80.92 ms plain PGO, and 80.71 ms warm for
the REPS=50 workload phase. The baseline M function profile, measured
after 12 untimed fills, put 72.65 ms inside the 50 plain-PGO calls and
72.10 ms inside the warm calls. The whole workload phase also includes
imports, input generation, and script output.

| Baseline profile, 50 fills | Plain PGO (ms) | Warm (ms) |
| --- | ---: | ---: |
| Module fill, inclusive | 72.647 | 72.102 |
| TextWrapper initialization | 0.025 | 0.026 |
| _split, including re.Pattern.split | 48.563 | 47.526 |
| _munge_whitespace, including expandtabs and translate | 0.791 | 0.790 |
| _wrap_chunks, including list and string methods | 22.843 | 23.529 |

These are medians of three fresh processes per mode, with passive timers
around the original function objects. _fix_sentence_endings and
_handle_long_word had zero calls on this input. The remaining time in
the nested wrappers includes function dispatch, their own Python work,
and the final newline join.

A separate plain-PGO cProfile pass measured 44 ms in the regex split and
5 ms of _split self time. It counted 395,300 len calls, 296,100 pop calls,
321,900 append calls, 51,600 strip calls, and 25,850 join calls. Instrumentation
expanded the profile to 223 ms, so the reported 105 ms _wrap_chunks self
time and 4 ms each for str.join and str.strip are profile costs and cannot
be added to the passive timings.

The final function profile put 74.002 ms inside the plain fills and
64.798 ms inside the warm fills, with _wrap_chunks falling from
23.465 to 15.735 ms. The _split medians were 49.335 and 47.812 ms.
Its lowering was unchanged and those figures include run-to-run regex
variation. The isolated C probes on the same inputs measured 44.641 ms
for 50 regex splits, 0.383 ms for expandtabs, 0.390 ms for translate, and
0.130 ms for the final newline join. This leaves roughly five milliseconds
in the plain _split wrapper and list filter combined, at the precision
of separate cohorts. The larger set of per-line joins remains in
_wrap_chunks's inclusive time.

| Baseline Python self time after subtracting bracketed child methods | Plain PGO (ms) | Warm (ms) |
| --- | ---: | ---: |
| Module fill | 0.052 | 0.054 |
| TextWrapper.fill, including final newline join | 0.281 | 0.282 |
| TextWrapper.wrap | 0.035 | 0.034 |
| _split_chunks | 0.037 | 0.038 |

## Native entry and exit account

Counts below came from recompiling the selected events with debug counters
and checking complete output on the same 50-fill input. They are counts
from an instrumented run. The warm loader's delivery counts measure mapped
images and have a different denominator.

| Version | Function | Native body calls | Exits | Generic frame syncs |
| --- | --- | ---: | --- | ---: |
| Baseline | _split | 50 at loop header 156 | 50 at RETURN_VALUE 198 | 0 |
| Baseline | _wrap_chunks | 50 starts | 32 at subscript 686 and 18 budget exits at 2 | 160 |
| Final | _split | 50 at loop header 156 | 50 at RETURN_VALUE 198 | 0 |
| Final | _wrap_chunks | 50 starts and 26,600 at inner loop header 656 | 21,900 at deletion 1128, 3,900 at join attribute lookup 1426, 850 at pop 778 | 29,950, with zero inside the inner loop |

The baseline _wrap_chunks started executing natively but left before
len(chunks[-1]) with the borrowed len callable already on the stack.
The entry exhausted its no-progress budget after 32 exits. The warmed
CPython disassembly shows TO_BOOL_LIST, CALL_LEN, a descriptor FAST call for
pop, and the fused CALL_LIST_APPEND. The negative subscript remained a
generic BINARY_OP.

The final optimized LLVM and x64 assembly at the backedge entry beginning
at bytecode 656 use an exact-list size and tail-pointer load, direct
length loads behind builtin and exact-type guards, and a capacity-checked
size store that transfers the popped reference. Immutable list descriptors
are looked up once per native entry. The hot append still calls
PyList_Append. The loop polls pending events at the pop boundary, publishes
the frame before running handlers, and resumes at the post-call PC. The
remaining syncs were predominantly generic instance-attribute lookups
outside the loop. A resize or last-item pop goes through the original
interpreter opcode.

## Experiments

The development trials ran three alternating original/modified fresh-process
pairs at REPS=50 with the same input, fork core, and independently stamped
standalone adapters. The table gives workload medians with loader setup
and first use excluded. The last row is an early prototype. Final results
below include the reviewed event, allocation, and ownership guards.

| Hypothesis | Original (ms) | Modified (ms) | Decision |
| --- | ---: | ---: | --- |
| Callback-free generic operations can admit a borrowed stack prefix | 81.397 | 92.625 | Reverted |
| Skipping generic frame sync for list.pop repays generic loop dispatch | 81.112 | 87.722 | Reverted |
| Direct guarded list operations and len repay the backedge and fallback costs | 81.399 | 72.418 | Kept after guards and review |

## Acceptance

Ten trials per cohort, rotating the six orders of stock, plain PGO and
warm PGO. Each trial used three fresh processes and compared raw stdout.
REPS=3 reused the pack trained at REPS=50. Both PGO modes used the same
private PGUpdate console executable and its built-in warm adapter. The
console was restamped in scratch because the adapter fingerprints the
physical compiler sources and frame provider. It loaded the existing
python314.dll from the shared fork's original path and ran its precompiled
standard library with PYTHON_JIT=0 and bytecode writes disabled. The
shared fork working tree and binaries were untouched.

Workload times exclude warm delivery and first use. The difference columns
are within-trial paired medians. Total wall time includes process startup,
workload imports, setup, first use, execution and exit.

Warm textwrap's workload phase was 73.395 ms versus stock's 82.166 ms at
REPS=50. The paired saving was 8.743 ms against stock and 7.743 ms
against plain PGO. The separate function profile attributes most of that
gain to _wrap_chunks. At REPS=3 the paired saving against stock was
2.197 ms. The paired workload difference against plain PGO was 0.044 ms
in warm's favor, below the resolution of this measurement.

All 240 stdout captures matched within their cohorts. Every warm run
loaded images with zero rejections. All eight warm workload and whole
process medians beat stock. Relative to plain PGO, difflib at REPS=3
showed a 0.428 ms workload increase, about 5.2% of its plain run phase.
The other control workload paired medians improved. At REPS=3, startup
and loader costs made the whole warm process slightly slower than plain
PGO for difflib, textwrap and colorsys.

The process table starts at the parent clock before process spawn.
Imports are the launcher's early imports and include the adapter import
in warm mode. Setup includes the import hook, pack validation and
enrollment. First use includes code fingerprinting, payload validation,
binding and executable map work. Run includes the script and its
workload imports with setup and first use removed. Exit includes close,
account output and process shutdown. Loader stage times are medians
in milliseconds. Checksum is part of payload, and the fixed total is
the within-process sum of adapter import, setup and first use.

### Workload and wall time in milliseconds

| Reps | Workload | Stock run | PGO run | Warm run | Warm − stock | Warm − PGO | Stock wall | PGO wall | Warm wall |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | 22.315 | 14.869 | 14.536 | -7.756 | -0.385 | 71.655 | 50.079 | 51.222 |
| 50 | statistics | 412.113 | 413.327 | 342.439 | -68.683 | -70.433 | 463.460 | 450.588 | 380.196 |
| 50 | textwrap | 82.166 | 81.307 | 73.395 | -8.743 | -7.743 | 131.988 | 117.603 | 110.038 |
| 50 | colorsys | 273.443 | 270.417 | 263.507 | -11.727 | -7.042 | 323.991 | 307.309 | 301.261 |
| 3 | difflib | 15.573 | 8.168 | 8.581 | -6.958 | 0.428 | 64.147 | 43.407 | 44.369 |
| 3 | statistics | 40.656 | 32.144 | 28.184 | -12.409 | -4.040 | 89.521 | 69.052 | 65.326 |
| 3 | textwrap | 14.316 | 12.223 | 12.063 | -2.197 | -0.044 | 62.517 | 48.215 | 49.413 |
| 3 | colorsys | 24.568 | 22.079 | 22.272 | -2.296 | -0.355 | 73.421 | 58.419 | 59.276 |

### Process phase account in milliseconds

| Reps | Workload | Mode | Startup | Imports | Setup | First use | Run | Exit |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | stock | 44.666 | 0.155 | 0.001 | 0.000 | 22.315 | 4.364 |
| 50 | difflib | fork | 31.047 | 0.150 | 0.001 | 0.000 | 14.869 | 4.098 |
| 50 | difflib | warm | 31.963 | 0.187 | 0.284 | 0.360 | 14.536 | 4.181 |
| 50 | statistics | stock | 44.930 | 0.153 | 0.001 | 0.000 | 412.113 | 5.216 |
| 50 | statistics | fork | 31.680 | 0.151 | 0.001 | 0.000 | 413.327 | 5.156 |
| 50 | statistics | warm | 31.652 | 0.184 | 0.281 | 0.360 | 342.439 | 5.308 |
| 50 | textwrap | stock | 44.337 | 0.154 | 0.001 | 0.000 | 82.166 | 4.855 |
| 50 | textwrap | fork | 31.463 | 0.150 | 0.001 | 0.000 | 81.307 | 4.804 |
| 50 | textwrap | warm | 31.814 | 0.185 | 0.271 | 0.373 | 73.395 | 4.870 |
| 50 | colorsys | stock | 45.253 | 0.158 | 0.001 | 0.000 | 273.443 | 5.185 |
| 50 | colorsys | fork | 31.649 | 0.153 | 0.001 | 0.000 | 270.417 | 5.215 |
| 50 | colorsys | warm | 31.946 | 0.186 | 0.241 | 0.080 | 263.507 | 5.447 |
| 3 | difflib | stock | 44.104 | 0.154 | 0.001 | 0.000 | 15.573 | 4.227 |
| 3 | difflib | fork | 31.167 | 0.151 | 0.001 | 0.000 | 8.168 | 3.951 |
| 3 | difflib | warm | 31.233 | 0.185 | 0.281 | 0.361 | 8.581 | 4.118 |
| 3 | statistics | stock | 43.726 | 0.156 | 0.001 | 0.000 | 40.656 | 5.075 |
| 3 | statistics | fork | 32.107 | 0.154 | 0.001 | 0.000 | 32.144 | 4.687 |
| 3 | statistics | warm | 31.726 | 0.187 | 0.293 | 0.371 | 28.184 | 5.086 |
| 3 | textwrap | stock | 43.843 | 0.155 | 0.001 | 0.000 | 14.316 | 4.233 |
| 3 | textwrap | fork | 31.215 | 0.151 | 0.001 | 0.000 | 12.223 | 4.344 |
| 3 | textwrap | warm | 32.253 | 0.188 | 0.268 | 0.382 | 12.063 | 4.045 |
| 3 | colorsys | stock | 43.945 | 0.153 | 0.001 | 0.000 | 24.568 | 4.506 |
| 3 | colorsys | fork | 31.431 | 0.153 | 0.001 | 0.000 | 22.079 | 4.410 |
| 3 | colorsys | warm | 31.920 | 0.189 | 0.244 | 0.077 | 22.272 | 4.669 |

### Warm loader stage account in milliseconds

| Reps | Workload | Registered | Loaded | Adapter import | Hook | Pack index | Signature | Enroll | Code | Payload | Checksum | Bind | Map | Fixed total |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | difflib | 5 | 6 | 0.033 | 0.010 | 0.134 | 0.107 | 0.033 | 0.025 | 0.136 | 0.071 | 0.096 | 0.093 | 0.680 |
| 50 | statistics | 4 | 6 | 0.032 | 0.010 | 0.129 | 0.106 | 0.034 | 0.027 | 0.115 | 0.059 | 0.123 | 0.082 | 0.671 |
| 50 | textwrap | 2 | 3 | 0.033 | 0.010 | 0.129 | 0.108 | 0.020 | 0.014 | 0.169 | 0.106 | 0.077 | 0.113 | 0.683 |
| 50 | colorsys | 1 | 1 | 0.033 | 0.010 | 0.113 | 0.105 | 0.013 | 0.008 | 0.018 | 0.011 | 0.029 | 0.021 | 0.355 |
| 3 | difflib | 5 | 6 | 0.032 | 0.010 | 0.132 | 0.105 | 0.031 | 0.025 | 0.137 | 0.071 | 0.097 | 0.089 | 0.675 |
| 3 | statistics | 4 | 6 | 0.033 | 0.010 | 0.135 | 0.108 | 0.035 | 0.027 | 0.112 | 0.059 | 0.127 | 0.085 | 0.694 |
| 3 | textwrap | 2 | 3 | 0.033 | 0.011 | 0.129 | 0.107 | 0.021 | 0.015 | 0.174 | 0.105 | 0.077 | 0.116 | 0.684 |
| 3 | colorsys | 1 | 1 | 0.033 | 0.010 | 0.117 | 0.104 | 0.013 | 0.008 | 0.017 | 0.011 | 0.029 | 0.023 | 0.356 |

## Verification

- Before the code commit, both PGO file orders passed 106 tests, and
  both stock orders passed 81 with 25 fork-only skips. The report commit
  uses the same four gates. The requested file order is entry toll,
  loop entries, native cache, then typed tier. The second order reverses it.
- The new regression fails on the baseline because the loop has no native
  backedge. It covers exact results and mutations, Unicode lengths above
  the small-integer range, subclass dispatch, invalid lengths, and a
  rebound builtin. The older unreachable-backedge regression now takes
  its negative index as an argument, which keeps that subscript generic.
- The 214-case differential compares complete wrap results, exceptions,
  and ordered callbacks against stock across widths, Unicode, whitespace,
  custom subclasses, and nondefault TextWrapper options.
- The pending-call probe queued a callback at the native pop boundary.
  The callback observed the popped item absent from the source and still
  absent from the destination. The interpreter consumed the native result
  and completed the append exactly once.
- The read-only review caught the pending check and the need to keep the
  fused append form and release order. The final lowering includes those
  changes. Allocation failures were reviewed statically.

## Reproduction

The workspace scratch directory .cache/m/ contains the unchanged w_*.py
scripts, final packs, three-pair and acceptance JSON, wrapper and isolated
C profiles, callback traces, gate logs, and the optimized LLVM, object
files, disassembly, and CPython adaptive disassembly. The machine code
was emitted for x86_64-pc-windows-msvc with the compiler's optimization
level 3. The benchmark runner uses logical CPU 14.

The shared timing lock was acquired separately for the 07:02:56 UTC final
profile and each acceptance cohort through 07:03:32 UTC on November 20,
2026. The process check before that interval found no build or pytest
jobs. COORD/messages.log records every start and release, including the
earlier development runs and the separate exact-newline C probe.

The private executable is .cache/m/console/amd64/python.exe. Its PGUpdate
link used profile data for all 244 console functions. The build used a
scratch copy of the fork's tracked source, the original optimized core
import library, and a header from tools/build_ir_fork_entry.py
--builtin-header. The compiler and frame provider stayed in M's worktree.
The private console uses PYTHONHOME pointing to the existing fork,
PYTHONPATH pointing to src, and PATH beginning with the fork bin directory
so its core DLL is loaded from the original path.

Run tools/launch_typed_cache.py train SCRIPT MODULE CACHE with REPS=50
to generate a pack, then use warm SCRIPT MODULE CACHE and plain SCRIPT
MODULE for the fork modes. Use plain with C:/Python314/python.exe for stock.
The scratch timing.py acceptance command runs the full matrix with the
same settings and records per-process accounts.

## Remaining work

Regex splitting and string construction still use CPython's existing C
implementations. General negative indexing, deletion, pop resizes, and
the outer join path still use interpreter or generic paths. The report
covers the four specified workloads. Wider production behavior and
allocation fault injection were outside the measured scope.

# Worker N automatic script cache

Recompyler changes are in `85b42bd9` on `codex/run`. The console entry is in
`a75ef43` on `rp/pgo`.

## Default execution

On the Windows fork, the bare run command observes hot function starts, generator
resumes, and loop backedges in the script and loaded source modules. The launcher
starts a detached, below-normal-priority worker while the script runs. The
worker starts compiling after shutdown publishes the feedback snapshot. It
reconstructs function code and inert bindings without executing application
modules. Cold output and exit status go through the interpreter. Warm runs
select one atomically published generation, check the input and pack stamps,
and enroll applicable entries through the existing native loader. Entry-script
functions enroll as CPython creates them.

The cache key includes the absolute script path, loaded core build identity,
compiler stamp, and adapter build identity. The default uses the current
user's local application-data directory. `--cache-dir` and the existing cache
environment settings can select another local root. An edited source or damaged
pack triggers a fresh training run when the manifest detects the change. The
native loader also checks code identity, bindings, and payload integrity before
linking an entry. Concurrent publishers write distinct generations and replace
the ready manifest only after their pack files are complete.

The stamped Windows console dispatches through `Py_RunMain` with the direct
script arguments. The checkout extension provides the package CLI fallback and
uses CPython's native file runner. Explicit plan and library options and the
stock interpreter keep their existing handlers. The automatic fork path uses
the interpreter's current JIT setting and skips typed delivery if the JIT is
already enabled. It skips implicit cache activity when it detects audit hooks.

## Timing

Each workload cohort used ten alternating fresh-process trials on logical CPU
14, with `PYTHONDONTWRITEBYTECODE` unset and `PYTHON_JIT=0`. The four workload files
were used verbatim at REPS=50 and REPS=3. The warm packs were seeded at REPS=50.
Whole-process time includes process creation, startup, imports, execution, and
exit. Every stdout capture in the tables matched its cohort's stock capture.
The signed columns are medians of within-trial differences. They need not equal
the difference between the individually reported medians. Raw trials, process
lists, and build logs are under `.cache/n/`. Timing acquisitions and releases are
recorded in the shared coordination log.

These are the checkout-extension measurements before the publisher-startup
overlap and final console relink. The background column starts after the
foreground process returns and ends when the harness first observes a ready
manifest. Polling adds up to 25 ms to that column.

| Workload | REPS | Stock ms | Plain fork ms | Train ms | Warm ms | Train − stock ms | Warm − stock ms | After exit ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| difflib | 50 | 56.079 | 48.320 | 57.530 | 52.829 | +0.935 | -3.654 | 6123.2 |
| statistics | 50 | 444.124 | 449.653 | 461.650 | 382.415 | +16.718 | -60.075 | 7407.6 |
| textwrap | 50 | 115.538 | 114.491 | 124.303 | 113.861 | +8.611 | -1.624 | 13478.6 |
| colorsys | 50 | 308.049 | 304.891 | 310.440 | 290.180 | +0.737 | -18.922 | 627.3 |
| difflib | 3 | 49.399 | 41.531 | 50.085 | 47.200 | +0.241 | -2.214 | 6284.5 |
| statistics | 3 | 74.213 | 67.219 | 76.341 | 66.521 | -0.028 | -7.131 | 6020.3 |
| textwrap | 3 | 47.466 | 45.181 | 54.200 | 51.426 | +7.062 | +3.980 | 13514.2 |
| colorsys | 3 | 57.762 | 55.128 | 62.255 | 58.944 | +3.896 | +2.353 | 622.7 |

The controlled overlap experiment used identical stdout and the same console
for three alternating pairs per row. The paired first-run reduction was
1.776 ms for short textwrap and 2.863 ms for long textwrap. These are the
additional three-trial checks of the slowest first-run rows after relinking.
The background worker remained outside the foreground exit times. These
three cold rows preceded the final audit guard, which skips cache activity
only in audited interpreters.

| Workload | REPS | Stock ms | Plain fork ms | Train ms | Train − stock ms | Train − plain fork ms | After exit ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| colorsys | 3 | 57.075 | 55.031 | 60.108 | +3.353 | +5.077 | 622.2 |
| textwrap | 3 | 48.020 | 45.914 | 48.834 | +0.814 | +3.396 | 13431.0 |
| textwrap | 50 | 116.705 | 115.637 | 121.885 | +3.552 | +4.620 | 13606.8 |

The complete warm rerun immediately after the final relink had 2
of eight paired medians at or below stock. The plain-fork cohorts also varied.
A same-core alternating old/new console check measured a −0.172 ms paired
startup difference using twenty pairs with site enabled and differences below
0.002 ms in each of the two twenty-pair checks with site disabled. The additional
warm matrix below ran on the final console after the correctness gates, with
the standard-library cache already in use.

| Workload | REPS | Stock ms | Plain fork ms | Warm ms | Warm − stock ms | Warm − plain fork ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| difflib | 50 | 56.867 | 47.643 | 48.678 | -8.155 | +1.396 |
| statistics | 50 | 443.312 | 449.783 | 378.565 | -64.053 | -69.552 |
| textwrap | 50 | 114.804 | 113.187 | 107.987 | -7.249 | -5.668 |
| colorsys | 50 | 308.387 | 297.952 | 291.546 | -17.465 | -7.837 |
| difflib | 3 | 49.091 | 39.953 | 42.774 | -6.148 | +2.998 |
| statistics | 3 | 74.998 | 66.389 | 63.902 | -11.070 | -2.382 |
| textwrap | 3 | 46.718 | 43.959 | 46.558 | -0.176 | +2.666 |
| colorsys | 3 | 57.383 | 54.414 | 54.965 | -2.627 | +0.450 |

The last matrix had 8 of 8 paired medians at or below stock.
All eight settled rows reached the stock timing target.
The initial and additional measurements remain in the raw cohort files.

The fixed-cost probe imported a module that had a trained pack. The timed
branch enrolled the pack and skipped invoking its hot function. The paired
median over thirty trials was 1.198 ms above the same fork
immediately after relinking, 1.130 ms after the
correctness gates, and 0.955 ms after the same-core
comparison. A separate repeated thirty-pair empty-manifest probe measured 0.894 ms. The native stage probe, collected in five fresh processes per
workload and repeat count before the final audit guard, measured 0.257–0.439 ms
in warm hook setup, pack validation, and enrollment, plus 0.076–0.434 ms to
validate and link images on first use. It observed five loaded functions in
difflib, seven in statistics, six in textwrap, and one in colorsys, counting
imports. The median rejection count was zero in each probe. The whole-process
figures already include delivery and first use.

## Build and verification

The console was profiled with direct, train, and warm executions of all four
workloads. The PGInstrument and PGUpdate builds targeted `PCbuild/python.vcxproj`
with `RPWarmCoreLib` set to the existing optimized import library. The console
stamp matched the checkout extension after installation. Standard-library
bytecode was recompiled with the CPython test-fixture directory excluded.
The before and after SHA-256 for `python314.dll` was
`57DFBBDC8E3621A8F3AB74507868DD808BD34892C58E5BD2A9D5C0F2F388F538`.

- PGO typed suites in the requested file order reported **108 passed**.
- PGO typed suites in reverse file order reported **108 passed**.
- Stock typed suites reported **82 passed, 26 skipped**.
- PGO command and library CLI suites reported **44 passed, 14 subtests passed**.

The complete stock run during development collected 6,287 tests. It recorded
6,160 passed, 44 skipped, five expected failures, and 78 failures. All 73
failure IDs from Worker L's run appeared. The five additional cases passed in
isolated runs on both the exact base `75c694ca` and this branch. Those were the
profile CLI's pure-helper case and the four parameterizations of
`test_selected_class_method_hits_and_late_adapter_change_declines`.

## Remaining coverage

Training uses an available unnamed public monitoring slot. The standard
debugger, coverage, profiler, and optimizer IDs remain free. Applications
that use one of the two unnamed slots directly can observe this reservation.
The package fallback preserves the identity of the interpreter's main module
and resets its namespace for application execution, so application startup
hooks that populated that namespace can observe a difference. Direct
`Py_RunMain` dispatch keeps the interpreter's normal module initialization.

The automatic selection covers source-module functions with sufficient observed
hotness and supported typed entries. Large control-flow graphs and module
compiles beyond the detached timeout can stay interpreted. Publication can
take several seconds after exit. An overlapping invocation can run before the
manifest becomes available. Delivery through nonstandard importers still
depends on the existing native loader's supported loader types.

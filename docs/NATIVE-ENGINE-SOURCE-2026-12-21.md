# Engine85 · Native planning on a worker’s first request

December 21, 2026 · Windows x64 · reference [Source84](NATIVE-SOURCE-2026-12-21.md)

## What changed

The [engine](../tools/native_engine.h) used to delegate a cold request to a child whenever it had no resident image and no directory of saved plans. It now reads the current source, checks its resident slots and disk, and on a miss calls the same [source planner](../tools/native_run.h) as an explicit standalone launch. No syntax or execution logic was added to the worker. The existing option, environment and CPU checks still apply.

The planner reads the source again because disk lookup may have overwritten the buffer. It publishes a protected recipe and checks current source and recipe contents before replacing a resident plan. Only a successful open displaces the least recently used slot. A damaged record can be rebuilt for supported source. Linked plans still require their dependency checks. A valid cached refusal goes directly to fallback. Failure to prove the source still invokes the planning child. A runtime guard failure invokes the fallback child exactly once, with the original inputs. The native image may already be resident when an arithmetic guard fails. The worker reports the request as a child in that case.

## Three different coverage questions

| Measurement | Source84 | Engine85 |
| --- | ---: | ---: |
| First worker request completes without a child, empty cache | 0/159 | 1/159 |
| Third request reuses the resident image | 159/159 | 159/159 |
| Explicit standalone, full package, fresh native completion | 159/159 | 159/159 |
| Standalone, EXE alone, fresh native completion | 1/159 | 1/159 |
| Standalone, EXE alone, populated cache | 159/159 | 159/159 |

The [three requests per application](../.cache/engine85/all_apps.json) agree with the independently checked [standalone routes](../.cache/engine85/routes.json). Only entry_range_plain starts immediately. The other 158 first requests still require a child. The [release verifier](../tools/kernel_lab/verify_native_release.py) and [coverage comparisons](../tools/kernel_lab/native_coverage_loop.py) now recognize both child → native → reused and native → reused → reused. Subsequent measurements must stay reused. The verifier also rejects loss of a previously immediate completion. It still checks every source and output digest. [Negative tests](../tests/test_native_coverage_loop.py) reject an apparent hit without the initial build and interrupted reuse.

## Isolation and validation

[Engine tests](../tests/test_native_engine.py) check live arguments, same-size replacements with unchanged timestamps, process isolation, full resident tables, damaged records and blocked settings. Seven old test cases required a child for source that now runs immediately. [Original assertions](../.cache/engine85/prior-engine.log) failed with native replies. The tests now require the new route and immediate reuse, while a coding declaration still exercises publication and repair by a child. [EXE-only checks](../.cache/engine85/standalone.log) cover 45 requests, plus six packaged fallback and guard controls. The [bare launch checks](../.cache/engine85/empty.log) cover 120 independent programs with changed arguments. [Interoperability](../.cache/engine85/cross.log) confirms the same recipe works in both releases and the adapter, and nine simulated compiler changes each invalidate identity.

The [serial audit](../.cache/engine85/audit.log) matched all 477 outputs, all 168 function records and 114 checks. All [37 opcode cases](../.cache/engine85/opcodes.json) kept reuse. The [280 variants](../.cache/engine85/positive.log), [search checks](../.cache/engine85/oracle.log), [six dependency controls](../.cache/engine85/shadow.log) and [blank lines](../.cache/engine85/lines.log) matched. [Python planner results](../.cache/engine85/payloads.log) were unchanged across all 159 inputs.

The [worker differential](../.cache/engine85/worker_fuzz.log) ran each of 1,416 generated arithmetic, loop and syntax cases in a fresh worker twice. All 2,832 requests matched fresh stock Python on stdout digest, exit code and final error class where present. This check does not compare traceback text. Immediate completion followed by reuse occurred 744 times, a planning child followed by native execution 44 times, and two children 628 times. The latter include 122 failed guards. [Ownership checks](../.cache/engine85/ownership.log) verified that a failed publication with a full table kept the oldest plan, successful publication evicted the expected slot, and plans saved by the CLI during the worker’s lifetime were loaded without any rewrite.

## Worker timing

The [first four orders](../.cache/engine85/worker.log) and [reversed orders](../.cache/engine85/paired.log) used separate empty and populated caches. The first request includes worker creation. All responses were compared against stock Python. System timings varied between series. The [pooled medians](../.cache/engine85/summary.log) below are milliseconds per request across eight orders. Ranges cover six independent programs.

| Request | Source84 | Engine85 |
| --- | ---: | ---: |
| First, empty cache, supported | 37.28–43.32 | 9.01–9.39 |
| Second, same worker | 1.82–2.34 | 0.31–0.52 |
| First, populated cache, supported | 4.27–4.98 | 4.32–4.79 |
| First, overflow | 39.72 | 41.57 |
| First, unsupported | 37.16 | 38.41 |

On [four paired passes over all 159 applications](../.cache/engine85/throughput.log), a single worker per build ran three requests per program. Order alternated between builds and the starting application rotated. All 3,816 replies matched the expected route, status and stdout with no stderr. Worker wall time including startup and shutdown rose from 38.275 to 38.437 seconds, **0.42% slower**. The additional drain was under 0.2 ms total per build. Each candidate pass took longer by 11–80 ms. The one immediate program fell from 41.75 to 6.84 ms on the first request. The other 158 still require a planning child and now also attempt the source reader. This result warrants work on miss costs. The reason to keep the change is the removal of a Python process on supported inputs and a shared implementation for future source coverage.

## Release identity

The [portable ZIP](../.cache/engine85/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `6626309c105e7e73cbc3cb69ce70d9a95320978a9d699b83975bb43b1d218595`. The [integration patch](../.cache/engine85/engine.patch) has SHA-256 `08d774301ae765dc93cb1a3678203c9e019b4aeba3239aeed67b91aa4ee61224`. [Archive checks](../.cache/engine85/verify.log) matched all 2,306 extracted files. [Member comparison](../.cache/engine85/members.log) found no added files. Only tools/native_engine.h changed among the 318 release inputs. Rebuilding the source frame provider changed timestamps and hence the derived compiler stamp. The recipe ABI stayed the same. The [three generated files](../.cache/engine85/refreshed.log) and edited files have backups in previous-adapter.zip and previous.zip under .cache/engine85. Recheck with integrate.py --check and identity.py --shared there.

Both the [staged](../.cache/engine85/stage.log) and [integrated](../.cache/engine85/shared.log) trees passed 1,424 selected launcher and coverage tests and 122 [backend tests](../.cache/engine85/shared-backend.log). The [historical rerun](../.cache/engine85/historical.log) passed 27 of 38 and still fails on the same eleven test IDs. The integrated integrity check counted 28 extra runtime bytecode files from testing and matched every archived file.

## Integrated timing and open costs

[Four further worker orders](../.cache/engine85/integrated.log) measured 43.52–46.96 ms on Source84 and 9.76–10.78 ms on Engine85 for the six supported programs. The overflow and unsupported controls rose from 43.67 to 44.77 ms and 40.91 to 43.47 ms. Cache hits and later requests still have different costs from first misses.

The [standalone comparison](../.cache/engine85/portfolio.log) used explicit native execution, one pair per application and implementation with order rotation. Times below are totals in milliseconds, with background drain reported separately. The ordinary automatic launcher was outside this comparison.

| Implementation | Fresh foreground | Repeat foreground | Drain | Total |
| --- | ---: | ---: | ---: | ---: |
| Stock Python | 15,109.2 | 14,692.9 | 10.9 | 29,813.0 |
| Bundled Python | 15,258.8 | 15,032.6 | 11.3 | 30,302.7 |
| Source84 | 5,853.7 | 1,615.3 | 9.7 | 7,478.6 |
| Engine85 | 5,872.7 | 1,623.6 | 9.8 | 7,506.1 |

The candidate beat stock on 152 fresh and 159 repeat launches, with aggregate foreground speedups of 2.573× and 9.050×. Total time was 0.37% higher than Source84. The worker change does not optimize standalone runs. A single paired sample cannot attribute this difference. The [eight-order recheck](../.cache/engine85/coldcheck.log) included the seven fresh losses and a narrow win. All eight lost to stock on all eight fresh runs and won on all eight repeats. DeltaBlue took 77.41 ms fresh against stock’s 39.68 ms and 88.03 ms over the pair against stock’s 79.26 ms. The other seven won over the pair. The eight-order result makes the single fresh win on variant_windowlen_direct unreliable.

## What to work on next

[Timing markers](../.cache/engine85/phases.log) in a diagnostic copy separated entry, preparation, execution and exit. A [second probe](../.cache/engine85/detail.log) timed calls inside preparation over six orders. Its medians include instrumentation. Times for nested calls overlap. DeltaBlue spent 35.51 ms in the main planning function and 2.88 ms publishing the recipe. Two independent simulations spent 14.66–14.92 ms in the same function. Barnes–Hut spent 12.94 ms there and 6.44 ms publishing. Getting to the Python entry script alone took about 14–15 ms across these probes.

The [planner profile](../.cache/engine85/hot.log) found graph lowering, repeated syntax walks and live-slot analysis on DeltaBlue and the independent simulations. A [scratch experiment](../.cache/live86/trial.py) skips rescheduling predecessors before their first visit. [Eighteen rotating orders](../.cache/live86/trial.log) preserved payload bytes on nine programs. DeltaBlue live-slot analysis fell from 10.87 to 9.84 ms but the overall planning median fell only from 38.72 to 38.28 ms. Overall medians for the two simulations fell by 0.44 and 0.33 ms. Six other programs never entered this analysis. Keep this experiment isolated. Measure redundant syntax and graph analysis between lowering attempts first. Check whether reuse of immutable facts can remove whole passes safely, including failed attempts. Separately measure the cost of rereading source after a worker miss, before changing the source or cache validation rules.

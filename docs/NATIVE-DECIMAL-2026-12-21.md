# Native decimal arithmetic and ordered reductions

December 21, 2026 · Windows x64 · Decimal53 from [Late52c](NATIVE-LATE-CALLEES-2026-12-21.md)

## What changed

[Three fresh workers per program](../.cache/after52/routes.py) confirmed all eight Late52c misses. The [trace and measurements](../.cache/after52/routes.json) place four first refusals at the unsupported-import check. The highest repeat time was for decimal arithmetic. None of the four reached arithmetic lowering through the ordinary unlinked planner.

The [new compiler](../src/recompyler/_native_decimal.py) emits existing slot, branch, helper and return instructions with the [shared frame emitter](../src/recompyler/_stencil_frames.py). The [launcher](../tools/native_run.h) runs those instructions using [private per-request decimal values](../tools/native_decimal.h). The [build](../tools/build_release.py) statically links the x64 libmpdec 4.0.0 sources supplied with the CPython build. The new executable is 6,615,552 bytes, up 99,840 bytes. Building now needs the CPython checkout's externals/mpdecimal-4.0.0 directory, the Windows decimal header and the x64 assembler. The release includes the provider's copyright notice.

* A normal import or a restricted from-import must have the bundled [provider graph](../src/recompyler/_native_link.py). The [native dependency check](../tools/native_dependencies.h) rechecks the application directory on each lookup, including resident hits. A local decimal, _decimal, numbers, collections, keyword, operator or reprlib override prevents reuse. The launcher ABI includes the bundled decimal module, extension and numbers module.
* Decimal construction from signed 64-bit integer literals is exact even at lower precision. Each arithmetic operation rounds independently. The Python context defaults apply unless the driver sets precision or rounding. The native path covers precisions 1 through 256 and eight rounding modes. Any exceptional status beyond Rounded and Inexact discards the complete buffered result and retries Python. No accepted code observes flags, sets traps or changes the exponent limits.
* Parallel assignments snapshot the right sides before any local is overwritten. A loop compares current values on every iteration. The allowed producer is closed over local decimal state, constants and a fixed context. It cannot expose object identity or carry a mutation into the next call. For a positive constant range and an unused generator target, a repeated producer runs once per output field. The ordered fold starts from zero and still adds the value once per element. Multiplication by the count would lose intermediate rounding.
* The existing instruction, slot and output bounds apply. At most 500,000 terms per fold and one million decimal operations per request are admitted. A runtime miss discards pending output and private values. The resident image retains no decimal data. The first request still needs the planner. The isolated repeat test runs a copied executable with no adjacent runtime.

## Whole-process measurements

The [driver](../.cache/decimal53/timing.py) used eight rotated and reversed orders with independent caches. Each pair ran the same script twice. The portable invocations used `run --native`. The [448 process launches](../.cache/decimal53/timing.json) cover fresh and populated caches. Each cell gives fresh / repeat foreground medians in ms.

| Program | Stock | Bundled | Late52c | Decimal53 |
| --- | ---: | ---: | ---: | ---: |
| Square-root iteration | 63.15 / 63.22 | 63.06 / 61.49 | 74.09 / 68.22 | 22.17 / 6.23 |
| Coupled recurrence | 97.08 / 98.74 | 95.19 / 92.00 | 103.19 / 99.54 | 21.01 / 5.87 |
| Repeated quotient | 49.56 / 48.15 | 48.11 / 55.74 | 52.46 / 47.74 | 25.88 / 9.38 |
| Single division | 20.97 / 20.46 | 17.44 / 17.15 | 23.09 / 19.10 | 20.45 / 5.66 |
| Index-dependent terms | 22.01 / 21.24 | 18.77 / 19.18 | 23.39 / 20.74 | 24.61 / 20.63 |
| Integer control | 18.91 / 18.72 | 17.33 / 16.00 | 20.86 / 4.67 | 19.89 / 4.57 |
| Pinned decimal program | 107.81 / 107.64 | 109.18 / 109.42 | 110.04 / 103.65 | 23.06 / 6.04 |

[Paired wins and drain](../.cache/decimal53/verify.log) favored Decimal53 in all eight fresh and repeat comparisons against Late52c on each of the three substantial independent reductions and the pinned program. For the pinned program the two launches including drain fell from 210.35 to 29.63 ms. The earlier release had a median 362 and 393 ms of additional background work after the first two independent programs' fresh launches. Those delays affect sequence totals only. Single division still lost to bundled Python fresh. Index-dependent terms received no new plan and lost six of eight fresh comparisons. The integer control split the repeat wins evenly.

## Worker requests

[Four independent workers](../.cache/decimal53/timing.log) per build and input used five requests each. The first time includes starting the worker. Steady is the median of the last three requests per worker, then the median across workers. All times are ms.

| Program | Late52c first / steady | Decimal53 first / load / steady |
| --- | ---: | ---: |
| Square-root iteration | 83.84 / 76.09 | 36.68 / 3.63 / 0.97 |
| Coupled recurrence | 115.19 / 106.65 | 36.49 / 3.20 / 0.85 |
| Repeated quotient | 67.41 / 60.96 | 40.99 / 6.43 / 3.87 |
| Pinned decimal program | 123.46 / 114.00 | 37.70 / 3.52 / 0.82 |

These four changed from child on every request to child, native, then three reused requests. The CLI [native trace](../.cache/decimal53/native.log) records 101 instructions for the pinned program. [Ordinary execution](../.cache/decimal53/smoke.log) continues to use the hosted path. These results apply to the native option and worker.

## Verification and integration

The first isolated build exposed a collision between libmpdec's private io.h and the standard header. The [final build](../.cache/decimal53/build.log) uses the provider include directory only while compiling that library and copies just its public header for the launcher. [Release ZIP](../.cache/decimal53/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `87e5ca871bbf38ba1acfe8ca7ae540f439e2bf0a27baee78d929639fbd2bcc0a`. [Archive checks](../.cache/decimal53/verify.log) compared 2,285 members byte for byte. The 28 extra files in the tested bundle were bytecode. Preserve the [provider hashes](../.cache/decimal53/provider.json) and [source manifest](../.cache/decimal53/source-state.json).

The [serial release audit](../.cache/decimal53/audit.log) checked the pinned parity-1215 fixtures against Late52c. All 477 outputs, 168 function records and 114 checks matched. [Worker residency](../.cache/decimal53/all_apps.json) rose from 151 to 152 of 159 with no losses. The [37 opcode controls](../.cache/decimal53/opcodes.json) retained reuse. The [54 focused cases](../tests/test_native_decimal.py) include local overrides after publication, rounding, signed zero, exact construction and fallback after earlier output. [68 generated variants](../.cache/decimal53/matrix.json) matched stock on cold and isolated repeat launches.

The [first stage suite](../.cache/decimal53/stage-isolated.log) ran under -I, which activates safe_path. The local linker deliberately declines that environment. All 43 failures were in the two linker suites. Switching to -E -s preserved normal script lookup and [all 159 linker checks passed](../.cache/decimal53/links.log). The [full selected stage suite](../.cache/decimal53/stage.log) passed 868 checks.

The [integration script](../.cache/decimal53/integrate.py) checked all 302 previous inputs, saved [previous files](../.cache/decimal53/previous.zip) and applied only the [verified patch](../.cache/decimal53/decimal.patch) SHA-256 `1a65dc971d0050ac3197cbdea8c688ad34594a5d28a198c34a1c3be925c8b92d`. All 304 candidate inputs and the new test [matched after integration](../.cache/decimal53/applied.log). The [PGO adapter rebuild](../.cache/decimal53/shared-adapter.log) refreshed the compiler stamp. The [stamp check](../.cache/decimal53/stamp.log) verified the ABI and compiler inputs against each build's own frame provider.

The [integrated checkout](../.cache/decimal53/shared.log) passed the same 868 tests. The [post-integration driver](../.cache/decimal53/post.py) checked source hashes, planner decisions, fresh and cached routes, and 224 additional timed launches. [Foreground medians](../.cache/decimal53/post.log) on the pinned script fell from 102.47 to 22.86 ms fresh and from 101.61 to 6.31 ms repeat. The three independent reductions improved on both launches. The varying-term control rose from 22.08 to 23.92 ms fresh and from 19.73 to 19.96 ms repeat. The integer control also rose slightly in this shorter recheck.

## Next measurements

Index-dependent decimal terms need the actual induction variable, with a separate proof for invariants. Check the whole expression for dependencies, keep intermediate rounding in order and measure how often the arithmetic budget forces Python replay. Compare with integer widths for the remaining iterator programs. A decimal precision bound cannot establish exact Python integer semantics. Seven applications still take a child on all three requests, including the iterator pipeline with wide integers and the recursive set search. Continue to distinguish child routing from native completions within a child.

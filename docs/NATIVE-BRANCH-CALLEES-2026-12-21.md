# Learning a second callee after a branch

December 21, 2026 · Edge51b · Windows x64 · [Entry50b baseline](NATIVE-GENERATOR-CALLEES-2026-12-21.md)

## Why discovery missed

A conditional expression can select a function before a single CALL instruction. Once the first function had a reusable layout, the monitor disabled that offset. A switch after 40 calls lost all 35 later completions even though the cold caller budget was 64. Distinct call offsets and separate generators already worked.

[Training](../src/recompyler/_run_training.py) and [warm restoration](../src/_recompyler_run.py) now share the same local monitoring operations. Under the existing 2,048-byte screening limit, CPython 3.14 bytecode with a forward jump followed by an ordinary CALL can have such a join. This is a scheduling hint. It does not prove a function identity. A newly executed direction of a conditional jump re-enables the current tool's local CALL offsets. Each direction disables itself independently. Loop exhaustion and SEND do not rearm calls. The reset preserves the other event bits and leaves other tools alone. Existing caller limits and ordinary target and operand checks remain in force. A branch unrelated to callable selection can also reset a site.

[Tests](../tests/test_branch_callee_entry.py) cover a generator, module loop, alternating targets, a builtin, an opaque callable, a raised exception and independent monitoring. In 10,000 iterations, the observer saw two selected functions. A second tool's disabled site stayed disabled. The [late-target experiment](../.cache/edge51b/late.log) reproduced all 15 programs with stock, bundled, Entry50b and Edge51b in 180 launches. All five single-offset programs recovered 35 calls per launch on fresh and repeat runs, with no loss on separate offsets.

## Revising the first attempt

The [initial trace](../.cache/edge51/trace.log) exposed one dispatch to a raising function and zero completions. Its synthetic entry falsely qualified for training beside a hot peer. Repeat execution fell from 103 completions to 87. The revised compiler shares the existing insufficient-evidence check with synthetic entry creation for layouts. Zero or one dispatch without a completion supplies no synthetic heat. Actual observed starts and jumps remain in the snapshot. Repeated misses can still qualify. The [follow-up trace](../.cache/edge51b/trace.log) restored all 103 successful calls.

A single trained target may also follow a callable outside the layout table. The first attempt only watched branches for callers with multiple known targets. Edge51b keeps the local branch probe until the known target is reached even when only one target was trained. The [holdouts](../.cache/edge51b/holdouts.log) include 120 launches varying branch order, input, callback type, exception timing, global reassignment and wrappers. All stdout digests matched. The opaque-callback test restored 117 known calls on its first repeat, up from zero.

Two gaps remain. Dispatch through a computed subscript has no changing conditional direction. Both builds completed 80 of 160 calls natively. A separate program first executed 150 calls to just one function. On a repeat with 90 calls to that function and 60 to a previously unseen alternative, both builds restored only the 90 known calls. Warm restoration still retires when its known targets are exhausted. The next step is to measure bounded discovery for newly reached functions without invalidating successful layouts or repeatedly compiling failing targets.

## Process measurements

The [ten independent inputs](../.cache/edge51b/cases.py) include a delayed switch with a range argument, a tuple traversed in descending order, three choices with a list argument and a module loop assigning a function to a variable. [Counters](../.cache/edge51b/cases.log) were collected separately for 120 launches. For the four switching inputs, successful native completions per launch rose from 71 to 164, 28 to 121, 25 to 161 and 88 to 130 respectively. On repeats all four reused the selected layouts. The same 576 total calls are counted separately in each launch mode.

The [timing driver](../.cache/edge51b/timings.py) measured 960 ordinary process launches across eight rotated and reversed orders, with a new cache per sequence of one fresh and two repeat launches. [Results](../.cache/edge51b/timings.log) below use geometric means of program medians in milliseconds. Each repeat sample averages the two populated foreground launches. Each complete sequence includes foreground plus additional drain through process-tree completion for all three launches.

| Four switching programs | Stock | Bundled | Entry50b | Edge51b |
| --- | ---: | ---: | ---: | ---: |
| Fresh foreground | 52.86 | 52.57 | 46.92 | 25.40 |
| Fresh through drain | 52.90 | 52.60 | 46.95 | 25.42 |
| Repeat foreground | 52.90 | 51.21 | 40.38 | 18.77 |
| Complete sequence | 161.03 | 154.26 | 128.81 | 63.51 |

All 32 comparisons with Entry50b favored Edge51b on fresh and repeat foreground time. This group was 1.85× faster fresh and 2.15× on repeat against Entry50b, and 2.82× on repeat against stock. The gains apply to these workloads. They do not measure a general improvement across the 159 applications.

Five controls covering an untaken arm, straight call, alternating targets, cheap functions and unrelated branch measured 25.27 to 24.53 ms fresh and 19.60 to 18.77 ms repeat. The alternating control lost 0.10 ms fresh. The unrelated branch lost 0.27 ms repeat. The computed subscript control measured 35.90 to 35.58 ms fresh and 29.04 to 29.42 ms repeat, with no additional native calls.

## Release evidence

[Portable ZIP](../.cache/edge51b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `d8f1a7c71ac7b99e887b346c399d413e817ec93adf051348dfbe9f8cbc2c950f`. [Build and isolation checks](../.cache/edge51b/build.log), [source state](../.cache/edge51b/source-state.json) and [archive and output verification](../.cache/edge51b/evidence.log) cover the staged inputs, 2,282 archive members, 420 counter launches and 960 timed launches. Additional bytecode files created during tests were outside the ZIP. [265 focused checks](../.cache/edge51b/focused.log) passed.

The [serial verification](../.cache/edge51b/audit.log) against Entry50b used the pinned parity-1215 fixtures. All 477 application outputs and 168 function records matched. All 114 checks passed and [37 opcode cases](../.cache/edge51b/opcodes.json) retained reuse. Worker residency stayed at 151/159. This change applies to hosted execution. It does not eliminate the interpreter from another program.

The [integrator](../.cache/edge51b/integrate.py) checked the Entry50b hashes and [patch](../.cache/edge51b/edge.patch) SHA-256 `7990caeb3142b2f7e26e0b623625f4eda6eed5cc9f676da8894096914d9e1000`, saved the [previous files](../.cache/edge51b/previous.zip) and [verified](../.cache/edge51b/applied.log) all 302 shared release inputs and the new test. The changed Python monitoring files are outside the native adapter digest. The [stamp check](../.cache/edge51b/stamp.log) verified the current shared adapter against the compiler sources and its own frame provider. The package was built in rp-edge51b. No separate adapter rebuild was needed for the shared checkout.

[481 integrated checks](../.cache/edge51b/shared.log) passed. One test that deliberately starts concurrent trainers was excluded for the serial run. [192 portable launches](../.cache/edge51b/post.log) and [192 direct source launches](../.cache/edge51b/sharedtime.log) verified the integrated results including stock and bundled controls. The [source comparison](../.cache/edge51b/sharedtime.py) checked the imported module and adapter locations before invoking `-m recompyler run` with the same bundled Python. It includes source import time. Each row shows median foreground milliseconds from Entry50b to Edge51b.

| Workload | Portable fresh | Portable repeat | Source fresh | Source repeat |
| --- | ---: | ---: | ---: | ---: |
| Delayed | 44.51 → 24.93 | 41.84 → 18.56 | 161.62 → 125.04 | 53.73 → 27.83 |
| Descending tuple | 38.76 → 25.80 | 30.83 → 18.06 | 144.38 → 121.56 | 48.32 → 26.30 |
| Three functions | 65.66 → 25.26 | 55.75 → 19.85 | 164.72 → 128.49 | 65.96 → 26.24 |
| Module variable | 43.35 → 26.43 | 33.54 → 19.53 | 141.93 → 126.38 | 47.21 → 26.28 |

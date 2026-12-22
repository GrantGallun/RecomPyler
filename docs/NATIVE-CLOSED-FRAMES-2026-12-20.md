# Join41 · closed frame integration

December 20, 2026. This comparison starts at [WideProof](NATIVE-WIDE-DIVISION-2026-12-20.md), SHA-256 `95a722d3c3b90c529ff94ec43515b1cc5be0c89c87711e49072241e9d38823aa`. The [integrated release](../.cache/join41/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `8c1bb8e2c0317cde53d5444bd2b6955362a27dbbe018d7ee66d53190ebcf9578`. All 291 packaged sources matched the extraction and checkout at build. Keep the [manifest](../.cache/join41/source-state.json) with the package. These local snapshots include uncommitted changes beyond historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602`.

## Integration review

The [frozen patch](../.cache/join41/coverage41.patch) from the independent coverage workspace has SHA-256 `5bef5980926558a96b7d9cec424e3a800c5ef75d0a21e2c9c2eca90d2cee89d4`. The two input files matched their base hashes and the other six paths were absent. The patch passed `git apply --check` and all [eight normalized output hashes](../.cache/join41/integration.log) matched the producer manifest before review edits. The [original report](COVERAGE41.md) and [samples](coverage41-evidence.json) describe private builds. The measurements below use the corrected shared checkout.

The [launcher](../tools/_native_run.py) tries the closed path after existing direct frame plans. The [frame compiler](../src/recompyler/_stencil_frames.py) retains the instruction budget, exception table, native arithmetic, loop and suspension machinery. A [closed-frame extension](../src/recompyler/_native_closed_frames.py) models exact declarations and private values during lowering. It binds positional arguments, defaults and variadics, tracks local and free cells, and handles restricted exception, class, pattern, template and suspension operations. A failed proof declines the plan. The [ABI inputs](../tools/build_release.py) include the new module.

[Six regression checks](../.cache/join41/red2.log) failed before integration fixes. A slot overwritten while a saved dictionary or tuple still referenced it changed 8 to 15, 8 to 10 and 17 to 19. Reads of mutable scalar slots now emit a copy before a captured value can outlive its load. A fourth program returned zero locals instead of one. At a loop exit the compiler restores the bindings from before the loop. Python can still expose a name first assigned inside the loop. Decline function-local snapshots after loop entry. Two more checks exposed a finalizer in a conditional class body and an async finalizer. The declaration scan now checks special methods throughout the tree. The [regressions](../tests/test_coverage41.py) remain with the suite.

## Resident worker

The [integrated runner](../tools/kernel_lab/coverage41.py) verifies the pinned stock CPython 3.14.4 fragments, records the executed opcodes by scope, checks the installed planner's dispatch and checks stock output on each request. It alternated the two releases across six rounds with fresh workers and caches. All [1,344 responses](../.cache/join41/coverage41.json) matched stock. Each of the 16 programs went from child on every request to child, native, then five reused requests. All 41 target instructions had execution and planner witnesses on these examples. This establishes example coverage. The drivers provide controlled inputs and do not demonstrate general support for their parent libraries.

Median first request across cases was 45.365 ms on WideProof and 45.049 ms on Join41. Seven case medians improved with 46 wins out of 96 paired rounds. Median repeat fell from 33.607 ms to 0.325 ms. Join41 won all 96 paired repeat comparisons. The median paired ratio was 102.85×. Most of this gain is avoided child startup. Several private expressions reduce to constants. A reused worker request excludes process startup and is a different measurement from launching an application.

## Correctness and executable reuse

All [334 targeted checks](../.cache/join41/focus.log) passed, including the six integration regressions, as did the [19 width and CLI checks](../.cache/join41/width.log). The [independent controls](../.cache/join41/controls.log) matched 33 worker requests against stock. Five inputs reached native reuse, including a captured pre-loop dictionary, argument forwarding and a redefined closure cell. Six retained child execution, including the empty-loop snapshot, observable cleanup, exception suppression and a result outside signed 64-bit range.

The [serial audit](../.cache/join41/audit.log) matched 477 application outputs and 168 function records, with 114 checks passed. Worker residency stayed at 151 of 159. The [37 opcode controls](../.cache/join41/opcodes.json) and [19 prior real workloads](../.cache/join41/prior.json) retained reuse. The new 16 programs are a separate set.

A [separate check](../.cache/join41/bare.py) alternated both releases on one isolated cache per case. Each WideProof run used a hosted route. Join41 produced a native recipe on the first request. A copy of the executable in a folder without a bundled runtime then returned matching stdout for all 16 programs. Switching back to WideProof and repeating the check preserved both versions' routes. All [32 executable-only launches](../.cache/join41/bare.log) reported native-run. This requires a prepared cache. Compilation itself still depends on Python.

## Full process launches

[Ordinary launches](../.cache/join41/direct.py) used the executable with a script path and no switches. Each case ran on stock CPython 3.14.4, the bundled Python executable, WideProof and Join41, rotating order over four fresh cache roots per release. Each round includes one cold process and two repeats. Each repeat launches a new process. The harness checks all stdout hashes, successful exits and empty stderr before collecting diagnostics in a separate root. It waits for the process tree to drain between launches. The user's WSL workload remained active.

For the 16 new examples, the geometric mean of per-case median ratios against WideProof was 1.010× cold and 0.995× on repeat. Repeat ratios against stock and bundled Python were 0.974× and 0.903×. This is ordinary-launch parity with the previous release. Five programs still spent 227–315 ms in background training after the first process exited. [Raw timings](../.cache/join41/direct.json) retain that drain separately. Four additional arithmetic controls checked previously compiled code. They measured 1.039× cold and 1.082× repeat vs WideProof. Treat that difference cautiously given four rounds, changing background load and unchanged arithmetic sources.

Both builds completed all 1,400 wide loop entries on the rolling average, remainder and paired reduction. The bounded indexed control retained its fallback. Thus the width regression checks and previous behavior survived integration.

The [native launch comparison](../.cache/join41/native.py) used `recompyler.exe run --native script.py` and the same four-way process methodology. All 16 repeat medians improved. The geometric mean of median ratios on repeat measured 3.776× vs WideProof, 3.386× vs stock and 3.160× vs bundled Python. First launches measured 1.078× vs WideProof with nine wins, 0.793× vs stock and 0.726× vs bundled Python. For five programs WideProof still needed 198–269 ms of child drain on first use. Join41 removed that training work in native mode. The [native samples](../.cache/join41/native.json) and ordinary samples matched across 768 and 960 timed launches respectively.

Native launch medians in ms follow. Each repeat entry takes the mean of two repeats per fresh root and the median across roots. The [ordinary comparison](../.cache/join41/direct.log) is separate.

| Program | Fresh stock | Bundled | WideProof | Join41 | Repeat stock | Bundled | WideProof | Join41 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| templates | 18.00 | 15.07 | 20.89 | 23.39 | 16.54 | 15.58 | 21.18 | 4.99 |
| group | 20.10 | 20.28 | 32.22 | 22.24 | 18.54 | 17.39 | 21.00 | 5.20 |
| tk_root | 18.69 | 13.99 | 20.64 | 24.79 | 17.13 | 14.82 | 18.07 | 5.22 |
| lazy_annotation | 16.85 | 16.22 | 23.57 | 23.17 | 16.95 | 14.32 | 20.96 | 5.15 |
| class_cell | 17.09 | 15.17 | 25.58 | 23.09 | 16.72 | 14.43 | 20.31 | 5.08 |
| future_annotation | 19.69 | 18.16 | 22.21 | 27.81 | 18.85 | 17.91 | 19.99 | 6.89 |
| teardown | 17.93 | 17.41 | 23.17 | 24.21 | 16.70 | 18.69 | 19.06 | 5.39 |
| task_done | 18.72 | 17.62 | 22.35 | 24.58 | 17.59 | 16.83 | 19.58 | 5.22 |
| deleted_cell | 20.43 | 17.38 | 36.18 | 23.21 | 20.76 | 19.45 | 20.18 | 5.28 |
| async_collect | 22.91 | 27.07 | 28.90 | 22.75 | 19.59 | 18.60 | 20.17 | 5.01 |
| delegate | 18.06 | 15.95 | 36.73 | 22.96 | 17.60 | 15.45 | 21.65 | 5.20 |
| record_match | 16.91 | 16.93 | 20.73 | 22.32 | 16.19 | 15.18 | 17.46 | 4.88 |
| triple_match | 16.57 | 13.88 | 22.44 | 22.10 | 15.70 | 13.57 | 19.67 | 4.97 |
| subelement | 16.28 | 13.84 | 19.68 | 22.53 | 15.61 | 13.60 | 16.24 | 4.76 |
| call | 23.03 | 20.92 | 33.38 | 22.47 | 22.51 | 26.69 | 23.04 | 5.03 |
| topmost | 17.41 | 16.07 | 23.92 | 23.39 | 16.33 | 14.59 | 17.07 | 5.26 |

## Remaining work

Keep the default launch policy unchanged pending broader evidence about useful native work, including short misses, repeated fallback, dependencies and late promotion. The independent whole51-lab track owns its private whole-script planner changes. Check the handoff for a frozen patch before touching that scope. The next disjoint typed experiment is the [indexed remainder trial](NATIVE-WIDE-DIVISION-2026-12-20.md) with no wide local. Preserve fast compact reads and sequence ownership, then measure changed operands, warm caches and foreground vs background costs.

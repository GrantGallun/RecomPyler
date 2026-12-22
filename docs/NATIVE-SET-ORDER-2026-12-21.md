# Exact set order in private loops

December 21, 2026 · Windows x64 · Proof59 from [Sets58](NATIVE-INTEGER-SETS-2026-12-21.md)

## Problem and evidence

[Sets58 controls](../.cache/sets58/fallback.log) showed a 2.29 ms cold regression on a short order-sensitive loop. Replacing the set with a mask loses collision history. The same members can be visited in different orders after different insertion sequences. The earlier solver only allowed order-independent sums.

[Fresh planner traces](../.cache/proof59/runprobe.log) showed an extra import of the frame compiler for a failed source proof. [Repeating those probes](../.cache/proof59/after.log) after moving the shared `require` and `Decline` definitions to [tree utilities](../src/recompyler/_native_tree.py) removed this import for simple proofs. The [launcher planner](../tools/_native_run.py) also uses its existing scan to skip impossible module shapes. A script with a system import dropped from 1.32 to 0.31 ms median in five fresh planning calls. Displaying a set dropped from 4.11 to 3.52 ms. The newly accepted short ordered loop went from 4.59 to 5.11 ms in planning. These timings exclude launch.

## Proof and lowering

The [set pass](../src/recompyler/_native_sets.py) still validates the complete closed program, including calls, scalar outputs and absence of mutation. It retains the mask loop for independent integer sums. For another loop body it follows the original iterator through single assignments and positional arguments. The origin index is built only on demand. Scope and spelling identify each binding. A second write, second call supplying the same parameter, cycle or unknown origin fails the proof.

A nonempty set or frozenset built from a literal list, tuple or range of at most 63 exact integers in 0 through 62 can supply its iteration sequence. The planner reconstructs the same container with the same input kind and insertion history on the target runtime. It leaves the loop body for native execution. No application function is invoked to obtain the order. Set literals, computed members, arbitrary iterables and algebra results have no order proof. Existing paths remain available to them.

The [initial prototype](../.cache/proof59/trace.log) put the sequence at each loop site. All four larger inputs hit an unsupported constant inside a loop. The [second trace](../.cache/proof59/trace2.log) confirms all four now compile. The pass shares a read-only sequence per distinct order within the function and materializes it at entry. The [release builder](../tools/build_release.py) includes the bundled Python DLL in the recipe identity so a different runtime cannot inherit these orders. [Identity checks](../.cache/proof59/identity.log) verified the embedded tag and a synthetic target change.

## Verification and integration

The [isolated suite](../.cache/proof59/stage.log) and [integrated suite](../.cache/proof59/shared.log) each passed 1,256 selected tests. The [new tests](../tests/test_native_set_order.py) check collision history, duplicate members, shadowing, repeated loops, ambiguous calls, mutation and lightweight imports. All [144 independent programs](../.cache/proof59/matrix.json) matched stock on fresh launch and again with the executable alone. The [generator](../.cache/proof59/cases.py) combines 112 repeated scans and 32 nested scans. The first prototype's smoke probe hit a Windows sharing error when disposing a cache during background training. The process measurements below wait for descendants before releasing each cache.

The [serial release audit](../.cache/proof59/audit.log) used parity-1215/fixtures and matched 477 outputs and 168 function records. All 114 checks passed. All [37 opcode controls](../.cache/proof59/opcodes.json) retained reuse. [Routes](../.cache/proof59/all_apps.json) are unchanged from Sets58. Barnes–Hut, DeltaBlue, Meteor, Richards, SciMark FFT and Widgets still use child processes.

The [portable release](../.cache/proof59/final/recompyler-0.2.0-win-amd64.zip) SHA-256 is `e844a778d0b5a1205ecb42eaa734ff8d8bc657c2b17ea2966c916f7d28e0f5da`. The [manifest](../.cache/proof59/source-state.json) covers 300 packaged sources and eight launcher inputs. [Extraction verification](../.cache/proof59/verify.log) matched 2,291 archive members. [Patch](../.cache/proof59/proof.patch) SHA-256 `904fab1bdd4f74ecb5b8d1c2635de090f332b596cb6a31a664d990159ad87515` updated five existing sources and added one test file. [Integration](../.cache/proof59/applied.log) verified all 308 inputs and that test against the isolated stage. The [original sources](../.cache/proof59/previous.zip) remain available. The [shared identity check](../.cache/proof59/shared-identity.log) verified the recipe tag, compiler stamp and three unchanged generated files from Sets58.

## Process comparisons

The [timing driver](../.cache/proof59/timing.py) used [12 independent programs](../.cache/proof59/benchmarks.py), private caches and rotated launch order. The first eight orders also reverse the last four. Each launch pair starts fresh and then uses the same cache. Stock and bundled Python run the file directly. Explicit native timings use `run --native` on both releases. Foreground ends at process exit. Combined time adds the two launches and the separate descendant waits. Tables show geometric means of per-program medians in milliseconds.

Across [768 initial launches](../.cache/proof59/timing.json), the four larger order-sensitive inputs improved from 59.11 to 26.08 ms fresh, 51.66 to 7.37 ms repeat and 212.30 to 33.55 ms combined. They won all 32 pairs in each phase. Four worker trials per release and input recorded five requests each. The four larger workloads and the short ordered loop moved from five child routes to a child request, a native request and three reuses. The three unsupported controls still used child processes. The other four controls already reused.

### Integrated comparison

The [integrated check](../.cache/proof59/post.json) added four orders per program, 384 process launches in total. Each cell shows fresh, repeat and combined times. The [analysis](../.cache/proof59/report.log) checked every launch's output hash against the initial stock response.

| Group | Stock Python | Bundled Python | Sets58 | Proof59 |
| --- | --- | --- | --- | --- |
| Four larger ordered loops | 48.68 / 47.86 / 97.22 | 45.94 / 46.14 / 92.57 | 62.43 / 53.99 / 225.28 | 26.18 / 7.42 / 33.62 |
| Short ordered loop | 15.65 / 14.86 / 31.36 | 15.34 / 12.91 / 28.19 | 24.88 / 19.31 / 43.95 | 23.42 / 5.35 / 28.81 |
| Three unsupported controls | 16.94 / 15.19 / 33.18 | 15.51 / 13.17 / 29.00 | 24.38 / 18.71 / 43.02 | 23.18 / 18.92 / 42.67 |
| Four prior residents | 43.58 / 43.61 / 86.91 | 38.87 / 39.14 / 78.17 | 25.93 / 6.95 / 33.55 | 25.87 / 7.05 / 33.38 |

The four larger loops won 16/16 pairs against Sets58 in each phase. Mean per-program median drain across both launches fell from 135.91 to 0.05 ms. The short ordered loop was slower cold than both Python builds. Another [20 alternating pairs per control](../.cache/proof59/fallback.log) showed that short loop at 24.12 to 21.87 ms cold and 19.81 to 4.53 ms repeat. Combined time improved in 47/60 pairs on the three unsupported examples. Their fresh results were mixed. The dynamic case rose from 24.04 to 24.19 ms.

### Ordinary launches and next target

The [160 ordinary launches](../.cache/proof59/ordinary.json) showed no consistent benefit. The collision example took 56.88 and 58.21 ms against 50.07 and 47.92 ms stock. The alias and descending-range loops spent an additional 285 and 280 ms respectively in background drain. These measurements exclude the explicit native flag.

A [separate diagnostic](../.cache/proof59/hosted.json) used `run --stats` with entry counters on five launches per program. On each of four warm launches, the alias case retired three loop entries after 48 deoptimizations and zero hits. The descending-range case retired two after 32 deoptimizations and zero hits. An integer control completed its warm entry. The collision case continued deferring training. Next trace the exact failing instructions before changing admission or adding hosted iterator support. Preserve late promotion for sites whose later inputs become profitable.

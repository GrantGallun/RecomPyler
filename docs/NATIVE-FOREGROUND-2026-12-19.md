# Foreground monitoring and native list returns

December 19, 2026 · Windows x64 · CPython 3.14.4

Compare the [portable release](../.cache/foreground/final/recompyler-0.2.0-win-amd64.zip) against [entry](NATIVE-ENTRY-2026-12-19.md). The new ZIP has SHA-256 `2c1934f639e534b6d66dca2f7ff58f377538ebd98b54f84f6328ba5b1817bebe`. Keep the two builds in separate directories.

## Shared decisions

The [runner](../src/recompyler/_run_training.py) prepares exit feedback only when a background trainer can use it. Foreground calls still get their cache, live argument probes, call targets, backedge sampling, recipes, counters and cleanup. A second start or resume can stop further sampling at that location if neither the shared bytecode screen nor a possible array operation can use another call. This leaves backedges and local calls active. Background training and eager JIT keep their original thresholds. A forward jump needs no code lookup. A pending structural plan keeps the live retry enabled. An exception during screening keeps sampling active.

The [discovery layer](../src/recompyler/_native_discovery.py) takes a pending plan only when the weak reference identifies the current code. Region selection and subsequent lowering reuse that same bytecode and decoding. The pending set remains bounded at 16. Recheck the current bindings and live values on every retry.

For private children the [shared cache](../src/recompyler/_stencil_cache.py) can serve as the single publication path. An installation must have a serializable staged recipe. Existing script directories can still receive repairs and background runs retain their recipe paths. Both caches publish only after execution.

A Python function can now return a numeric comprehension through the same list helpers as an explicit append loop. [Lowering](../src/recompyler/_stencil_compile.py) requires a direct result, read-only numeric inputs, and a new arithmetic definition immediately before each append. [The graph analysis](../src/recompyler/_stencil_graph.py) shares that arithmetic classification with boxed array results. Resolved jumps must never bypass the definition. A private intermediate [used by several eligible traversals](../src/recompyler/_stencil_analysis.py) can fill a single local array. A producer with a single consumer can remain a stream. Unknown uses, escaping references, exceptions and repeated objects retain Python behavior through rejection or a checked exit.

## Where the time goes

The [isolated measurements](../.cache/foreground/observe.log) used the two packaged interpreters. Each of 12 processes per release ran 21 warmups and 200 timed foreground setup calls. The table uses medians of per-process medians. The separate allocation sample traced one additional setup per process with warm imports. It excludes interpreter startup, application execution and cleanup.

| Measurement | Entry | Foreground |
|---|---:|---:|
| Foreground setup | 54.850 µs | 51.325 µs |
| Peak traced Python allocation during setup | 17,051 B | 15,536 B |
| Function-start callbacks | 1,146 | 1,018 |
| Calls to record an observation | 686 | 525 |
| Code exclusion checks | 2,867 | 1,787 |
| Jump callbacks | 812 | 812 |
| Local call callbacks | 177 | 177 |
| Resume callbacks | 59 | 26 |

The counts sum one instrumented run of each of nine unchanged external programs. The [study](../.cache/foreground/observe.py) inserted counters inside the callback bodies in memory, preserving their frame depth. Timing used uninstrumented callbacks. Setup time fell 6.4% in this sample. The allocation figures describe a single stage and do not measure process memory.

In a [diagnostic run](../.cache/foreground/diag.log) the completed native calls reported by one unchanged application rose from 2,400 to 14,250. Its normalization function went from an installed loop region to a native function. A loop installation alone gives no completion count. All nine applications still used Python children. No file names, observed sizes or timings entered admission.

The [whole application replay](../.cache/foreground/external.log) compared stock Python with both releases. Six launch orders and five calls per engine produced 270 observations per release, including checks of output and generated files. Across the nine ratios of median elapsed times, the geometric mean of entry divided by foreground was 0.9716 for first responses and 0.9984 for subsequent responses. Four first-response medians improved. Across the nine programs the geometric mean first response was 2.9% slower. The application with more native calls went from 104.43 to 102.55 ms for the first response. The panel gives no evidence of a consistent overall speedup.

The [fixed panel](../.cache/foreground/summary.log) measured 636 pairs over 159 programs, with both launch orders. After creating the worker the paired median first request was 0.083 ms slower. The interval for relative savings, resampling by program, ran from −0.75% to +0.44%. Including worker creation the paired median saved 0.015 ms. In the [separate import study](../.cache/foreground/decline_pairs.log), the paired median cost 0.901 ms more over 128 pairs. Those scripts include a single call to a comprehension that can now run natively. One execution may not repay the installation and cache costs.

## Verification

The [serial audit](../.cache/foreground/audit.log) matched 477 outputs, 168 function records and 114 checks. Both releases reused 98 of 159 whole applications. All 98 [resident payloads](../.cache/foreground/payloads.log) were byte-identical. The [planning profile](../.cache/foreground/profile.log) recorded 155 AST compilations and 106 lowering attempts in both builds. The sum of standalone planning medians moved from 199.81 to 200.89 ms. The same 23 planner files grew from 16,450 to 16,534 normalized lines, excluding runner and tests.

The [arithmetic comparison](../.cache/foreground/values.py) installed 159 guarded variants. Python and the installed functions agreed on all 11,898 observations, including 10,618 reported native completions. It checked numeric types, float hexadecimal values, errors, and selected identity relationships. The [regression tests](../tests/test_native_monitor.py) also check foreground, training and eager callback behavior, fresh result requirements, single ownership and two consecutive child runs.

Four serial selections passed 894 tests, with seven optional list write-watch skips. See [focused](../.cache/foreground/focused.log), [launch and retry](../.cache/foreground/stencil.log), [engine](../.cache/foreground/further.log) and [stencil](../.cache/foreground/broad.log) results. The [precision replay](../.cache/foreground/precision-check.log) matched 1,440 observations, including expected errors, with unchanged routes and 160 of 180 programs reused. The [ZIP verification](../.cache/foreground/files.log) checked archive integrity and compared all seven changed Python runtime files with the working tree and unpacked release.

## Reproduction

Use one job at a time. The scripts and reference files under `.cache` are local. Keep the recorded results intact and use new output names for replays. The first build in `.cache/monitor` predates the callback failure fix and single shared publication. Only use `.cache/foreground/final` for the corrected release.

```powershell
python -I -B .cache/foreground/verify_files.py
python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/entry --candidate .cache/foreground
python -I -B tools/kernel_lab/profile_native_planning.py --baseline .cache/entry/final --candidate .cache/foreground/final --require-retention --output .cache/foreground/replay-profile.json
python -I -B .cache/foreground/observe.py
python -I -B .cache/foreground/diagnose.py entry foreground
python -I -B .cache/external-whole/check_foreground.py --candidate .cache/foreground/final --out replay-foreground.json
python -I -B .cache/precision-study/check.py --run-root .cache/foreground --label replay-foreground --compare entry
& (Get-Item .cache/foreground/final/*64/runtime/python.exe).FullName -I -B .cache/foreground/values.py
```

The fixed startup panel used `.cache/start-foreground/compare.py foreground 2` and a second run with `reverse`. The [paired summary](../.cache/foreground/summary.py) resamples whole programs. The [small application comparison](../.cache/foreground/decline_pairs.py) varies standard imports and the number and kind of declarations. Both require unchanged output.

The next useful measurement is the cost of reading, installing and publishing a cold plan that executes once, compared with the time saved by that plan in later calls. Keep later array and type specializations available. Use the same admission rules for all sources.

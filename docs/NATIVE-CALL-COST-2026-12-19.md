# Avoiding one-use installation costs

December 19, 2026 · Windows x64 · CPython 3.14.4

This compares the [one-shot release](../.cache/callguard/final/recompyler-0.2.0-win-amd64.zip) with [foreground](NATIVE-FOREGROUND-2026-12-19.md). ZIP SHA-256 `fa8b326b1eb44751d9bd82dbf2bec21fe7d8ae4f1f3aea23be03d1f63552a588`. The `callcost` build isolated the admission changes. The final `callguard` build adds the typed expanded-call fix below. Use the latter for deployment and testing.

## How much faster is the whole process?

The [default CLI compute suite](../.cache/callguard/default-core.log) checked the printed results of 12 workloads against stock CPython 3.14.4. The final portable build measured **3.44× for the complete process** on repeat and 12.01× inside the computation. Each process started fresh. All 12 median repeat times beat stock across four alternating pairs. One workload began its repeats without a published cache. One cold launch per workload versus the stock medians gave 2.35× with ten wins. That single-shot estimate has higher uncertainty. Some programs print rounded results. The suite's separate long one-shot line uses an internal timer and is excluded from these process ratios.

The [external process study](../.cache/callguard/full.py) ran nine unchanged applications from the [source manifest](../.cache/external-whole/sources.json). Each application ran with all six orders of stock, plain bundled Python and the CLI pair. A new CLI process with the same cache followed each empty-cache process. The harness checked exit status, output, error stream and generated files and verified that the other files stayed unchanged. Every round used private caches, disabled the CPython JIT and user site, and ran serially. The installations and OS filesystem cache were reused.

All speedups are geometric means of per-program stock time divided by the corresponding measured time. A ratio above 1 means a faster launch. The timer includes starting the process, execution, output and exit. A Windows job tracked detached trainers and waited for them to finish before the next launch. Their post-exit time is separate. The cached numbers describe an already prepared cache, so a quick second invocation can see a different result.

| External applications | Plain bundled Python | Cold CLI | Cached CLI | Cold wins | Cached wins |
|---|---:|---:|---:|---:|---:|
| [Default CLI](../.cache/callguard/default.log) | 1.202× | 1.066× | 1.125× | 8/9 | 8/9 |
| [Explicit native](../.cache/callguard/full-apps.log) | 1.214× | 0.957× | 1.099× | 4/9 | 8/9 |

The default command beat stock on eight programs in each condition. Its [exploratory 95% intervals](../.cache/callguard/scores.log) were 1.012–1.116× cold and 1.058–1.190× cached. Against the plain bundled interpreter the default command won only one cold comparison and two cached comparisons. It took 12.8% more time cold and 6.8% more cached on the geometric mean. The 54 cold launches also left 46.48 seconds of total post-exit waiting. The default and explicit native studies were separate runs with their own controls.

For the explicit native runs, the launcher took 26.9% longer cold and 10.5% longer cached than the plain bundled interpreter. All nine application medians were faster in the bundled interpreter alone than under either CLI route in this study. That comparison includes differences in launcher, startup options, planning and execution. It cannot identify a single cause. The following [medians](../.cache/callguard/full-apps.json) are in milliseconds.

| Application | Stock | Bundled | Cold | Cached | Wait after cold exit |
|---|---:|---:|---:|---:|---:|
| tree | 132.34 | 122.41 | 142.69 | 141.11 | 3287 |
| psro | 71.89 | 57.16 | 70.81 | 59.79 | 849 |
| mccfr | 93.06 | 78.90 | 97.86 | 85.49 | 302 |
| Header expansion | 51.30 | 44.72 | 59.79 | 49.22 | 1735 |
| Code template | 32.99 | 25.75 | 31.86 | 27.13 | <1 |
| Ratio | 47.03 | 36.68 | 46.20 | 42.95 | <1 |
| Attribute bag | 17.85 | 15.85 | 20.43 | 17.13 | <1 |
| Formatters | 29.20 | 23.90 | 28.97 | 25.17 | <1 |
| ReportLab markup | 48.72 | 35.32 | 51.86 | 43.03 | 1870 |

The 54 cold explicit launches left a total 48.44 seconds of post-exit waiting in the serial harness. This measures elapsed waiting separately from CPU consumption and time to the first result. Starting fewer background jobs for code unlikely to repay compilation is a separate opportunity from reducing time on the foreground path.

### When does useful computation cover startup?

A [print-only control](../.cache/callguard/full-control.log) measured 18.06 ms on stock, 15.96 ms bundled, 22.00 ms cold with explicit native execution and 5.25 ms on a fresh process with a populated native cache. The [scaling study](../.cache/callguard/scale.py) then varied only the trip count of one rolling integer recurrence. Each output agreed across all six orders.

| Iterations | Stock ms | Cold native ms | Cached native ms | Cold speedup | Cached speedup |
|---:|---:|---:|---:|---:|---:|
| 10,000 | 18.84 | 22.37 | 5.26 | 0.84× | 3.58× |
| 100,000 | 22.14 | 22.55 | 5.28 | 0.98× | 4.19× |
| 1,000,000 | 70.19 | 24.33 | 6.64 | 2.89× | 10.57× |
| 3,000,000 | 175.94 | 26.71 | 8.41 | 6.59× | 20.93× |

The [results](../.cache/callguard/scale.log) show how startup can mask a large gain in one compatible loop. The crossover depends on the work, machine and route. These counts are diagnostic inputs only. No measured program, timing or crossover enters compiler decisions.

## What qualifies

In an automatic private child, [the runner](../src/recompyler/_run_training.py) still tries direct regions and cache restoration before lowering a new whole function. For a first observed call the [shared plan](../src/recompyler/_stencil_ops.py) can recognize one directly bounded range traversal. It uses exact integers from literals or an unchanged first argument. It considers the start, stop and signed step. It never runs an index conversion, a user iterator or a helper to estimate cost.

If the traversal is shorter than the existing 16-backedge observation threshold, Python executes this call. The runner keeps the local call probe active and can reuse the bounded pending decode. A second observed call may install native code even when it is still short. A single small call in each of many independent cold children can stay in Python every time. A cached installation, unknown extent, larger traversal, eager JIT and the background trainer keep their existing admission opportunities. The estimate never authorizes execution or changes a runtime guard.

For a simple wrapper, [discovery](../src/recompyler/_native_discovery.py) checks that calls can be observed within the remaining caller budget. Each eligible site can use two observations, including one possible deferral. Resolved sites retire independently so a frequently selected branch leaves room for a later target. The existing local call callback sees the selected function and its live argument before the frame starts. Wrappers with loops, indirect global callback values, keyword or expanded calls, exception handling or insufficient budget keep conservative discovery.

[Body analysis](../src/recompyler/_stencil_analysis.py) uses the same direct operand recognition to identify unchanged arguments supplied to range. [Numeric layout selection](../src/recompyler/_stencil_compile.py) skips impossible floating-point bound variants before lowering in both ordinary installation and buffer retries. This is shared by run and session. The original mask order, budget, primary signature and column choices remain available. A reassignment or shadowing global precludes this shortcut.

## Where the time went

On the admission build, the [isolated study](../tools/kernel_lab/profile_native_calls.py) ran each case nine times per release in alternating order with a new packaged interpreter and cache for each observation. It checked stdout against stock Python. Timings cover the Python runner through exit cleanup. They exclude process startup, the whole-program planner and preloaded modules. Cache flush includes sealing and storage. The adapter may try a cheap direct region before the whole-function decision. An attempted installation can decline without producing a handle. The [raw results](../.cache/callcost/installations.json) separate attempts, installed handles, published files and elapsed nanoseconds.


| Work | Attempts | Handles | Cache files | Median runner ms, foreground → admission |
|---|---:|---:|---:|---:|
| Short filtered list | 3 → 2 | 1 → 0 | 1 → 0 | 10.04 → 3.20 |
| Short reduction | 2 → 1 | 1 → 0 | 1 → 0 | 9.97 → 3.21 |
| Longer reduction | 2 → 2 | 1 → 1 | 1 → 1 | 9.45 → 9.17 |
| List argument | 3 → 3 | 1 → 1 | 1 → 1 | 8.69 → 8.46 |
| Branching wrapper | 6 → 3 | 2 → 1 | 1 → 1 | 9.95 → 9.65 |
| Repeated traversal | 3 → 5 | 1 → 1 | 1 → 1 | 9.84 → 9.80 |

The flush alone took about 1.97 ms on each short example and about 0.002 ms after deferral. Time inside the adapter was only tens of microseconds. The rest of the reduction includes preparation and lowering. The repeated case pays for two extra cheap checks when the target is seen again.

A [layout comparison](../.cache/callcost/layouts.log) probed one column, two columns, dynamic start and dynamic step. The extra signature attempts went from 3, 7, 7, 7 to 1, 3, 1, 1. All 14 resulting layouts matched the original descriptors and all ten native completions produced the same results. A fifth case with an explicit conversion had no layouts in either build.

## First requests on the admission build

A [separate study](../.cache/callcost/requests.py) used a filtered list, a descending list and two integer reductions, each called once in a Python child that performs JSON output. Five inputs varied the extent and four alternating pairs covered each program and input. Each pair compared new workers and empty caches. The second call used the same worker. All 320 outputs matched Python. The [timings](../.cache/callcost/requests.log) include worker creation in the first request.

| Inputs | Pairs | First response, paired median saving | First response wins | Repeat, paired median saving | First-call function cache files |
|---|---:|---:|---:|---:|---:|
| Small | 48 | 2.539 ms | 34 | 1.263 ms | 36 → 0 |
| Larger | 32 | 1.178 ms | 21 | 0.259 ms | 24 → 24 |
| All | 80 | 2.047 ms | 55 | 0.666 ms | 60 → 24 |

The effects on larger calls include timing variation. These are small synthetic programs, and the table counts only function recipes. The small group used −5, 3 and 11, and the larger group used 73 and 1,127. Only the loop bounds and the engine's existing monitoring budget inform admission.


The [import and declaration sample](../.cache/callcost/decline_pairs.log) saved 3.299 ms at the paired median across 128 fresh-worker pairs, winning 88. The [fixed panel](../.cache/callcost/summary.log) measured 636 pairs across 159 programs. The first request after creating the worker saved 0.065 ms, with a program bootstrap interval of −0.929% to +0.810%. Including worker creation lost 0.041 ms at the paired median, with 315 wins. There is no evidence here of a general first-request improvement.

## Retention checks on the admission build

The [serial audit](../.cache/callcost/audit.log) matched 477 outputs, 168 function records and 114 checks. Both releases kept 98 of 159 whole applications resident. The [98 common payloads](../.cache/callcost/payloads.log) were byte-identical. The [standalone planner](../.cache/callcost/profile.log) made 155 AST compilations and 106 lowering attempts in both versions. The sum of program medians moved from 202.70 to 205.44 ms. The same 23 planner files grew from 16,534 to 16,624 normalized lines, excluding the runner, tests and tools.

The [nine external applications](../.cache/callcost/external.log) still ran in Python children. Six orderings with five requests per engine produced 270 matching observations for each release, including generated output files. Ratios of the foreground median to the candidate median had geometric means of 1.0008 for first requests and 1.0031 for repeats. Five first-request medians improved. This is effectively flat. In the [separate diagnostic](../.cache/callcost/diag.log) the application with the most reported native completions retained 14,250.


Compared with fresh stock Python, the worker's first response measured 0.756× across those nine examples, with zero wins. Requests three through five measured 0.878× with one win. The first response includes worker creation and excludes worker shutdown. All nine retained the Python child route.

The [precision check](../.cache/callcost/precision-check.log) matched 1,440 observations, including expected errors. All routes were unchanged and 160 of 180 programs were reusable. The [arithmetic check](../.cache/callcost/values.log) matched 11,898 observations, with 10,618 native completions. The serial selections recorded 1,046 passes and seven optional write-watch skips across [admission](../.cache/callcost/admission.log), [focused](../.cache/callcost/focused.log), [stencil](../.cache/callcost/stencil.log), [engine](../.cache/callcost/further.log), [broader coverage](../.cache/callcost/broad.log), [variants](../.cache/callcost/variants.log) and [CLI](../.cache/callcost/wrapper.log).

## Correctness on a fresh process with a populated cache

The [first CLI replay](../.cache/callcost/launchdebug.log) found a failure on the second launch of ReportLab's markup parser on both foreground and the admission build. The first launch succeeded and the worker studies passed. After the background compiler published a typed module, the next process exited with Windows status 0xC0000005. Both ordinary and explicit native launches were affected.

The reduced [regression](../tests/test_typed_run_cli.py) reproduced the failure in a compiled function with a side effect followed by `fn(*values)`. The [typed compiler](../src/recompyler/ir/typed.py) was passing the raw operand to `PyObject_Call`, which requires a tuple. CPython 3.14 converts other iterables inside the opcode. The new guard accepts exact tuples and returns control at the original instruction with all operands intact otherwise. This preserves the side effect and CPython's iterator conversion, tuple subclass behavior and errors. The regression now compares tuple, list, iterator, custom tuple, non-iterable and failing iterator cases in separate processes. The [release verification](../.cache/callguard/files.log) checked the ZIP and compared all six runtime files with the unpacked bundle and source.

The [final release audit](../.cache/callguard/audit.log) again matched all 477 outputs, 168 function records and 114 checks, with 98 resident applications and 61 using a child. The [focused regression set](../.cache/callguard/regression.log) passed 23 tests. A larger typed-tier run was stopped to limit memory and is excluded from the totals. Four additional [native cache and callback tests](../.cache/callguard/cache-test.log) passed. The [98 common payloads](../.cache/callguard/payloads.log) matched byte for byte. The [layout check](../.cache/callguard/layouts.log) and [short installation replay](../.cache/callguard/installations.log) retained the admission changes. The new process profiler ran in [default](../.cache/callguard/profiler.log) and [explicit native](../.cache/callguard/profiler-native.log) modes.

## Reproduction

The release and external inputs under `.cache` are local. Keep the original snapshots and use fresh output names. Run the following from the project checkout, one job at a time. For independent full-process comparisons the [process profiler](../tools/kernel_lab/profile_native_process.py) takes any trusted deterministic script that runs from an empty directory. It streams output to temporary files, compares their digests and checks generated files. Omit `--native` for the default launcher.

```powershell
$exe = (Get-Item .cache/callguard/final/*64/recompyler.exe).FullName
python -I -B .cache/callguard/verify_files.py
python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/foreground --candidate .cache/callguard
python -I -B tools/kernel_lab/profile_native_calls.py --baseline .cache/foreground --candidate .cache/callguard --rounds 9 --output .cache/callguard/replay.json
python -I -B tools/kernel_lab/profile_native_process.py --launcher $exe --native --rounds 6 --output .cache/callguard/process.json examples/sum.py 1000000
python -I -B tools/bench_suite.py --launcher $exe --pairs 4 --allow-uncached
```

The external study uses [local fixtures](../.cache/external-whole/sources.json) and [local input setup](../.cache/external-whole/check_callcost.py). For a replay use [full.py](../.cache/callguard/full.py) with modes `default`, `apps` or `control` and change its output filename first. The [scaling script](../.cache/callguard/scale.py) and [paired request script](../.cache/callcost/requests.py) also use local output names. The [resampling script](../.cache/callguard/scores.py) uses a fixed seed and 10,000 resamples of nine entire programs. The intervals illustrate sensitivity to program mix. The nine inputs are a convenience sample.

## What to tackle next

1. Measure time spent before user code, planning, monitoring, installing, executing and flushing under the default CLI. Keep plain bundled Python as a control. Optimize for useful time saved after these costs.
2. Share the admission decision between foreground discovery and the background trainer. Avoid paying to train a function that had little useful work, particularly after a one-shot run. Keep later evidence able to promote it.
3. Use profiles to find expensive remaining Python regions. Extend shared ownership, effect and call proofs so more of an application's hot path can run together. Track time saved, complete program reuse and native completions separately.
4. Repeat the cold and populated-cache check on unseen inputs, compare process times with both interpreters and verify observable outputs. Keep source identifiers and measured timings out of runtime policy.

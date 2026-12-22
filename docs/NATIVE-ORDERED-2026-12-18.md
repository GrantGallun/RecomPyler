# Ordered application effects and startup before Python entry

December 18, 2026 · Windows x64 · CPython 3.14

The candidate is in `.cache/ordered/final`. The [owners release](NATIVE-OWNERS-2026-12-18.md) is the baseline. Use the ordered release for reproduction. The earlier `.cache/effects` build predates a fix for relocating type information when the compiler inserts a loop guard.

## Observable behavior

The driver can stage a sequence of unconditional print calls. Argument evaluation finishes before each snapshot. Later statements can mutate a container, but they cannot alter an earlier line. For example, this prints the original list, then the shortened list and its removed element, then the final list.

```python
items = [2, 5, 8]
print(items)
print(items, items.pop(), sep=" / ")
items.append(13)
print(items)
```

The [driver](../src/recompyler/_native_driver.py) generates a private observation at each call. The [product renderer](../src/recompyler/_stencil_products.py) uses the same scalar and container descriptions as final output. The compiler copies mutable sequence storage when the observation must survive later operations. The launcher checks the complete result in a bounded private buffer. A guard failure discards the buffer and restarts the original script once. An earlier print followed by an exception therefore appears exactly once. The binary worker and the CLI translate line endings at their respective output boundaries. Immediate flushing, alternate streams, unproven conditional prints and results over the representation limits still use Python.

The [setup pass](../src/recompyler/_native_order.py) understands discarded procedures, updates through private owners, shallow copies, ordinary maps and sets, and simple loops whose target stays private to the loop. It checks the declaration site of each reachable helper and method before moving declarations. A separate 8,640-permutation study compared transformed modules with the originals. The pass accepted 1,480, up from 1,212, with all accepted results, exceptions and observed owner states matching Python. These are source transformations, not a count of native programs.

Mixed numeric branches now reuse the existing integer, Boolean and binary64 type tags. The representation survives comprehension construction, checked indexing, copying, writes and output. Homogeneous branches retain their existing move. Type writes attach to the producing instruction until final relocation. An earlier build used a position that could shift during insertion of a nonempty-loop test. The [combined regression](../tests/test_native_effects.py) exercises both transformations in one application. A reduction that changes from integer to floating-point accumulation still retries in Python to preserve addition order.

## What the startup probe measures

The [instrumented launcher](../.cache/preentry-study/study.py) timestamps worker entry, request dispatch, child creation, child entry, Python DLL loading and the call to Python. The first line of a disposable copy of the entry script records the next timestamp. The Windows performance counter supplies a shared clock across processes. The request can begin while the worker is still starting. The interval between process creation returning and the child reaching its main function includes Windows and console startup. It does not independently measure the console.

A worker with no resident plans can establish a cache miss from the absence of the recipe directory. It skips the first script read, hash and unsuccessful recipe lookup in that case. It checks directory absence again on the next request. Any resident plan, an existing directory, an inconclusive error or a newly published plan still takes the ordinary verification path. Native admission continues to check current source bytes, dependencies and protected plan contents. Console settings, process containment and the interpreter's initialization behavior are unchanged.

An isolated comparison applied only this change to copies of the previous release. With 100 alternating pairs and fresh workers on a small scalar script, median dispatch time went from 0.2730 to 0.0292 ms. The median paired saving was 0.2413 ms and all 100 pairs favored the change. Request to Python entry saved 0.4567 ms at the paired median with 65 wins. With an existing disk cache, median request cost increased by 0.0145 ms with 45 wins. The probes add overhead and the script sample is narrow. See [the paired log](../.cache/preentry-study/trial.log).

## Coverage and correctness

The fixed 159-application panel retained 87 native applications. All 477 output checks, 168 function records and 114 separate checks agreed. Every existing resident payload was byte-identical. Setup rejections classified as observable driver statements fell from 31 to 12. The same 19 applications reached lowering and declined there, so this change alone added no residents on the fixed panel.

The [independent effects study](../.cache/effects-study/README.md) recorded six requests per script against isolated CPython. All 948 requests matched, including 63 exceptions, 28 with earlier output. On errors the comparison uses the last diagnostic line, excluding traceback frames. The worker used a child on 425 calls, loaded a native plan on 113 and reused it on 410. All 132 requests in the unsafe controls stayed on the child route. These related test programs exercise capability boundaries and do not estimate coverage of arbitrary Python software.

| Family | Scripts | Previous reuse | Candidate reuse |
| --- | ---: | ---: | ---: |
| Record updates | 16 | 9 | 14 |
| Record updates with prints | 16 | 0 | 14 |
| List updates | 16 | 10 | 15 |
| List updates with prints | 16 | 0 | 15 |
| Aliases | 20 | 3 | 12 |
| Sequential prints | 20 | 0 | 15 |
| Late errors and recovery | 24 | 10 | 20 |
| Captured owners | 8 | 0 | 4 |
| Unsafe controls | 22 | 0 | 0 |
| Total | 158 | 32 | 109 |

The earlier 191-program object suite gained another nine residents, from 104 to 113. All 1,146 requests matched. The 186 aliasing programs retained reuse across 1,302 requests. The 23-file planner grew from 15,128 to 15,403 normalized lines, an increase of 275. It added 220 statements in six files. The new source rules share traversal, output and representation code but did not shrink the planner.

The portable archive contains 2,260 files. The packaging check matched the guide and measured planner sources to the workspace. A worker held 70 handles before and after 3,000 reused calls.

- Archive SHA-256 `44bb2685b77fb87067717782b22f6bb9b1940f985c7525f2e7804c4fced36983`
- Launcher SHA-256 `c48c59e3d8d1e9733696c5cf24d47eb2d0e84dc0b9b82ece9b7051bb0d937acf`

The overlapping differential studies checked 39,580 requests against CPython. The previous mix contributed 37,228, the effects study added 948, and 156 mixed numeric programs added 1,404. Of those 156, 152 reached reuse. All 108 expected exceptions went through a child. Reuse held at 497 of 636 for the dynamic suite and 128 of 207, 82 of 126 and 96 of 96 for the row suites. The product reload test separately ran 5,000 requests.

The portable native shards passed 2,608 tests with four expected failures. Separate runs passed 37 iteration composition tests, 36 client and protocol tests, and 571 stencil and view tests with seven skips. The host CLI and packaging run passed 28 tests and 14 subtests. See `.cache/ordered/{engine1,engine2,composition,client,stencil,cli_host}.log` for selection and results. These are targeted runs.

## Timing before Python entry

The integrated launcher probe gave these median intervals over 80 fresh workers with a new cache per sample. The probe uses one small application. Creation of a worker returns before the worker is ready, so its remaining initialization can overlap the request. Stage medians need not add up to the median elapsed time.

| Interval | Median ms |
| --- | ---: |
| Client starts worker to request start | 1.360 |
| Request start to worker main | 1.288 |
| Worker main to receive loop | 0.087 |
| Receive loop to dispatch | 0.003 |
| Dispatch to child path | 0.029 |
| Child preparation before CreateProcessW | 0.070 |
| CreateProcessW | 2.793 |
| CreateProcessW return to child main | 12.101 |
| Child main to Python DLL load start | 0.054 |
| Load Python DLL | 1.230 |
| Loaded to Py_Main | 0.010 |
| Py_Main to entry probe | 6.931 |
| **Request start to entry probe** | **25.084** |
| Entry probe to response | 9.645 |

The largest interval is between process creation returning and child main. To subdivide it, measure process events and console setup directly. The launcher's small cache lookup is no longer a large part of this path. Avoid attributing all the time before the entry probe to interpreter initialization.

## Uninstrumented releases

The first-request study ran each application four times per release with a fresh worker and empty recipe cache, reversing the order of both applications and launches. The savings column is the median of pairwise differences. Positive savings favor the candidate. The ranges are approximate 95% intervals from 2,000 resamples of whole applications for median relative savings. They describe variation among these inputs on this machine.

| Scope | Pairs | Previous median ms | Candidate median ms | Paired ms saved | Relative interval | Wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First request, all | 636 | 42.92 | 42.68 | 0.096 | −0.33% to 0.55% | 332 |
| Worker creation plus first request | 636 | 44.99 | 44.67 | 0.119 | −0.42% to 0.72% | 331 |
| First request, later resident | 348 | 40.17 | 39.72 | 0.196 | 0.09% to 1.12% | 195 |
| First request, continued fallback | 288 | 46.87 | 46.91 | −0.243 | −1.25% to 0.40% | 137 |

The dispatch saving survived more clearly in the resident subgroup. The fallback group took longer at the paired median. The full-panel interval spans zero, so these measurements do not establish an overall startup improvement.

With a populated disk cache and a new worker, 174 pairs gave median first requests of 5.55 and 5.78 ms with 83 candidate wins. Including worker creation gave 7.18 and 7.30 ms with 86 wins. Steady calls on the 87 residents produced geometric mean speedups of 0.9994× and 0.9979× in opposite orders, with 514 and 502 wins out of 1,044 pairs per run. The complete panel, including the 72 fallback applications, gave 0.9976× with 337 wins out of 636 pairs. These figures show little practical change for existing applications.

The nine [independent third-party programs](../.cache/external-whole/README.md) remained on Python. All 270 requests per release matched CPython, including file bytes. The six orders of CPython and the two releases yielded geometric mean speedups of 0.9873× for first responses and 0.9937× for later responses, with four and two program wins respectively.

A separate instrumented pass across the panel saw medians of 26.49 and 26.16 ms before the first Python probe. Time inside the entry script was 12.05 and 12.93 ms. The paired median saved 0.222 ms before entry and spent 0.139 ms more inside it. Lowering was attempted on 97 and 116 applications respectively. Include the cost of failed compilation attempts when measuring wider admission.

## Time to recover planning cost

Each of the 158 effects programs ran in both launch orders with a fresh worker and cache per side. Each response had to agree with the recorded route and CPython observation. The first response includes worker creation. The 77 programs that newly reached reuse gave the following results.

| Elapsed through response | Previous median ms | Candidate median ms | Paired median ms saved | Wins |
| --- | ---: | ---: | ---: | ---: |
| First | 36.47 | 38.74 | −2.24 | 36/154 |
| Second | 66.58 | 40.54 | 25.64 | 154/154 |
| Third | 96.01 | 40.81 | 53.81 | 154/154 |

The second request alone took 29.46 and 1.68 ms at the median. The third took 28.04 and 0.12 ms. The comparison includes programs with exceptions and late recovery. Across all 158 programs, time through three responses was 94.35 and 43.26 ms, with 227 wins out of 316. Previously resident programs regressed slightly on the same measure, from 39.97 to 40.66 ms. The benefit here comes from avoiding repeated child launches once new programs reach native execution.

## Console isolation

The [reusable startup probe](../tools/kernel_lab/profile_native_startup.py) alternated the default hidden console and the existing `RECOMPYLER_ENGINE_CONSOLE=0` option with 80 pairs. The time from CreateProcessW returning to the child reaching main fell from 11.95 to 1.04 ms, with all 80 pairs favoring pipe-only startup. Time from the request to Python entry fell from 25.00 to 13.91 ms. The median paired saving was 11.23 ms with 77 wins. This is a comparison of two configurations of the same launcher. Neither the console setting nor the probe accounts for the release-to-release dispatch change.

An uninstrumented comparison on the same ordered release changed only that worker setting. Four pairs per application used fresh workers, empty caches and alternating launch order. All first requests took the child route, exited successfully, matched the reference stdout digest and produced identical stderr across modes.

| First request | Default median ms | Pipe-only median ms | Median paired ms saved | Pipe-only wins |
| --- | ---: | ---: | ---: | ---: |
| All 159 applications | 43.98 | 31.54 | 12.08 | 624/636 |
| Later resident | 40.87 | 28.72 | 12.04 | 339/348 |
| Continued fallback | 49.15 | 35.78 | 12.14 | 285/288 |
| All, including worker creation | 46.18 | 34.07 | 11.89 | 592/636 |

The median paired reduction on first requests was 28.15%. For jobs known to use only pipes, set `RECOMPYLER_ENGINE_CONSOLE=0` in the worker environment at construction. The default remains unchanged. Access to console APIs, opening `CONOUT$` and creating console descendants can expose the difference. See the [worker guide](NATIVE-ENGINE.md). The timing harness and raw data are in `.cache/ordered/console_panel.py` and `.cache/ordered/console-panel.json`.

## Reproduction

Run from the checkout with the matching Windows release. The profiler uses the local PGO fork and MSVC to rebuild a disposable launcher and removes the copy on exit. Use a fresh output name each time. The study scripts and archived raw logs under `.cache` are local to this workspace.

```powershell
python -I -B tools/kernel_lab/profile_native_startup.py --candidate .cache/ordered/final --samples 80 --compare-console --output .cache/ordered/repeat-console.json
python -I -B tools/kernel_lab/verify_native_release.py --baseline .cache/owners --candidate .cache/ordered
python -I -B .cache/effects-study/check.py --run-root .cache/ordered --label repeat --compare baseline
python -I -B .cache/objects-study/compare.py finalordered --baseline finalowners
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/owners --candidate .cache/ordered --pairs 6 --repeat 2 --output .cache/ordered/repeat.json
python -I -B .cache/external-whole/check_ordered.py --candidate .cache/ordered/final --out repeat-ordered.json
python -I -B .cache/ordered/cumulative.py
```

For the opposite launch order add `--reverse` and use another filename. For the complete panel use `--group all --pairs 4 --repeat 1`. The first-request harness was `.cache/start-ordered/compare.py` with arguments `ordered 2`, `ordered 2 reverse` and `ordered 1 trace`. Preserve the recorded JSON files before repeating the local harnesses. The corresponding logs include `.cache/ordered/{summary,trace,preentry,console,console_panel,objects_timing,cumulative,report}.log`. The independent checks use application identity only to match inputs and expected observations. No execution decision depends on the panel or its results.

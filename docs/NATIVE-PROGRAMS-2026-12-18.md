# Whole-program execution and worker startup

December 18, 2026 · Windows x64 · CPython 3.14

The portable release under `.cache/programs/final` is compared with the [dynamic release](NATIVE-DYNAMIC-2026-12-18.md) in `.cache/dynamic/final`. The intermediate `.cache/whole` build predates the explicit-stride correction and inlined float recurrence proof.

## What reached native execution

The new release kept all 65 previously resident applications and added 22. All 477 outputs matched. All 168 recorded function results and 114 checks were unchanged. Every previous resident application produced an identical compiled payload, including instructions and output descriptors. Coverage went from 40.9% to 54.7% of this panel. The 159 entries include related variants, so that percentage cannot be extrapolated to unrelated software.

The new routes came from combining a small number of capabilities. The compiler can use a repeated outer list without multiplying the flattened storage. It snapshots the row count at multiplication. A checked index into that repeated list maps back to the original row, preserving identity as the contents change. A slice clips its endpoints against the row's own length before translating to the backing storage. Stored ranges supply a fresh cursor to each traversal.

```python
def score(groups, positions):
    count = 0
    for group in groups:
        count += len(set(group[j] % 7 for j in positions))
    return count

groups = [tuple(i + j for j in range(9)) for i in range(6)]
print(score(groups * 3, range(8, -1, -2)))
```

The [cell lifetime check](../src/recompyler/_stencil_liveness.py) proves that the loop assigns the variable before each use. The generator can capture it within the current iteration. The [compiler](../src/recompyler/_stencil_compile.py) reuses ordinary stream traversal for a private integer set or a checked byte sequence. Byte construction checks each element before continuing. An out-of-range value, a write to a byte container or iteration exposing set order needs Python. Inlined numeric helpers can share the existing [zero promotion proof](../src/recompyler/_stencil_graph.py). A zero-trip guard keeps an empty reduction's integer result intact.

The [module order pass](../src/recompyler/_native_order.py) now shares lexical scope analysis with the linker and argument binder. It can retain indexed assignments and immediately consumed generators across passive declarations. In a separate study, all 2,776 accepted transformed trees matched the original Python execution, including 1,040 exceptions. The 240 new lowering cases matched their canonical reordered payloads. Sixty complete setup programs gained reuse and matched Python on all 300 requests. These checks test semantic equivalence independently of the application panel.

The measured 23-file planner grew from 14,784 to 14,934 normalized lines and from 11,741 to 11,857 statements. Sharing the analysis reduced the need for separate rules, but this cycle did not shrink the planner. The scope and setup work accounted for a net increase of 25 lines.

## Correctness and distribution

- The portable native sweep passed 2,454 cases with four expected failures. All 37 [composition tests](../tests/test_native_iteration_composition.py) passed separately. The stencil, view and epoch group passed 571 with seven optional write-watch skips. Client and protocol checks passed 36.
- The CLI group passed 19 tests and 14 subtests using the host development interpreter. A first attempt using the portable interpreter with an external pytest path failed when a subprocess reset its import path and could not import optional Numba. The developer run used the installed dependency and unchanged assertions.
- The release matched CPython in 34,600 differential calls including the new composition and setup studies, prior row and dynamic suites, reductions, stream routes, ownership and loop cases. These partially overlapping runs include expected exceptions. The 127 additional compositions gained reuse in 126 programs, up from zero. Both builds agreed with CPython on all 1,016 requests per build including 98 errors. The only composition without reuse selected an empty floating-point slice on all tested inputs. Prior dynamic reuse stayed at 497 of 636 programs. Row suites retained 128 of 207, 82 of 126 and 96 of 96.
- Publication races, script and dependency replacement, linked calls, binary pipes, both console settings and isolated package builds passed. The worker held 70 handles before and after 3,000 reused jobs. The archive check verified 1,797 files and source parity for the planner and packaged guide.
- Archive SHA-256 `b630afa53df2d9641034bbaeb92be96e83365dce2ac5a68a53e7e421bfc7303f`. Launcher SHA-256 `726e5cbd42cfb9559f0b71bbbb8f37896c43a1cb4bf7b6dcd53b9ac0235af510`.

## First request with an empty cache

A worker miss now skips a second pre-Python search for the same plan in the planning child. The final launch still checks the current source, dependencies and sealed files. Concurrent publishers can cause duplicate work. A separate instrumented comparison measured a median saving of 0.328 ms inside the initial lookup, positive in all 72 trials. A parallel console experiment needed another process and a coordination protocol. A threaded preloading experiment was abandoned after Windows refused the scratch executable. Neither experiment is in the release.

Fresh workers ran every program in both orders twice. The first timer starts when worker creation returns. The combined timer includes that call. Medians use paired observations. The 95% intervals resample whole programs 2,000 times. Positive numbers indicate time saved.

| Group | Pairs | First request saved | Percent saved | 95% interval |
| --- | ---: | ---: | ---: | ---: |
| All 159 | 636 | 0.019 ms | 0.05% | −0.69% to 0.60% |
| Prior 65 resident | 260 | 0.026 ms | 0.07% | −1.10% to 0.66% |
| Newly resident 22 | 88 | −2.532 ms | −5.90% | −10.58% to −0.88% |
| Remaining 72 children | 288 | 0.408 ms | 0.90% | 0.05% to 1.97% |

The pooled first-request medians were 42.05 ms and 43.15 ms. The median paired change including worker creation was a 0.195 ms slowdown, with a percent-saved interval of −1.22% to 0.29%. Differences between pooled medians and paired changes reflect variation among applications. There is no evidence for an overall cold improvement. The comparison with the prior cycle's timing must use a new baseline measurement on this machine.

A separate instrumented run saw median time before the Python entry hook of 26.59 ms on the candidate, with a paired reduction of 0.252 ms. Planning and native execution can add time after that point. End-to-end results take precedence over component timings.

## Repeated requests and stored plans

The two steady runs used opposite starting orders. Each includes two passes with independent workers and caches. Every request checked its actual route and output. Speedups are geometric means of per-application ratios of median times. A ratio above one favors the candidate.

| Applications | First order | Reverse order | Faster candidate pairs |
| --- | ---: | ---: | ---: |
| 65 already resident | 0.9904× | 1.0063× | 769 of 1,560 |
| 22 newly resident | 5.6186× | 5.7691× | 528 of 528 |
| 87 resident in either release | 1.5361× | 1.5650× | 1,297 of 2,088 |

All 22 additions won in both orders. The median of those applications' steady medians was 32.64 ms before and 7.06 ms after in the first order, 32.45 ms before and 6.47 ms after in the other. The gains include the cost of avoiding a Python process. The controls with unchanged native plans show no consistent difference.

A separate experiment prepared a cache once per release, closed the worker, and started a fresh worker per program twice in alternating order. Among the newly admitted applications, the median time from worker creation through the first result dropped from 39.12 ms to 12.10 ms. All 44 pairs favored the candidate. The prior 65 applications had medians of 6.11 ms and 6.55 ms with 63 candidate wins in 130 pairs. This comparison requires a valid disk cache. It does not measure cold compilation.

A separate complete-panel run (`--group all --pairs 4 --repeat 1`) measured all 159 applications including the 72 always using a child. It found a 1.2942× geometric mean speedup and a 1.0125× median speedup. The candidate won on 97 of 159 application medians and 367 of 636 pairs. The 72 fallback applications averaged 0.9936× geometrically with 36 of 72 wins. The large gains were concentrated in programs moving to resident execution. See `.cache/programs/panel.json`.

## Other software

The [independent study](../.cache/external-whole/README.md) selected nine unmodified programs from five offline sources and pinned the source and input hashes before measurement. Each program ran in all six orders of stock CPython and the two releases with five requests per worker. Both releases matched Python on all 270 requests each, including output file bytes. Every request still used a child. Across nine program medians the baseline-to-candidate geometric means were 0.973× on first requests and 1.008× on later requests. The candidate's first request was faster on two of nine programs and its later requests on four. This sample shows no general speedup on unfamiliar third-party applications.

## Reproduction

Run from the project root. Local evidence under `.cache/programs` includes the scripts, logs, route snapshots and hashes. Use new output directories and fresh result filenames to preserve recorded comparisons. The [latency tool](../tools/kernel_lab/compare_native_latency.py) now accepts `--group all` for the entire panel or `--group fallback` for the applications requiring children in both releases. Its default measures resident applications in either release.

```powershell
python -I -B tools/kernel_lab/verify_native_release.py --baseline .cache/dynamic --candidate .cache/programs
python -I -B .cache/start-programs/compare.py programs 2
python -I -B .cache/start-programs/compare.py programs 2 reverse
python -I -B .cache/programs/summary.py
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/dynamic --candidate .cache/programs --pairs 6 --repeat 2 --output .cache/programs/repeat.json
python -I -B .cache/programs/primed.py
python -I -B .cache/external-whole/check.py --candidate .cache/programs/final --out repeat.json
```

The second steady comparison uses `--reverse` and a separate output file. The instrumented startup pass uses `programs 1 trace` on disposable release copies. The composition study uses `.cache/programs/independent.py` with the new bundle's isolated interpreter. The setup study uses `.cache/unify-whole/portable.py --run-root .cache/programs --label repeat`. See `.cache/programs/reuse.log` for the nine prior row and dynamic suites. No fixture labels, expected outputs or timing records feed compiler decisions.

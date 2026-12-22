# Choosing numeric representations and avoiding wasted compilation

December 18, 2026 · Windows x64 · CPython 3.14

Use `.cache/layouts/final` for this release and [ordered](NATIVE-ORDERED-2026-12-18.md) for the baseline. The intermediate `.cache/selection` build predates corrections to range construction and conditional elements. No execution rule consults filenames, benchmark identities, historical scores or expected answers.

## How a list gets its layout

A list can start with one numeric type and later contain several. This is observable even when two values compare equal.

```python
values = [i / 2 for i in range(4)]
other = values
print(values)
other[-1] = 9007199254740993
other.insert(0, False)
print(values)
```

Choosing floating-point storage just from the initial values would lose the exact integer and the Boolean. The [use analysis](../src/recompyler/_stencil_products.py) inspects assignments, indexed writes, appends and inserts on direct aliases. It uses the shared bounded [operand lookup](../src/recompyler/_stencil_ops.py). Hints can request a more flexible representation before an owner escapes. Every actual write must still pass the [lowerer's checks](../src/recompyler/_stencil_compile.py). If the hint misses a conflicting writer, the compiler can decline. It cannot silently coerce the value.

For a uniform owner the existing representation remains available. When a choice of types is needed, one owner stores a tag and an unconverted word per element. The same pair travels through literals, range construction, comprehensions, copies and fresh helper results. Repetition can copy one tagged pair directly. Conditional expressions and multiple scalar returns use the same mechanism for attaching type information to a control-flow edge. Sizing, copying and formatting all count logical elements. The shared [list insertion helper](../src/recompyler/ir/_typed_stencil_lists.h) updates every alias when an allocation grows.

Only a fresh owner can be converted when crossing a helper boundary. A forwarded argument must keep its existing identity. This implementation does not generally infer writes hidden behind arbitrary helper calls, support arbitrary mixed objects, or replace all local-variable joins. Unsupported effects and failing guards still use Python.

## When to stop planning

The [planner](../tools/_native_run.py) checks unconditional list literals for direct fields that neither numeric storage nor fixed products can represent. The import scan still covers unreachable code because it affects whether a negative result can be reused. For an unchanged module, CPython can validate the original statements and compile the generated entry in one module. If normalization changes the tree, the planner validates the original separately. It never executes the application during inspection.

The light instruction module now supplies shared builtin, iterator, math and record metadata. Unresolved names, mismatched arity and unsupported methods can decline before importing the full compiler. The [admission tests](../tests/test_native_admission.py) count compilations, test invalid syntax and verify that bypassing early rejection still fails in the full backend.

## Diagnostics and policy

The supplied Rattle notes motivated three changes.

- The [planning profiler](../tools/kernel_lab/profile_native_planning.py) records the function, loss, pass, reason, compiler site and application line when available. Related losses appear in deterministically sorted groups. The optional `--require-retention` check fails on any lost baseline plan even if more were added. This is an offline diagnostic. No counters or formatting run inside ordinary worker requests.
- The [seeded differential tests](../tests/test_lift_differential.py) execute the transformed Python AST with Python equivalents of primitive operations. They check returned values, exact types, visible aliases, mutations and exceptions before involving Numba. They exposed two assignment-order bugs. The [rewriter](../src/recompyler/lift.py) now evaluates the right-hand side before effectful store targets, and evaluates an augmented assignment's target once. Four separate compiled probes also passed.
- Record registration checks the existing 32-element expansion limit before allocating type tokens or lifting methods. Larger records decline to Python. This is a compilation budget for the lifting path. The standalone stencil backend retains its own slot and field limits.

The executable cache still relies on exact validation. These changes introduce no reuse of code across differing source hashes, no new backend and no parallel scheduling within the compiler.

## Release identity

The portable archive contains 2,260 files. Its planner sources and bundled guide matched the workspace. The same 23 planner files grew from 15,403 to 15,640 normalized lines and from 12,225 to 12,409 statements. This comparison excludes the separate lifting path, C headers, tests and diagnostic tools. The common decisions reduced duplicate work, but the planner grew by 237 lines.

- Archive SHA-256 `1bfaeb04a4a6ed36a18344b600b658c0917100c248cec0b763b3c61cd24846d7`
- Launcher SHA-256 `3b0d4bb95ead5bee030b87ef0e193e333f546b14ec6b42ea451828020d367aee`

## Independent verification

The [representation matrix](../.cache/selection-study/README.md) uses six initial layouts and four replacement expressions across six ways to mutate storage. An independent agent recorded source digests and a CPython 3.14.4 oracle before testing either candidate. A program counts as reusable only after the worker actually reports a reused native image.

| Family | Programs | Ordered reuse | Layouts reuse |
| --- | ---: | ---: | ---: |
| Direct writes | 24 | 8 | 24 |
| Alias writes | 24 | 9 | 24 |
| Independent copies | 24 | 8 | 24 |
| Loop writes | 24 | 7 | 24 |
| Helper mutating an argument | 24 | 5 | 9 |
| Helper returning a new list | 24 | 8 | 21 |
| Edits and late errors | 54 | 21 | 41 |
| Branches and returns | 30 | 5 | 20 |
| Unsafe controls | 6 | 0 | 0 |
| **Total** | **234** | **71** | **187** |

No previous reusable program was lost. All 1,638 requests agreed on status and stdout, including 301 expected exceptions and 61 with preceding output. Successful stderr was compared exactly. Error checks compared the final diagnostic line because the launcher adds traceback frames. The worker used children on 775 requests, loaded native plans on 184 and reused them on 679. All 42 unsafe requests used a child. These related generated programs measure support for language constructs. They do not estimate the fraction of arbitrary applications that will run natively.

The [edit stress generator](../.cache/layouts/edit_matrix.py) added 784 requests across 112 programs with 376 exceptions. Each run mixed operations on shared owners, small and large indices, signed zero, exact integers and lengths crossing the initial allocation capacity. All results matched Python. An initial comparison also found that a script named `types.py` could run again through an import during traceback rendering. Plain CPython did the same when given the same import path. The [regression](../tests/test_native_selection.py) compares the two with matching startup flags.

The complete 159-application audit retained exactly 87 resident applications. All 87 produced byte-identical payloads. The audit matched 477 outputs, 168 function records and 114 checks. The earlier independent suites retained 109 of 158 effects programs, 113 of 191 object programs and all 186 alias programs. A worker still held 70 handles after 3,000 reused calls.

The six dynamic suites improved from 497 to 505 reusable programs out of 636 with no losses. Two additions came from heterogeneous fields and six from numeric operations. The row suites retained 128 of 207, 82 of 126 and 96 of 96. In total, 42,002 differential requests matched Python across overlapping studies. This count includes the previous 39,580, the new 1,638 representation requests and 784 edit cases. The product reload study separately ran 5,000 requests.

The two portable native shards passed 2,654 tests with four expected failures. Additional runs passed 37 iteration composition tests, 36 client and protocol tests, 571 stencil and view tests with seven skips, and 28 CLI and packaging tests with 14 subtests. The focused selection and profiler run passed 27 tests, including selection tests already counted in the native shards. Separate host runs for lifting, boundary handling, containers and ownership passed 178 tests and 47 subtests. The portable archive does not include Numba.

## Planning work

An audit hook counted AST bytecode compilations. Profiling counted entries into the lowering function and its underlying stencil compiler. These hooks ran separately from timing. The timing column sums per-program medians over three warm in-process planning calls, with the same source supplied to both releases. It excludes interpreter startup, cold imports, linking, publication and execution. The tool verifies that the instrumented and timed plans agree.

| Corpus | Release | AST compiles | Lowerings | Failed lowerings | Accepted plans | Planning ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Fixed 159 | Ordered | 294 | 116 | 29 | 87 | 208.42 |
| Fixed 159 | Layouts | 166 | 106 | 19 | 87 | 185.84 |
| Independent 234 | Ordered | 524 | 228 | 151 | 77 | 135.19 |
| Independent 234 | Layouts | 296 | 228 | 37 | 191 | 152.42 |

On the fixed panel, 69 fewer bytecode compilations came from accepted programs and 59 from declined ones. Ten programs skipped lowering altogether. The 11 programs previously blocked by integer stores into float lists reached a later failure selecting a runtime field or owner. None became resident. The 72 declines now group into 14 reasons, with an application source line available for 46. The profiler reports a compiler site when it cannot establish an application line.

On the independent programs the same number of attempts yielded 114 additional plans. Total planning time increased as more programs completed code generation. Nine of the 77 retained plans changed payloads, all for mixed numeric literals. Four accepted candidate plans never reached reuse on the tested inputs. The difference between plans and reuse is why both counters matter.

## Fresh requests

The two unmodified releases ran in both launch orders with an empty cache and fresh worker per side. The four pairs per application give 636 comparisons. The median savings column uses individual pairs. The relative savings intervals are approximate 95% bootstrap intervals from 2,000 resamples of whole applications. Negative savings indicate extra time.

| Group | Pairs | Ordered median ms | Layouts median ms | Paired ms saved | Relative interval | Wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First request | 636 | 43.33 | 43.32 | 0.059 | −0.24% to 0.53% | 326 |
| Worker creation through first response | 636 | 45.54 | 45.63 | 0.061 | −0.32% to 0.76% | 328 |
| First request, later resident | 348 | 40.30 | 40.28 | −0.045 | −0.55% to 0.32% | 167 |
| First request, continued fallback | 288 | 48.15 | 47.40 | 0.312 | −0.09% to 1.61% | 159 |

There is no clear first-request improvement over the whole panel. A [breakdown by compiler stage](../.cache/layouts/stages.py) shows a more local effect. The ten applications that skipped lowering saved 2.10 ms on the first request at the paired median, with 31 wins out of 40. Across the remaining 19 lowering failures the paired median cost increased by 0.018 ms with 37 wins out of 76. These small post hoc groups help locate costs. They do not predict performance for new workloads.

With an existing recipe and a new worker the first request took 5.63 ms for ordered and 5.55 ms for layouts at the median, with 89 wins in 174 pairs. Including worker creation gave 6.98 and 7.12 ms. Steady calls on the 87 native programs gave geometric mean speedups of 1.0038× and 1.0016× in opposite launch orders. The whole panel including fallback gave 1.0014×, with 354 wins out of 636. The unchanged native payloads and the small timing differences indicate little practical change to existing steady execution.

The nine external applications each ran six rounds with five calls per worker. All 270 calls per release used Python children. Outputs agreed. Ratios of ordered to layouts times had a geometric mean of 0.9942× on the first call (four wins) and 0.9937× on calls three through five (two wins). This sample shows no external coverage gain or speedup.

## When additional compilation pays for itself

The [three-request comparison](../.cache/layouts/types_timing.py) starts a new worker with a separate empty cache for each side and reverses launch order on a second pass. It checks the source digest, route and recorded Python result for every request. The first response includes worker creation. Each row reports cumulative elapsed time through that response. Paired savings are the median of differences, so they can differ from the difference of medians.

| Programs | Response | Pairs | Ordered median ms | Layouts median ms | Paired ms saved | Wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 116 newly reusable | 1 | 232 | 38.05 | 40.04 | −1.72 | 62 |
| 116 newly reusable | 2 | 232 | 68.69 | 41.73 | 26.85 | 228 |
| 116 newly reusable | 3 | 232 | 97.91 | 41.93 | 55.16 | 232 |
| All 234 | 1 | 468 | 38.67 | 39.74 | −0.77 | 183 |
| All 234 | 2 | 468 | 66.90 | 42.48 | 14.98 | 357 |
| All 234 | 3 | 468 | 94.96 | 42.77 | 20.72 | 364 |

A single request often costs more when it triggers useful compilation. For the 71 programs already reusable, median time through three responses was 42.03 ms and 41.98 ms. For the 47 remaining fallback programs it was 96.98 ms and 96.34 ms. Almost all the benefit came from applications that could now stay in the worker. Future admission work should measure plans that never execute again and separate them from plans that fail a guard.

The final focused run passed 105 tests, including two that deliberately supply inaccurate layout hints. These checks overlap the earlier runs. Both an absent hint and an overly permissive hint must leave write validation intact.

## Reproduction

Run from the checkout with both extracted releases available. The generated sources, reference records and comparison drivers under `.cache` are local study artifacts. Use new output names for additional runs.

```powershell
python -I -B tools/kernel_lab/profile_native_planning.py --baseline .cache/ordered/final --candidate .cache/layouts/final --output .cache/layouts/repeat-profile.json --require-retention
python -I -B tools/kernel_lab/profile_native_planning.py --baseline .cache/ordered/final --candidate .cache/layouts/final --inputs .cache/selection-study/sources --output .cache/layouts/repeat-selection.json --require-retention
python -I -B .cache/selection-study/check.py --run-root .cache/layouts --label repeat --compare ordered
python -I -B tools/kernel_lab/verify_native_release.py --baseline .cache/ordered --candidate .cache/layouts
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/ordered --candidate .cache/layouts --pairs 6 --repeat 2 --output .cache/layouts/repeat.json
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/ordered --candidate .cache/layouts --pairs 6 --repeat 2 --reverse --output .cache/layouts/repeat-reverse.json
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/ordered --candidate .cache/layouts --group all --pairs 4 --repeat 1 --output .cache/layouts/repeat-all.json
python -I -B .cache/external-whole/check_layouts.py --candidate .cache/layouts/final --out repeat-layouts.json
$env:PYTHONPATH = 'src'
python -B -m pytest tests/test_planning_profile.py tests/test_lift_differential.py
```

For the local timing drivers, preserve previous result files before rerunning. Run `python -I -B .cache/start-layouts/compare.py layouts 2` in both orders by appending `reverse` on the second run. Under `.cache/layouts`, use `summary.py` and `stages.py` for cold requests, `primed.py` for existing recipes, and `types_timing.py` followed by `cumulative.py` for the independent comparison. Run timing jobs serially.

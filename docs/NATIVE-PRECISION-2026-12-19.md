# Conditional helper arguments and exact mixed reductions

December 19, 2026 · Windows x64 · CPython 3.14.4

The portable build is in `.cache/precise/final`. The [dispatch release](NATIVE-DISPATCH-2026-12-18.md) is the baseline. The preliminary `.cache/precision` and `.cache/precision-preview` builds failed a separate arithmetic check and are unsuitable for use.

## What the compiler knows

```python
def add(target, item):
    target.append(item)

left = [1, 2]
right = [0.5, 1.5]
rows = ((1, left), (False, right))
row = rows[index]
add(row[1], count if enabled else -0.0)
print(left, right)
```

[Layout analysis](../src/recompyler/_stencil_products.py) follows each argument on a bounded evaluation stack. At a branch, it joins the possible owners and numeric kinds of each operand independently. It can propagate these facts through fixed fields, unpacking, selected arguments and returns of unchanged parameters. Common subrows are memoized. Unsupported operations discard stack facts. The analysis does not follow loop backedges. Its results guide storage allocation and never authorize an unchecked store.

The [lowerer](../src/recompyler/_stencil_compile.py) projects same-width immutable records with one checked index. It takes snapshots of numeric fields and keeps list references attached to their original allocations. Folded literals and computed rows can use the same selection logic. A scalar tag and payload travel together through reductions and output. Unknown layouts, stale projections, unsupported mutation or a failed runtime guard still transfer control to Python.

## Numeric semantics

Direct calls and eligible callbacks share the stream reducers. The existing fast scans remain available on homogeneous arrays. Mixed extrema compare strictly, so equal values retain the first type and zero sign. The [native helper](../tools/native_run.h) compares signed integers and doubles without rounding the integer first. It checks the range before truncating, compares integral parts and only then compares the fractional remainder on a tie. Its operands are checked as scalar slots by both the [dependency pass](../src/recompyler/_stencil_dependencies.py) and the launcher. Unordered comparisons can fall back.

The accumulator follows CPython's `builtin_sum_impl`. With an integer start, the first float is added with ordinary rounding. Later values use compensated addition while the fast path remains active. With a floating start, compensation starts immediately. A Boolean start takes the ordinary addition path. Empty input preserves the start value. Checked integer overflow goes to Python before output is committed.

A boundary sweep found a Windows-specific distinction that the initial frozen study missed. CPython reads a single integer or integer start through C `long`, but accumulates in `Py_ssize_t`. In the Windows x64 build these are 32 and 64 bits respectively. A wide integer before the first float exits the fast path for the rest of the reduction. Simply comparing the accumulated subtotal with the C `long` range gives the wrong answer.

```python
sum([2**31, -(2**31), 1e16, 1.0, -1e16])  # 0.0 on Windows
sum([2**30, 2**30, -(2**31), 1e16, 1.0, -1e16])  # 1.0 on Windows
```

The [boundary replay](../.cache/precise/bounds.py) checked 1,820 observations across seven expressions, with 1,793 reused results, seven native loads and 20 child calls. It covered both orders of comparison, neighboring doubles, integer limits, subnormals, computed infinity and NaN, typed starts and cancellation. The regression suites cover [conditional arguments](../tests/test_native_conditional_calls.py), [field projections](../tests/test_native_field_projection.py) and [mixed reductions](../tests/test_native_mixed_reductions.py).

## Observed coverage

The [frozen study](../.cache/precision-study/README.md) used 180 distinct scripts and eight inputs per script. The oracle digest is `df6bb2d07e100c8318a9c74aa739e3ec4f51773c47eb31d547655f7f6ed1cbec`. Both releases agreed on all 1,440 observations, including 152 expected errors and 28 errors after output. The checker compares exit status, complete stdout and either full successful stderr or the final error line. It does not compare whole tracebacks. All 48 unsupported control calls stayed on Python.

| Family | Programs | Dispatch reused | Precise reused |
| --- | ---: | ---: | ---: |
| Owner choice | 32 | 14 | 32 |
| Scalar choice | 20 | 13 | 20 |
| Record projection | 40 | 25 | 35 |
| Numeric fields | 10 | 10 | 10 |
| Reductions | 60 | 8 | 54 |
| Boundary cases | 12 | 0 | 9 |
| Unsupported controls | 6 | 0 | 0 |
| Total | 180 | 70 | 160 |

Reuse means at least one request reached the worker's reused route. All 282 previously reused calls retained that route. Of the original child calls, 94 became native loads and 524 became reused calls. On the earlier 234-program selection study, reuse rose from 197 to 209 without a loss. All 1,638 results matched, including 301 expected errors. These studies intentionally exercise the affected semantics. They do not estimate the fraction of arbitrary Python applications that will compile.

## Cost of planning and reuse

The [planner profile](../.cache/precise/profile-precise.log) retained all 79 previously accepted plans and added 81. Nine accepted baseline plans had never reached native execution on the study inputs. All 160 candidate plans reached reuse. The number of lowering attempts stayed at 174. Failed lowerings fell from 95 to 14. The sum of the per-program median planning times increased from 104.53 to 108.87 ms. This measures total planner work over the study, separately from application latency.

The [paired comparison](../.cache/precise/types_timing.log) used a new worker and empty cache per application and release, reversed the order on a second pass and checked routes and results against the replay. The first interval includes worker creation. Timings below are cumulative. The paired saving is the median of the individual differences. It can differ from subtracting the two medians.

| Programs | Through response | Pairs | Dispatch median ms | Precise median ms | Paired ms saved | Wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 90 newly reusable | 1 | 180 | 44.60 | 45.39 | −0.26 | 86 |
| 90 newly reusable | 2 | 180 | 80.32 | 47.81 | 32.44 | 180 |
| 90 newly reusable | 3 | 180 | 115.15 | 48.13 | 66.26 | 180 |
| All 180 | 1 | 360 | 44.63 | 45.07 | −0.30 | 168 |
| All 180 | 2 | 360 | 75.25 | 48.11 | 19.72 | 266 |
| All 180 | 3 | 360 | 106.93 | 48.47 | 43.19 | 271 |

The measured benefit comes from avoiding subsequent child launches. Among the 70 previously reusable programs, median paired savings through three responses were 0.31 ms, with 72 wins in 140 pairs. These measurements give no evidence of a broad first-request speedup.

The [external replay](../.cache/external-whole/precise.json) checked nine third-party applications across six rounds and five requests per round per release. All 270 responses per release passed. Every request still used a Python child. The geometric mean baseline-to-candidate ratio was 0.9740× for first calls and 0.9891× for calls three through five. These applications ran slightly slower in this sample. There was no external coverage gain.

## Release verification and reproduction

The [serial verifier](../tools/kernel_lab/verify_native_release.py) matched 477 outputs across 159 applications, all 168 function records and all 114 checks. Reuse stayed at 98 of 159. Of those 98 payloads, 93 were byte-identical. Each of the other five gained one slot and one instruction. The 23 measured Python planner files grew from 16,103 to 16,311 normalized lines. This count excludes the C comparison helper and tests.

The final focused launcher run passed 163 tests. To reduce peak memory, broader parallel test shards were stopped and the release checks were run sequentially. No complete full-suite result is claimed for this build. The name `precise` identifies the corrected release in the study logs. Use a new label and fresh output paths when repeating a study. Rebuild the frozen launcher and its runtime together.

```powershell
python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/dispatch --candidate .cache/precise
python -I -B .cache/precision-study/check.py --run-root .cache/precise --label replay --compare dispatch
python -I -B tools/kernel_lab/profile_native_planning.py --baseline .cache/dispatch/final --candidate .cache/precise/final --inputs .cache/precision-study/sources --baseline-requests .cache/precision-study/dispatch/requests.jsonl --candidate-requests .cache/precision-study/replay/requests.jsonl --require-retention --output .cache/precise/replay-plan.json
python -I -B .cache/precision-study/types_timing.py --candidate replay --output .cache/precise/replay-timing.json
python -I -B .cache/external-whole/check_precise.py --candidate .cache/precise/final --out replay-precise.json
```

The [ZIP](../.cache/precise/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `3d921803c20a87d26c95e3acb6cc0f36302c7f2143e51fc8aebbe9b4dfd8224c`. The [signature check](../.cache/precise/signatures.log) compared the measured planner files and the engine guide inside the archive with the checkout. The study scripts, binaries and machine-specific logs under `.cache` are local artifacts.

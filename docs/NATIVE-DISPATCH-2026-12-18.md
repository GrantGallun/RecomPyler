# Choosing an owner at runtime

December 18, 2026 · Windows x64 · CPython 3.14

The [layouts release](NATIVE-LAYOUTS-2026-12-18.md) is the comparison baseline. The portable build under `.cache/dispatch/final` contains the engine described here. The condition for selecting a representation depends on Python operations, ownership and possible writes. Source identities and recorded timings are used only by the offline comparison.

## What changed

```python
def edit(xs, value):
    xs.insert(0, value)

left = [9007199254740993, 4]
right = [-0.0, 2.5]
choices = (left, right, left)
selected = choices[index]
edit(selected, False)
print(left, right, selected is left)
```

The outer index chooses an existing object. Copying out a row would break identity and hide mutations. Coercing all elements to floating point would lose the integer. The compiler now makes two related decisions.

1. The [write analysis](../src/recompyler/_stencil_products.py) follows local aliases, simple choices, positional arguments and direct returns of unchanged parameters. It propagates possible writes to the source allocations. A bounded table shares summaries for calls with equal parameter kinds and breaks cycles. A hint can request tagged storage before the first alias escapes. The eventual store still checks its operands.
2. The [lowerer](../src/recompyler/_stencil_compile.py) binds the selected allocation and its layout together. An indexed product, a conditional expression, assignments on different branches and multiple helper returns can use the same binding operation. Compact owners use one word per element. Tagged owners use two. A private descriptor can point to either. The [dependency checks](../src/recompyler/_stencil_dependencies.py) allow this only in a closed standalone program. A descriptor with an unknown runtime layout cannot flow into a statically typed destination.

The same layout dispatch covers length, element reads, stores, edits, direct iteration and zip. Iteration checks the live length as it advances. A copy can materialize tagged pairs for independent storage or the output protocol. Immutable tuples of owners can be projected column by column using one checked ordinal. The compiler preserves exact types on arithmetic loop state where the loop header dominates its uses, including the empty traversal. A floating-point operand gives a fixed output type for supported arithmetic. This does not authorize changing addition order.

The scope is closed numeric programs. Arbitrary objects, indirect helper effects, unequal tuple shapes, mutable row replacement and some combinations of fixed mixed fields still need Python. Slot budgets, alias liveness, source validation and staged output checks remain active. A failing guard restarts the program in Python before publication.

## Avoided work

The [planner](../tools/_native_run.py) can validate the original statements and build an entry with a single CPython bytecode compilation when the declarations survive normalization. The [ordering pass](../src/recompyler/_native_order.py) reports when it changes the declaration environment. Changed captures, substitutions and lifted definitions still require separate validation. A driver-only generator rewrite can also use the original declaration code.

A literal numeric division or remainder by zero, or an invalid integer index into a fixed list or tuple literal, can prevent a successful result on every execution. The planner checks unconditional assignment values and eager call arguments at module scope. It validates the original program, then skips native lowering. The proof excludes skipped branches, unknown operands, starred expansions and string formatting. The [tests](../tests/test_native_unused.py) check the absence of backend calls and preserve diagnostics. This is independent of the order in which requests arrive. A single cold call gives no proof that a valid plan will never be reused.

The [offline profiler](../tools/kernel_lab/profile_native_planning.py) can now join a run to a verified JSONL request log by relative source name and digest. It checks the recorded result and the initial child route. Paired comparisons require the same argument sequence and expected results. The retention check also detects a lost reused call, even if the program still compiles and another call still reuses it. No request log enters the runtime.

## Planning and execution

Each planner timing sums per-program medians of three warm calls, excluding startup, imports, linking and execution. Counters were collected separately. The two generated studies include matching request logs. The fixed panel uses a separate launcher audit.

| Study | Version | Bytecode compiles | Lowerings | Plans | Reused programs | Planning ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Fixed 159 | Layouts | 166 | 106 | 87 | 87 | 184.53 |
| Fixed 159 | Dispatch | 145 | 106 | 98 | 98 | 197.92 |
| Representation 234 | Layouts | 296 | 228 | 191 | 187 | 170.48 |
| Representation 234 | Dispatch | 228 | 228 | 199 | 197 | 171.44 |
| Owner 178 | Layouts | 262 | 172 | 25 | 25 | 119.17 |
| Owner 178 | Dispatch | 173 | 172 | 161 | 161 | 155.91 |

Across these panels the planner avoided 178 of 724 AST compilations. Native lowering attempts were unchanged. The increase in successful plans reduced failed lowerings from 19 to 8 on the fixed panel. Overall planning time rose on all three panels. The generated representation study still has two plans that never executed natively, down from four. One passes a conditional value through a helper and the other changes arithmetic mode during a sum. Every accepted plan in the new owner study reached reuse.

## Correctness and retention

The [owner study](../.cache/dispatch-study/README.md) froze 178 programs and their isolated CPython 3.14.4 results before candidate testing. The oracle SHA-256 is `dba7fbf032ae55b51a2af7f16dc4811ffd49b135fd0571af0d73d32968fc1910`. Each program received eight inputs. The comparison checks status, stdout and successful stderr, or the final exception diagnostic when traceback frames differ.

| Program family | Programs | Layouts reused | Dispatch reused |
| --- | ---: | ---: | ---: |
| Scalar access | 30 | 9 | 26 |
| Identity and observation | 30 | 3 | 25 |
| Indexed mutation | 30 | 0 | 30 |
| Growth through a helper | 30 | 0 | 30 |
| Helper mutation | 40 | 13 | 40 |
| Boundary cases | 12 | 0 | 10 |
| Fallback controls | 6 | 0 | 0 |

All 1,424 requests matched, including 129 errors and 13 with earlier output. All 48 control requests ran through Python. The candidate used a child 420 times, loaded a native plan 158 times and reused a resident image 846 times. A [second stress test](../.cache/dispatch/sweep.py) matched 1,120 requests on 160 programs, including 103 exceptions. It varies assignment order, iteration, repeated references, edits, wide integers and signed zero. These generated cases measure support for constructs and give no estimate of typical application coverage.

The 159-program audit matched 477 outputs, 168 function records and 114 checks. All 87 previously resident programs retained byte-identical payloads. The earlier representation matrix gained ten reusable programs, with 131 unchanged payloads among the 191 retained plans. The owner study retained 19 identical payloads among its 25 prior plans. All previously reused calls stayed reusable in both matrices.

The six dynamic suites went from 505 to 513 reusable programs out of 636. Three row suites retained 128 of 207, 82 of 126 and 96 of 96. Effects stayed at 109 of 158, objects at 113 of 191 and alias exercises at 186 of 186. Handle count was 70 after 3,000 repeated calls.

Across overlapping tests, 42,207 candidate requests matched Python. The count comprises 7,034 dynamic, 4,845 row, 10,940 reduction, 2,533 application, 1,302 alias, 1,188 prior, 1,188 ownership, 1,760 loop, 607 terminal, 948 effect, 1,146 object, 1,404 join, 1,638 representation, 784 edit, 1,016 independent, 1,330 loop matrix, 1,424 owner and 1,120 stress requests. This excludes a separate 5,000-call product reload check.

Portable native test shards passed 2,739 tests with four expected failures. Additional runs passed 37 iteration composition, 36 client and protocol, 571 stencil and view tests with seven skips, and 28 CLI and packaging tests with 14 subtests. The final 91 focused checks overlap the main runs and include eight profiler checks, four covering observed reuse. See [owner tests](../tests/test_native_owner_dispatch.py), [helper tests](../tests/test_native_helper_writes.py) and [profiler tests](../tests/test_planning_profile.py).

## Build identity

- Archive SHA-256 `41389a38656c366846759328dbc3a246ff79652df03e98f2c0d529800a4f1c3c`
- Launcher SHA-256 `4c3c0a1c97c33109829ce7ee3bd9bd541bb0b93f7fc9ec0ab793b0c4f553eaca`

The archive passed integrity checks across 2,260 entries. Five planner files changed. The same 23 planner sources grew from 15,640 to 16,103 normalized lines and from 12,409 to 12,766 statements. Shared handling improved coverage and increased compiler size. The intermediate preview and development directories are excluded from release measurements. Rebuilding the frozen launcher alone leaves the entry script's cache signature stale. Use a complete build when comparing releases.

## Latency

The [cold comparison](../.cache/start-dispatch/compare.py) uses separate empty caches and new workers. Application and launcher order are reversed. The following table gives the median of paired differences, which can differ from the difference between the two pooled medians. The [summary](../.cache/dispatch/summary.py) resamples applications as clusters for the 95% intervals on relative savings.

| Measurement | Pairs | Layouts median ms | Dispatch median ms | Paired ms saved | Relative interval | Wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First response | 636 | 45.37 | 44.90 | 0.053 | −0.66% to 0.87% | 324 |
| Worker creation to first response | 636 | 47.43 | 46.92 | 0.105 | −0.73% to 0.84% | 328 |
| First response, previously native | 348 | 42.32 | 42.26 | 0.053 | −0.79% to 0.88% | 178 |
| First response, newly native | 44 | 49.20 | 47.52 | 0.031 | Small group | 22 |
| First response, continued fallback | 244 | 49.36 | 48.49 | 0.055 | −1.52% to 1.64% | 124 |

The data do not establish a general first-response improvement. The worker still starts Python on a cold miss. Moving more programs onto a reusable path changes subsequent requests.

The [steady comparison](../tools/kernel_lab/compare_native_latency.py) validates the expected route and output on every measurement. The speedup is the geometric mean across programs of the ratio of median request times, layouts divided by dispatch. Six pairs per program and two passes per order give the following results.

| Group | First order | Reverse order | First order wins | Reverse order wins |
| --- | ---: | ---: | ---: | ---: |
| 87 previously native | 1.0014× | 1.0035× | 528/1,044 | 535/1,044 |
| 11 newly native | 6.2004× | 6.2743× | 132/132 | 132/132 |
| All 98 native in either release | 1.2288× | 1.2328× | 660/1,176 | 667/1,176 |

The new applications share related patterns and account for almost all of the speedup. The median speedups across the 98 applications were 1.0027× and 1.0047×. The geometric mean for this group should not be extrapolated to new applications.

An additional pass covered all 159 programs, including the 61 that kept running in child processes. The geometric mean speedup was 1.1344× and the median was 1.0029×. Dispatch won 90 of 159 applications and 352 of 636 pairs. The 61 continued fallback applications had a 0.9897× geometric mean speedup, a small slowdown in this run.

With a saved recipe and a new worker, the 11 newly native programs improved from 41.27 to 9.00 ms at the first-response median, winning 22 of 22 pairs. Including worker creation gave 42.69 and 10.81 ms. The 87 already native programs gave first-response medians of 5.88 and 5.68 ms, with 95 wins out of 174. These figures exclude the cost of preparing the recipe.

All nine third-party programs still used Python children on every request. All 270 observations per release agreed. The geometric mean speedup across applications was 1.0192× on first calls with four wins and 0.9901× on calls three through five with three wins. These results show no clear external improvement.

## Cumulative cost of a newly reusable application

The [three-call comparison](../.cache/dispatch/types_timing.py) uses one new worker and empty cache per program and release. It alternates launch order, reverses the order on a second pass and checks the recorded route and Python result for each call. Time starts before worker creation and excludes the time spent checking the previous response.

| Group | Through response | Pairs | Layouts median ms | Dispatch median ms | Paired ms saved | Wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 136 newly reusable | 1 | 272 | 39.18 | 40.62 | −1.21 | 100 |
| 136 newly reusable | 2 | 272 | 70.62 | 42.66 | 28.55 | 267 |
| 136 newly reusable | 3 | 272 | 100.83 | 42.81 | 57.95 | 271 |
| All 178 | 1 | 356 | 39.14 | 40.47 | −0.97 | 135 |
| All 178 | 2 | 356 | 69.93 | 43.11 | 26.55 | 305 |
| All 178 | 3 | 356 | 99.47 | 43.32 | 55.07 | 311 |

These results depend on making another request for the same program. They support measuring the two costs separately. They do not justify predicting future calls from the program name or switching off compilation universally on the first call.

## Guaranteed failures and live controls

A separate [literal-error comparison](../.cache/dispatch/literal.py) generated 21 scripts that cannot complete and 21 input-dependent controls. Each script ran five times per release. All 210 candidate requests matched isolated CPython, in addition to the earlier differential count. On guaranteed failures the baseline attempted 21 lowerings and produced 18 plans, none of which executed natively. Dispatch attempted zero lowerings and produced zero plans. All 105 failing calls per release used children. On the controls all 21 plans were byte-identical, and each release recorded 39 child, nine native and 57 reused calls.

This experiment intentionally loses plans that can never succeed. The profiler's strict plan-retention check was used on the three ordinary panels. The separate error experiment instead requires retention of all valid controls and checks the actual failure results. A preliminary host-only packaging test required a compiled initializer absent from the source checkout. Both package tests passed after building that initializer in a private copy, leaving the checkout untouched.

## Reproduction

From the checkout, keep the extracted [layouts](NATIVE-LAYOUTS-2026-12-18.md) and dispatch releases under separate directories. The `.cache` paths below are local study artifacts. Choose new output names for another run. Avoid changing any published reference records.

```powershell
python -I -B tools/kernel_lab/verify_native_release.py --baseline .cache/layouts --candidate .cache/dispatch
python -I -B .cache/dispatch-study/check.py --run-root .cache/dispatch --label repeat --compare layouts
python -I -B tools/kernel_lab/profile_native_planning.py --baseline .cache/layouts/final --candidate .cache/dispatch/final --require-retention --output .cache/dispatch/repeat-plan.json
python -I -B tools/kernel_lab/profile_native_planning.py --baseline .cache/layouts/final --candidate .cache/dispatch/final --inputs .cache/dispatch-study/sources --baseline-requests .cache/dispatch-study/layouts/requests.jsonl --candidate-requests .cache/dispatch-study/repeat/requests.jsonl --require-retention --output .cache/dispatch/repeat-owners.json
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/layouts --candidate .cache/dispatch --pairs 6 --repeat 2 --output .cache/dispatch/repeat-paired.json
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/layouts --candidate .cache/dispatch --pairs 6 --repeat 2 --reverse --output .cache/dispatch/repeat-reverse.json
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/layouts --candidate .cache/dispatch --group all --pairs 4 --repeat 1 --output .cache/dispatch/repeat-panel.json
python -I -B .cache/external-whole/check_dispatch.py --candidate .cache/dispatch/final --out repeat-dispatch.json
```

Run the same input and request commands with `selection-study` for the 234-program comparison. Request records should contain one source-relative case name, SHA-256 digest, argument, expected and observed results, route and success flag per line, in request order. Keep the release manifest with each log. The profiler validates source and result consistency but cannot authenticate which executable produced a user-supplied trace.

For cold requests run `python -I -B .cache/start-dispatch/compare.py dispatch 2` and repeat with `reverse` appended. Under `.cache/dispatch`, use `summary.py` for cold results, `primed.py` for existing plans, and `types_timing.py` followed by `cumulative.py` for the new owner study. Save previous timing files before repeating these local drivers. Run the timing jobs serially.

Use the portable interpreter with pytest and set `RECOMPYLER_TEST_LAUNCHER` to its sibling bundle's `recompyler.exe`. The focused suite covers `tests/test_native_owner_dispatch.py`, `tests/test_native_helper_writes.py`, `tests/test_native_unused.py` and `tests/test_planning_profile.py`.

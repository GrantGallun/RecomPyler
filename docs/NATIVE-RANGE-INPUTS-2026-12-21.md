# Range arguments in native numeric loops

December 21, 2026. Parent [Gate48 live](NATIVE-SHIFT-AND-INTEGRATION-2026-12-21.md). Windows [Range49 package](../.cache/range49/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `99320e5089f2f4f40665207a6a5bb42a16f6c6a4703057b6e238aeccbb9332bb`. [Build](../.cache/range49/build.log) and [source manifest](../.cache/range49/source-state.json).

## Finding

The [longer ordinary comparison](../.cache/repeat48/repeat.log) ran four executables in changing order for 24 repeats after the first launch. The four short generators measured 0.994× Gate48 vs TrainReach in wall time and 1.003× in process cycles. This did not reproduce the earlier ten percent difference. Two examples, product and longest, consistently spent about three milliseconds compiling a function on every run without registering any native hits. Both pass a range object to a function that reduces a generator. Lists and tuples already had guarded layouts. The argument dispatcher classified ranges with buffer exporters and then failed the buffer guard.

## Shared implementation

The [compiler](../src/recompyler/_stencil_compile.py) uses the same checked stepped loop for ranges built in a function and ranges supplied to it. The existing numeric alternatives retain priority and their eight-entry budget. Spare entries can now specialize iterated columns for ranges, including mixed zip inputs and scalar parameters. Lowering starts again from the same decoded instructions so a range can never be mistaken for a data pointer. Repeated loads copy the cursor and bound. The existing length calculation, overflow checks and builtin binding guards remain active.

The [adapter](../src/recompyler/ir/_typed_stencil_rt.h) and [indexed views](../src/recompyler/ir/_indexed_view.h) share extraction from an exact CPython range with a compact iterator. The three-word argument contains the initial value, an exclusive bound and the step. A signed 32-bit start, step and nonnegative count give a provably representable signed 64-bit bound even when the last step passes the original stop. Native iteration uses constant input storage. An iterator object can be allocated at entry. No list of elements is created.

The exact type and compact representation must match on every call, including after cache restoration. Huge ranges, unsupported layouts, arithmetic overflow and non-builtin iterables can use Python. An empty floating-point sum falls back to preserve the integer zero. No layout is evicted to add a new one. A full table can still miss a legal input combination. These changes affect the ordinary hosted compiler. They do not remove the Python interpreter from launch.

## Process measurements

The [driver](../.cache/range49/timings.py) compares stock Python, Gate48, bundled Python and Range49 in eight counterbalanced orders. Every trial opens a fresh cache and runs three separate processes without statistics. Each process tree drains before the next run. All [1,056 launches](../.cache/range49/timings.json) matched output. The table shows geometric means of per-program median milliseconds. Repeat averages the two populated-cache foreground times within a trial. Sequence includes all three launches and background completion.

| Programs | Metric | Stock | Bundled | Gate48 | Range49 | Range49 wins vs Gate48 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Two small reductions | Fresh | 15.75 | 14.84 | 20.45 | 21.95 | 2/16 |
| | Repeat | 17.07 | 15.39 | 21.09 | 18.57 | 15/16 |
| | Sequence | 51.24 | 51.59 | 63.53 | 59.12 | 14/16 |
| Five independent reductions | Fresh | 29.78 | 27.85 | 39.03 | 30.59 | 31/40 |
| | First through worker exit | 29.82 | 27.88 | 81.64 | 46.39 | 29/40 |
| | Repeat | 29.91 | 27.88 | 34.90 | 18.28 | 38/40 |
| | Sequence | 91.12 | 84.54 | 172.67 | 91.97 | 38/40 |
| Four controls | Fresh | 15.93 | 14.97 | 22.10 | 21.69 | 18/32 |
| | Repeat | 15.50 | 14.20 | 16.78 | 17.15 | 16/32 |
| | Sequence | 47.35 | 45.55 | 56.95 | 56.08 | 18/32 |

The five programs cover negative strides, unequal zipped ranges, two traversals plus length, filtered minimum and mixing ranges with lists. [Mean repeat speedup](../.cache/range49/timings.log) was 1.91× against Gate48 and 1.64× against stock Python. Repeat cycles improved in all 40 pairs. The full sequence still lost slightly to stock and more to bundled Python. A control using a locally constructed range regressed from 17.07 to 20.42 ms. In a [longer repeat](../.cache/range49/repeat.log) it measured 16.19 and 16.04 ms respectively. The small reductions each won 22 of 24 paired repeats against Gate48. They remain slower than stock at this scale.

## Correctness and integration

The [semantic controls](../.cache/range49/cases.json) use a separate diagnostic pass. Gate48 recorded no hits for the two small reductions. Range49 recorded 32 of 32 repeat calls for product. The shorter 27-call example recorded 11 after the monitoring threshold, with a reused stencil. Across seven consecutive launches of one changing program, the cache accepted descending ranges, lists, tuples and floats, declined a range starting above 2⁷⁵−1, and resumed all 33 calls on the next compact input.

The [new tests](../tests/test_stencil_range_inputs.py) exercise output types, errors, overflow, callbacks, repeated traversal, zip order, three-slot validation and live cache recovery. [434 packaged checks](../.cache/range49/packaged.log) and [320 indexed and reduction checks](../.cache/range49/indexed.log) passed. The [15 focused checks](../.cache/range49/rangefinal.log) include the final cache test added after the build. The independent [differential driver](../.cache/range49/verify.py) tried 65 function forms. It [compared](../.cache/range49/verify.log) 7,434 calls on the 63 compiled forms, with 4,439 native range hits on 62 forms. Exact value, type or exception matched Python. These are targeted tests.

The [serial audit](../.cache/range49/audit.log) used Gate48 live and `.cache/parity-1215/fixtures`. All 477 outputs, 168 function records and 114 checks matched. All [37 opcode cases](../.cache/range49/opcodes.json) retained reuse. The general worker panel stayed at 151 of 159. No extra standalone application coverage is claimed.

[Patch](../.cache/range49/range-inputs.patch) SHA-256 `c4d6782d221c8fe5f07833baa381014ed4f917ce13dcfe228138d61a0255ea0a`. The [integrator](../.cache/range49/integrate.py) verified the Gate48 source and package, saved the [original files](../.cache/range49/previous.zip), applied the four compiler files and one new test and [checked](../.cache/range49/applied.log) all 302 release inputs. After rebuilding the shared adapter, [427 tests](../.cache/range49/shared.log) passed. The distribution remains the audited ZIP built from the matching private stage. [Shared input list](../.cache/range49/shared-inputs.json) includes the new test.

[192 additional launches](../.cache/range49/post.log) against that distribution reproduced repeat improvements on all four rechecked programs. Fresh and repeat times below are foreground milliseconds. The two shorter cases lost cold.

| Program | Fresh Gate48 | Fresh Range49 | Repeat Gate48 | Repeat Range49 |
| --- | ---: | ---: | ---: | ---: |
| Product | 20.81 | 22.21 | 18.72 | 16.90 |
| Backwards | 49.35 | 35.25 | 47.97 | 16.73 |
| Paired | 38.04 | 30.72 | 39.24 | 16.55 |
| Mixed | 20.02 | 23.62 | 18.80 | 16.30 |

Next check the delay before a newly observed range can run natively. Compare the existing call threshold against actual iteration counts. Test large unused ranges, short-circuit returns, short zipped peers, generator side effects and later type changes before using an input extent to make a training decision. Check whether the filtered example still spends time compiling a redundant generator resume. Keep the separate investigation of the eight remaining child programs open.

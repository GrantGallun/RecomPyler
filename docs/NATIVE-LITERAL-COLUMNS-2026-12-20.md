# Long numeric list literals and delayed constants

December 20, 2026

The [record projection checks](NATIVE-RECORD-PROJECTIONS-2026-12-20.md) found ten safe cases with long identity columns. The [initial trace](../.cache/listbound/longlit_before.log) isolated two separate restrictions. A 41-element list reached depth-one LIST_APPEND while extending an empty list with the equivalent constant tuple worked. At 154 elements both forms failed.

## Shared lowering

The [compiler](../src/recompyler/_stencil_compile.py) now accepts a fresh BUILD_LIST 0 followed by consecutive constant loads and LIST_APPEND 1 instructions. Each operand passes through the existing scalar type and range checks. The temporary builder requires straight-line loads and appends with no incoming joins. At the end of the run it passes the evaluated fields to the same literal builder as BUILD_LIST and LIST_EXTEND. The array constructor keeps its conversion rules. Comprehension appends at other depths keep their own evaluation order.

[Six cases](../.cache/listbound/longlit_after.log) then reached native planning. The four longer columns still exceeded the physical slot limit. The [standalone allocator](../src/recompyler/_stencil_dependencies.py) now retries a failed assignment once. It delays integer and floating constants to the first read or overwrite of their destination. It leaves implicit operands and pinned slots alone and flushes pending definitions before a jump, a jump target, a return or a deoptimization. Block lengths and jump indices remain stable. It computes liveness and checks overlap again. A successful first allocation skips this work.

[All ten plans](../.cache/listbound/longlit_packed.log) now fit, including the four previously rejected long columns at 23 to 27 slots. A 154-element standalone list with mutation and repetition uses 15 slots and two arrays. [All ten programs](../.cache/listbound/longlit_tails.log) matched stock on fresh native runs and again with the executable alone. The first diagnostic harness imported an older fixture module that reset the executable path. The rerun sets and reports the current executable after all imports.

## Verification

The [offline inventory](../.cache/listbound/longlit_rescan.log) still accepts 135 of 159 pinned programs with all 135 recipe hashes unchanged. The [seven most recent additions](../.cache/listbound/longlit_check.log) matched pinned output hashes with fresh and populated caches. The [private worker](../.cache/listbound/longlit_worker.log) reproduced all 37 additions since Entryproof with a child request, a native request and two reused requests each. Three recovery cases returned to the existing recipe after a child fallback. [IndexError and wide arithmetic](../.cache/listbound/longlit_replay.log) replayed correctly on both launches.

The [independent runs](../.cache/listbound/longlit_independent.log) matched stock on all 147 launches of 49 sources, including 104 native and 43 Python executions. Widths ranged from 29 to 253. The [sources](../.cache/listbound/longlit_cases.py) cover distinct integers, negative zero, booleans, list mutation after repetition, conditional writes, out-of-range constants and division by zero. The shortest division case replayed in Python on a zero denominator and reused the recipe with valid inputs. A 253-element list of distinct signed integers followed by a range loop still runs out of virtual slots before physical packing can help.

### Scalar programs

The retry also applies to scalar code. [Disabling the retry](../.cache/listbound/longlit_flat.log) prevented planning for six straight-line integer, floating and conditional expressions with 128 or 131 distinct additions. With the retry, each used four slots, one argument and zero arrays. The [two-build comparison](../.cache/listbound/longlit_flows.log) matched stock 64 times across eight sources, two distributions and four argument values per source. The prior build used Python throughout. The candidate completed 20 launches natively, replayed four overflow cases in Python and reused the same plans afterward. Two loop variants still required Python because the constants cannot move past the loop header under the block rule. [Separate sequences of augmented assignments](../.cache/listbound/longlit_scalar.log) still hit the bytecode eligibility check.

### Regression checks

Five new positive cases [failed on the old code](../.cache/listbound/longlit_baseline.log) while the exception control passed. The initial slot tests also expected rejection in three cases where an unused constant load occupied the last available word. [Inspecting the packed rows](../.cache/listbound/longlit_edits.log) showed that the helper consumed 13 before the write of 5. The [updated tests](../tests/test_native_run.py) preserve the original rejection with the retry disabled, check the packed operand and instruction order, then insert a jump and require rejection again. The [allocator tests](../tests/test_native_literal_columns.py) also require simultaneous live outputs to retain distinct words.

| Checks | Passed |
| --- | ---: |
| [Literal columns and allocation](../.cache/listbound/longlit_unit.log) | 8 |
| [Literal execution and exceptions](../.cache/listbound/longlit_literals.log) | 6 |
| [Slot reuse](../.cache/listbound/longlit_slots.log) | 6 |
| [Paired floating state](../.cache/listbound/longlit_floats.log) | 5 |
| [Array construction and guards](../.cache/listbound/longlit_arrays.log) | 19 |
| [Hosted list tests](../.cache/listbound/longlit_host.log) | 22 |
| [Admission](../.cache/listbound/longlit_admit.log) | 22 |
| [Record setup](../.cache/listbound/longlit_record.log) and [execution](../.cache/listbound/longlit_live.log) | 33 |
| [Reference scans](../.cache/listbound/longlit_tests.log) | 27 |

## Build and limits

The [isolated adapter](../.cache/listbound/longlit_adapter.log) and frame provider were built together. An initial stage caught a different provider in the seed distribution. Copying the matching provider into the diagnostic distribution restored the expected [compiler digest](../.cache/listbound/longlit_stage.log). The [frozen modules](../.cache/listbound/longlit_freeze.log) and [launcher](../.cache/listbound/longlit_link.log) are in `.cache/listbound/longlit/dist`. The launcher used /Od.

Jobs ran serially at idle priority with a 1% CPU cap and a configured 64 MiB Windows job limit. The first [admission run](../.cache/listbound/longlit_readmission.log) reported 64.68 MiB peak and hit MemoryError in its isolated subprocess. A [separate bytecode compilation](../.cache/listbound/longlit_stdlib.log) let the unchanged checks pass on retry. No production build, release, timing run or residency panel ran.

The [remaining 24 refusals](../.cache/listbound/longlit_remainder.log) are unchanged. Investigate repeated materialization of ordinal constants before virtual allocation and higher-order argument binding in spectral. Keep loop edges and implicit helper operands protected. Recheck [Entryproof’s inlined returns](NATIVE-INLINE-RETURNS-2026-12-20.md) first when production work resumes. [Four incorrect results](../.cache/listbound/longlit_returns.log) still reproduce on that release and all six match on this diagnostic build. Complete the full serial audit, independent variants, stock and bundled process comparisons, and prior-release comparisons with empty and populated caches. Measure native completions, worker residency and background drain separately.

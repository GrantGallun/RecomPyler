# Numeric column layout and slot intervals

December 20, 2026 · Windows x64 · Diagnostic build

The [159-source scan](../.cache/listbound/prefixfill_rescan.log) checked all pinned source hashes. The candidate reproduced every one of the [139 prior recipes](NATIVE-COLLECTED-CYCLES-2026-12-20.md) byte for byte. Twenty programs still require a child or Python fallback. Production residency and whole-process speed remain open.

The [earlier literal work](NATIVE-LITERAL-COLUMNS-2026-12-20.md) left a 253-element distinct column followed by a range loop outside the native path. The [prior trace](../.cache/listbound/prefixfill_prior.log) reached all 512 virtual slots before allocating the loop. Each missing integer ordinal cost a virtual slot and a constant instruction. The [candidate](../.cache/listbound/prefixfill_pressure.log) compiles the same program to 524 instructions, one array and 13 physical slots. The limits remain unchanged.

## Shared mechanisms

The [slot allocator](../src/recompyler/_stencil_dependencies.py) takes one forward and one backward pass over the live and written slot masks. The first appearance in each direction identifies an interval endpoint. It still includes dead writes, reserves pinned words, spans gaps and uses descending slot order to break ties at the same instruction. The analysis of branch and loop successors is unchanged.

[Isolating the interval change](../.cache/listbound/prefixfill_endpoints.log) preserved all 159 pinned decisions and 49 independent column recipes. On the 49 programs, the old traversal visited 681,753 individual slot bits. The two passes visited 12,530. Across the pinned set, visits fell from 17,778 to 624. All 350 generated mask comparisons agreed on start order, start positions and end positions. These counts measure work inside interval extraction only.

The [numeric column constructor](../src/recompyler/_stencil_compile.py) compares layouts when a separate index for every item could exceed the physical slot budget. It uses the same existing fill, indexed store and checked append operations for list literals, tuple extensions and typed array seeds. Fields are already evaluated. Matching by slot keeps positive and negative zero distinct.

For a prefix of length *k*, each corrected item costs a store plus a constant load if its ordinal has no slot yet. The suffix costs one append per item. The prefix length can also need a constant. A linear scan accumulates the saved cost for each possible fill slot and keeps the highest saving at each position. It prefers the longest prefix on equal total row counts. The old full-length fill with the first item is among the candidates. This minimizes local row count in this family. Subsequent columns can use a different set of existing constants, and an append may cost more than a store.

## Independent comparisons

The [source generator](../.cache/listbound/prefixfill_study.py) produced 84 programs with repeated, sparse, distinct, paired and mixed-pattern columns. The [old planner](../.cache/listbound/prefixfill_prior.log) accepted 62. The [candidate](../.cache/listbound/prefixfill_study.log) accepted 72. All previous plans survived. Ten kept identical bytes and 52 changed.

| Total over 52 changed programs | Previous | Candidate |
| --- | ---: | ---: |
| Instructions | 24,387 | 15,700 |
| Payload bytes | 686,956 | 443,720 |
| Declared slots | 1,521 | 2,111 |

The 253-item sparse example fell from 531 instructions to 32. It went from 15 slots to 30 because the smaller layout fit without triggering physical packing. The [launcher](../tools/native_run.h) uses a fixed-size slot array. Smaller payloads alone do not demonstrate reduced memory or faster execution.

## Checks and remaining limits

- The [two-build comparison](../.cache/listbound/prefixfill_compare.log) ran all 84 sources with three arguments on each executable. All 504 results matched stock Python. The candidate ran 216 launches natively and 36 in Python. The prior build ran 186 natively and 66 in Python. Successful native cases used the full distribution once and a copied executable alone twice.
- The [49 earlier sources](../.cache/listbound/prefixfill_independent.log) matched 147 times, including 107 native executions and 40 fallbacks. [Ten record projection cases](../.cache/listbound/prefixfill_tails.log) matched twice each. [Eight typed array variants](../.cache/listbound/prefixfill_typed.log) matched 40 times across both import forms, including failed bounds checks and reuse.
- [Twelve pinned sources](../.cache/listbound/prefixfill_check.log) matched their expected output hashes on fresh and standalone launches. The [private worker](../.cache/listbound/prefixfill_worker.log) matched 52 selected sources on child, native and two reused requests each. Three recovery controls also passed. These checks do not measure residency on the complete panel.
- The [first admission run](../.cache/listbound/prefixfill_admit.log) hit MemoryError while the child compiled source. [Precompiling the two edited modules](../.cache/listbound/prefixfill_stdlib.log) allowed the unchanged suite to pass under the same limit.
- One [indexed test](../.cache/listbound/prefixfill_indexed.log) failed its return-code and stdout comparison. The run reported 64.95 MiB peak with a configured job limit of 64 MiB. Its captured statistics show a cold Python path. The cause remains unresolved. The [same function in isolation](../.cache/listbound/prefixfill_exact_utf8.log) passed 32 comparisons, the unchanged four-test group passed on retry and [twelve loop variants](../.cache/listbound/prefixfill_joins.log) matched in 108 checks. Retest during production validation.
- [Predicate returns](../.cache/listbound/prefixfill_returns.log) matched in all six candidate executions. Entryproof still produced four incorrect results. Keep the [inline return regression](NATIVE-INLINE-RETURNS-2026-12-20.md) first in the next production check.

### Focused suites

The [initial tests](../.cache/listbound/prefixfill_initial.log) failed in six new cases. The [allocator tests](../tests/test_native_literal_columns.py) compare the chosen layout with exhaustive enumeration for 2,187 combinations of value sequences and available ordinal constants. The [launcher tests](../tests/test_native_run.py) check signed zero, alias mutation, Boolean formatting, large typed arrays and recovery from out-of-bounds indexing.

| Focused suite | Passed |
| --- | ---: |
| [Column layouts and slot intervals](../.cache/listbound/prefixfill_final_unit.log) | 14 |
| [Literal execution](../.cache/listbound/prefixfill_final_literals.log) | 11 |
| [Slot packing](../.cache/listbound/prefixfill_slots.log) | 6 |
| [Array guards and constructors](../.cache/listbound/prefixfill_arrays.log) | 19 |
| [Floating reductions](../.cache/listbound/prefixfill_floats.log) | 17 |
| [Scan layout](../.cache/listbound/prefixfill_scans.log) | 40 |
| [Admission](../.cache/listbound/prefixfill_readmit.log) | 22 |
| [Hosted lists](../.cache/listbound/prefixfill_host.log) | 22 |
| [Indexed reads](../.cache/listbound/prefixfill_reindexed.log) | 4 |
| [Record layouts](../.cache/listbound/prefixfill_record.log) | 29 |
| [Record execution](../.cache/listbound/prefixfill_live.log) | 4 |
| [Reference scans](../.cache/listbound/prefixfill_tests.log) | 38 |
| **Total** | **226** |

## Next work

The [refusal trace](../.cache/listbound/prefixfill_next.log) isolated two separate follow-ups. The array seeds in the study used a combined import, which the admission check declines. The same arrays with separate supported imports passed. Investigate normalizing groups of independent imports before admission, keeping alias, shadowing and dependency checks. Four other pinned programs compile after replacing their final digest observation and removing the related import. Those probes change the source and count as zero new native plans. Confirm module origin, binding and exact buffer semantics before attempting any standard-library substitution.

The [reduced distribution](../.cache/listbound/prefixfill_stage.log) uses `.cache/listbound/prefixfill/dist` and the matching [frame provider](../.cache/listbound/prefixfill_pfhost_frame.log) and [adapter](../.cache/listbound/prefixfill_pfhost_adapter.log) in `.cache/listbound/pfhost`. It has [55 frozen modules](../.cache/listbound/prefixfill_freeze.log) and an [/Od launcher](../.cache/listbound/prefixfill_link.log). The checks ran serially at idle priority with a 1% CPU cap. Reserve a new scratch prefix for the next build. Full serial audit, independent production variants and cold and populated whole-process comparisons against stock, bundled Python and prior releases are outstanding. Track child completion, native execution, residency and background drain separately.

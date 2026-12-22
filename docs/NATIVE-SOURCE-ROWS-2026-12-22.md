# Nested integer sequences before Python startup

December 22, 2026 · Rows92 · [previous release](NATIVE-STREAM-HELPERS-2026-12-22.md)

[Windows release](../.cache/rows92b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `7a93518f6e426eb0da4bc3e76237bee1df28322cfeba41bfbcae2a80a40df1a9`. [Source manifest](../.cache/rows92b/source-state.json) and [integration patch](../.cache/rows92b/rows.patch) SHA-256 `3c4458912d7f8c408b130a88c1f8db7596bdac209ffadb90c37c2e93d223fc71`. The verified directory ends in b. The working tree includes uncommitted changes on `perf/refinement` at `9e14059ab316e4c38e80641c87c687e642a62602`. Use the manifest to identify this build.

## Diagnosing the gap

The [previous trace](../.cache/helpers91b/next.log) identified 31 nested construction cases with 851.49 ms between first and second launches. The reader stopped at the first `for` even when it belonged to an inner expression. A balanced scan and a read-only row representation [admitted two more programs](../.cache/rows92/initial.log). The next barriers included iterating over an existing row and passing a range by name. [Sharing iteration](../.cache/rows92/sequences.log) admitted nine additional programs in offline planning. The [empty-cache test](../.cache/rows92b/empty.log) checked every pinned source independently with the executable alone. It confirmed 31 of 159, up from 20, with no losses. [All 159](../.cache/rows92b/routes.log) also ran from populated caches without the packaged runtime.

## How it works

The [source reader](../tools/native_source.h) emits the existing checked instructions and calls into private sequence storage. No new opcodes or serialized plan fields are needed. The launcher ABI includes the changed headers, so a previous image keeps its own recipe identity.

* A nested comprehension needs freshly constructed integer rows. Before reusing a row's scratch allocation, copy its values into one private array and append its endpoint to an offsets array. The outer sequence contains row numbers. Reset both backing arrays on the first actual iteration. An empty outer range has no accessible row number. Integer offsets remain valid when arrays grow.
* Indexing or iterating produces a view of the selected row. Check negative indices against its own length before adding the base offset. Nested unit slices translate, clip and compose with the captured bounds. An out-of-row access must replay even if the adjacent row has an element at that address. Ordinary owner loads remain checked. The same view proof applies to slices of flat sequences.
* A repeated table captures its count, logical length and period before later assignments. Nonpositive counts suppress the body. Ordinary iteration uses an index within the original period. A closed loop can traverse one period when its only write to an existing binding is a final top-level integer addition and the accumulator is absent everywhere else. Multiply each contribution by the count using checked arithmetic. Reject this optimization for other live writes, earlier uses, loop-carried state or a nested final update. Local calls have private frames. Arithmetic overflow can replay before output.
* Direct generator sums consume checked scalar elements as produced. A constructor transforms a private copy when given an existing iterable. A named range stays distinct from a list, so multiplying a range still fails. Bound the span of materialized lazy ranges. A larger span, a non-unit slice, mutation, escaping row identity or an unproven binding may require the packaged planner.

## Why the first build was excluded

An [oversized cached repeat](../.cache/rows92/verify.log) printed 10¹⁸ on the first experimental build. Both stock and Helpers91 raised MemoryError. A machine integer can represent this length even when the pointer table cannot exist. The revised source reader shares the [private sequence limit](../tools/native_sequences.h) of 1,048,576 items. Beyond that length it replays instead of returning a virtual result. The [packaged check](../.cache/rows92b/memory.log) required an error with empty stdout and then recovered on a smaller input. The [regression tests](../tests/test_native_source.py) cover the limit itself, one beyond it, an impossible size, zero and recovery. The executable alone cannot provide Python fallback.

## Correctness and reproducibility

The [independent sweep](../.cache/rows92b/variants.py) combined four data constructions, seven row expressions and six accumulator bodies. It used positive, zero, negative and changed counts. [All 168 programs](../.cache/rows92b/variants.log) went from four child requests each to native, reused, reused, reused. Another 28 programs covered index boundaries, division, invalid expressions, changing live state, mutation and fallback. The 196 boundary requests included 126 reused results, 24 other native completions and 46 child runs on Rows92. Across 868 requests per release, status, stdout and the final diagnostic line matched stock. Successful main cases used stock execution in the harness and boundary cases used independent stock processes. The sweep does not compare complete tracebacks.

* [Source tests](../.cache/rows92b/focused.log) passed 123. [Independent launches](../.cache/rows92b/positive.log) covered 280 fresh and isolated repeat pairs. The executable-only run also covered 120 changing-argument pairs and relocation.
* [Prior versions](../.cache/rows92b/cross.log), [cache publication and eviction](../.cache/rows92b/ownership.log), [standalone workers](../.cache/rows92b/standalone.log) and [dependency shadowing](../.cache/rows92b/shadow.log) passed. The [packaged planner comparison](../.cache/rows92b/payloads.log) retained all 159 recipe bytes or refusals. The new path runs earlier in the launcher.
* The [source check](../.cache/rows92b/source_check.log) compared all 308 packaged sources. The [archive comparison](../.cache/rows92b/members.log) checked membership against Helpers91, generated artifacts and extension timestamps. [Identity checks](../.cache/rows92b/identity.py) included the compiler stamp, adapter, recipe ABI and a simulated target change.
* The [serial audit](../.cache/rows92b/audit.log) matched 477 outputs and all 168 function observations. Five control groups passed. The [opcode panel](../.cache/rows92b/opcodes.json) preserved reuse on 37 cases. [Verification](../.cache/rows92b/verify.log) compared every worker history to the independently observed empty-cache launches and all 2,306 archive files to the extracted build.
* [Staged tests](../.cache/rows92b/stage.log) passed 2,226. The [integrated selection](../.cache/rows92b/shared.log) passed 1,050. The [staged](../.cache/rows92b/stage-backend.log) and [integrated](../.cache/rows92b/shared-backend.log) backend runs each passed 122. The [historical set](../.cache/rows92b/historical.log) still had 27 passes and 11 failures. The failing IDs matched [Helpers91](../.cache/helpers91b/historical.log). They remain unresolved.
* [Integration](../.cache/rows92b/integrate.py) verified the Helpers91 baseline, both changed headers and the test file before applying the patch. Previous source and generated files are preserved in the local evidence directory. The [refresh](../.cache/rows92b/refresh.py) matched three generated outputs to the archive. All 318 inputs matched the integrated working tree.

The [cross-corpus matrix](../.cache/rows92b/checkmatrix.log) retained all 159 pinned, 32 upstream and 64 mixed reuse histories in the sense that every program still reused native code. The 11 additional pinned and five additional fixed examples now start natively. Fixed executable-only starts rose from four to nine. None of the 32 upstream or 32 changing-input programs started this way. All 256 mixed answers matched stock. The upstream scripts still omit 21 tracked operation targets.

## Whole processes

The [newly admitted group](../.cache/rows92b/addedpost.log) and [independent examples](../.cache/rows92b/post.log) used four rotating orders before integration and their reversals afterwards. Each implementation ran twice in its own fresh directory in each order. RecomPyler used `run --native`. Pinned sources and stdout matched their hashes. The independent scripts matched stock. These are median fresh / repeat foreground milliseconds, excluding any time until remaining child processes exit.

| Newly admitted | Stock | Helpers91 | Bundled Python | Rows92 |
|---|---:|---:|---:|---:|
| constant_slice | 203.35 / 203.72 | 29.86 / 8.76 | 242.21 / 253.93 | 11.49 / 5.23 |
| gather_128 | 89.81 / 90.21 | 38.25 / 17.74 | 100.18 / 97.98 | 10.60 / 5.18 |
| gather_3 | 234.78 / 227.33 | 45.81 / 23.43 | 230.17 / 232.84 | 11.07 / 5.07 |
| gather_32 | 98.92 / 97.38 | 42.62 / 19.62 | 104.28 / 105.71 | 10.62 / 5.04 |
| gather_8 | 138.52 / 136.06 | 41.02 / 19.54 | 145.74 / 143.79 | 10.85 / 5.00 |
| row_sum | 82.66 / 83.32 | 33.13 / 13.33 | 83.87 / 76.95 | 11.32 / 4.95 |
| variant_sum_comprehension | 52.74 / 53.75 | 35.89 / 13.21 | 51.73 / 51.00 | 11.27 / 5.53 |
| variant_sum_list | 64.64 / 59.80 | 29.20 / 7.19 | 59.91 / 59.71 | 11.79 / 5.18 |
| variant_sum_range | 65.96 / 64.84 | 29.92 / 7.97 | 62.33 / 61.01 | 11.51 / 5.02 |
| variant_sum_tuple | 61.44 / 63.99 | 28.60 / 7.37 | 58.65 / 59.04 | 10.70 / 4.98 |
| weighted_rows | 88.34 / 86.12 | 29.97 / 8.76 | 79.53 / 80.18 | 11.73 / 5.22 |

| Independent case | Stock | Helpers91 | Bundled Python | Rows92 |
|---|---:|---:|---:|---:|
| Variable row lengths | 55.62 / 54.77 | 28.93 / 7.33 | 52.42 / 51.06 | 10.82 / 5.02 |
| Weighted indices | 59.20 / 60.34 | 30.53 / 7.18 | 57.06 / 56.45 | 10.98 / 5.07 |
| Indexed list | 46.63 / 44.01 | 30.76 / 10.23 | 39.80 / 40.69 | 9.90 / 4.81 |
| Single pass | 44.96 / 42.29 | 30.90 / 10.11 | 43.21 / 43.76 | 15.88 / 10.27 |
| Running dependency | 41.26 / 42.10 | 26.39 / 7.05 | 38.07 / 37.48 | 13.25 / 7.68 |
| Three rows | 17.19 / 16.46 | 25.21 / 4.93 | 15.66 / 15.44 | 10.00 / 4.69 |
| Prior flat control | 27.48 / 26.37 | 11.56 / 5.65 | 26.97 / 26.45 | 11.54 / 5.77 |
| Mutation fallback | 17.51 / 16.50 | 24.74 / 4.97 | 15.26 / 15.05 | 24.92 / 4.97 |

The three larger independent repeated reductions took 4.81–5.07 ms on repeat against 7.18–10.23 ms on Helpers91. The single pass rose from 10.11 to 10.27 ms on repeat. The loop carrying a running dependency rose from 7.05 to 7.68 ms. Both improved fresh by more than 13 ms. The unsupported mutation still lost to stock on first launch. Recheck performance on long-running stateful loops before extending the optimization to more consumers.

[Period scaling](../.cache/rows92b/period.log) compared the one-update form with an equivalent second update adding zero. Four alternating orders per size matched stock. At 1,800 copies the simple form took 4.65, 4.87 and 4.50 ms on repeat for variable row lengths, indexed lists and weighted indices. The two-update form took 7.76, 6.63 and 9.64 ms. The second update changes the body cost too, so this is a scaling check. It cannot isolate the cost of one instruction.

[Workers](../.cache/rows92b/workerbench.log) used four rotations with empty and populated caches. The first request includes worker startup. The first three independent cases started natively with empty caches in 8.65–12.29 ms. Their third requests used resident code in 0.31–0.34 ms. The mutation case still started a child, then completed natively, then reused code twice. These times exclude subsequent worker shutdown.

## Process totals

[Totals](../.cache/rows92b/costs.log) include the two foreground launches and the additional elapsed time until the process tree drained. CPU is accounted separately across the full tree and is subject to timer granularity. Times are local to this Windows machine.

The 11 newly admitted programs contributed 88 pairs per implementation. Rows92 beat Helpers91 in every paired launch, both fresh and on repeat. Median speedups ranged from 2.48× to 4.14× fresh and 1.39× to 4.62× on repeat.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 9,337.4 | 9,313.9 | 5.4 | 18,656.7 | 17,906.3 |
| Helpers91 | 3,035.3 | 1,180.7 | 15.0 | 4,231.0 | 3,734.4 |
| Bundled Python | 9,702.3 | 9,660.3 | 15.8 | 19,378.3 | 18,468.8 |
| Rows92 | 995.5 | 446.3 | 4.3 | 1,446.1 | 875.0 |

The eight independent controls contributed 64 pairs per implementation.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 2,483.8 | 2,405.8 | 4.1 | 4,893.7 | 4,531.3 |
| Helpers91 | 1,640.1 | 458.8 | 3.6 | 2,102.5 | 1,890.6 |
| Bundled Python | 2,305.5 | 2,248.2 | 3.8 | 4,557.5 | 4,421.9 |
| Rows92 | 868.2 | 389.8 | 3.0 | 1,261.0 | 1,015.6 |

The [entire pinned panel](../.cache/rows92b/portfolio.log) used one rotating pair per program, independently of the eight-order timings. All source and stdout hashes matched.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 13,044.7 | 12,595.5 | 10.1 | 25,650.3 | 24,015.6 |
| Helpers91 | 4,489.8 | 1,372.4 | 8.6 | 5,870.8 | 5,328.1 |
| Bundled Python | 13,142.6 | 12,680.4 | 12.6 | 25,835.6 | 24,687.5 |
| Rows92 | 4,299.3 | 1,290.8 | 8.1 | 5,598.2 | 5,078.1 |

Against Helpers91 the panel took 4.24% less foreground time fresh, 5.95% less on repeat and 4.64% less including drain. Against stock the aggregate ratios were 3.034× fresh and 9.758× repeat. Against bundled Python they were 3.057× and 9.824×. Stock lost 153 of 159 fresh launches and all repeats. DeltaBlue was the only program where stock won over both launches together, by 4.5 ms.

The gain was concentrated in the newly admitted cases. Their combined elapsed time dropped from 487.71 to 174.12 ms. The other 148 programs together took about 41 ms longer in this single pass. In [six alternating orders](../.cache/rows92b/untouched.log) across all 20 previously admitted programs and 16 still requiring Python selected by source hash, median fresh differences were +0.051 and +0.022 ms per pair. Repeat differences were +0.007 and −0.109 ms respectively. Small moves on those two controls are inconclusive.

## Next investigation

An [import placement experiment](../.cache/rows92b/order.py) moved only the existing sys import to the top of each of the 32 changing-input scripts. It checked all 128 answers against the original reference and newly launched stock processes. [Nine of 32](../.cache/rows92b/order.log) now started with just the executable and reused the next three requests. These were the same nine combinations as the fixed cases. The released reader still needs a leading import. Next allow a plain module import at its actual position while proving name resolution at each call. Check reads before the import, local and global shadows, repeated imports and nested calls. Keep the original fixtures unchanged.

The [reader diagnostic](../.cache/rows92b/stops.log) matched all 31 observed executable-only starts. Of 128 declines, 59 stopped during tokenization, including 33 at a double quote. Sixteen others reached a dot. These are first stops only. Of the 20 remaining nested constructions, eight reached calls, five failed tokenization, four reached an empty-list expression and three reached None. Investigate bounded strides and shared position handling for stateful row iteration. Evaluate the cost of allocating a flat copy for one-pass rows. Continue tracking graph startup and the unobserved operation targets separately.

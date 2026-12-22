# Private byte sequences and integer set cardinality

December 22, 2026 · Collections94 · [previous release](NATIVE-SOURCE-STRIDES-2026-12-22.md)

[Windows release](../.cache/collections94/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `092e6d8f5dffedd48483227829407c1ab642e6b135562cbbf28429b218bd6547`. [Source state](../.cache/collections94/source-state.json) and [integration patch](../.cache/collections94/collections.patch) with patch SHA-256 `5c5ef1f6a86ff602157d5bb4447e8d13a53449746e02bd1aaf22045dc56be0d1`. The shared checkout includes uncommitted changes beyond `perf/refinement` at `9e14059ab316e4c38e80641c87c687e642a62602`. Use the archive and manifests to identify this checkpoint.

## Scope

The [previous parser experiment](../.cache/strides93/next.log) isolated two byte construction sites and five uses of set cardinality. The [source reader](../tools/native_source.h) now uses a single iteration path for constructors, generator sums and these new consumers. The same name resolution, private ownership, captured bounds, signed positions, checked operations and fallback rules apply. There are no new runtime operations or decisions keyed by program name.

* `bytes` and `bytearray` use private integer storage. Empty and numeric constructors zero-fill. A size outside zero through the private sequence limit replays in Python. An iterable or mapped expression must supply exact integers or supported booleans. Validate the full sequence before success, including items unused by a later slice. The byte representation is private. Direct object output, identity, mutation and unproved aliases decline. Integer slots use more storage than packed bytes.
* `set` builds a transient table using the [existing map implementation](../src/recompyler/ir/_typed_stencil_maps.h). Only a snapshot of its size may escape. The snapshot has its own kind and cannot participate in arithmetic, indexing, iteration or printing. A proved call to `len` copies the value into a fresh integer slot. Reuse one table handle per active nesting level because older aliases refer only to the captured size. Simultaneous map depth is limited by the runtime, currently four. Unproved hashing, callback effects, iteration order and mutations remain outside the reader.
* The constructor guard for counts, checked lazy range spans and byte elements now uses one bounds check. Numeric overflow, allocation failure or invalid input gives Python a chance to run the original source before output.

## Verification

The [collection sweep](../.cache/collections94/collectionchecks.py) crosses six input views with twelve consumers. All [3,456 requests](../.cache/collections94/collectionchecks.log) matched the stock interpreter. All 72 programs ran natively on the first request and reused on the next 47 changed-input requests per program. The [source tests](../tests/test_native_source.py) cover duplicates and growth, live aliases, nesting, repeated allocation sites, empty and invalid lengths, out-of-range elements, shadowed names, mutation and recovery on valid arguments following an error. A separate [signed-slice sweep](../.cache/collections94/stridechecks.log) matched 9,216 requests. Existing [row variants](../.cache/collections94/variants.log) preserved the routes of 168 positive and 28 boundary or stateful programs.

The [serial release audit](../.cache/collections94/audit.log) matched 477 outputs, all 168 function records and all 114 checks. All 159 worker histories reached reuse. The [standalone tests](../.cache/collections94/empty.log) and [worker histories](../.cache/collections94/verify.log) agree on 43 executable-only first starts, up from 36. The remaining 116 still require runtime support to start from source. All 37 [opcode cases](../.cache/collections94/opcodes.log) retained reuse. The archive check compared 2,306 files against extraction. The launcher identity changed and the bundled runtime identity held.

All 159 programs also launched with the executable alone from a populated cache. The [packaged planner](../.cache/collections94/payloads.log) retained previous recipe bytes and refusals. The run included 120 [independent empty-cache pairs](../.cache/collections94/empty.log), 280 [fresh and isolated repeat pairs](../.cache/collections94/positive.log), [coexisting releases](../.cache/collections94/cross.log), [eviction and publication](../.cache/collections94/ownership.log), [standalone workers](../.cache/collections94/standalone.log) and [dependency shadowing](../.cache/collections94/shadow.log).

There were 216 [focused passes](../.cache/collections94/focused.log), 2,319 [staged passes](../.cache/collections94/stage.log) and 1,143 [integrated passes](../.cache/collections94/shared.log). These groups overlap. Backend checks passed 122 cases in each checkout. The separate [historical group](../.cache/collections94/historical.log) still had 11 failures and 27 passes, with all failing test IDs unchanged from Strides93. These cover monitoring, cold admission, retention, product handling and exception cleanup. The previous input and generated files are preserved under `.cache/collections94` in `previous.zip` and `previous-adapter.zip`.

[Late failures](../.cache/collections94/late.py) covered seven exceptions and one successful wide-integer fallback. All [72 launches](../.cache/collections94/late.log) were checked across the previous release, candidate and isolated candidate executable. The packaged runs matched stock stdout and exit status, including the last diagnostic line for errors. The isolated executable failed without output when recovery needed Python. Valid inputs reused the cached plan after each failure.

The [integrated matrix](../.cache/collections94/expanded.json) has SHA-256 `19a08dabec6824ba6a5fda6be2233083cc17762b37695493c3b73ab97f8ce085`. All [255 sources, operations, inputs and answers](../.cache/collections94/confirm.log) matched Strides93. Seven pinned programs moved from child, native, reused to native, reused, reused. Outside the pinned panel, 32 upstream programs and 64 mixed programs retained reuse. Empty-cache executable-only starts held at zero upstream and nine each in the fixed and changing groups. This limits the evidence for generalization.

## Whole-process measurements

All timings are local observations on Windows. Each pair starts a process twice, first in an isolated empty cache and then with that cache populated. RecomPyler uses `run --native`. Stock and bundled Python run the same source and arguments. The harness checks stdout hashes, stderr and process status. Foreground time ends when the process finishes communicating. The next launch waits for any remaining process-tree work. Drain includes only the extra wait. CPU covers the process tree and is reported separately.

### Seven new executable-only starts

Fresh / repeat median milliseconds over [four staged](../.cache/collections94/added.log) and [four reversed post-integration](../.cache/collections94/addedpost.log) orders per program.

| Program | Stock | Strides93 | Bundled Python | Collections94 |
|---|---:|---:|---:|---:|
| bytes_max | 101.52 / 95.17 | 25.91 / 6.55 | 103.28 / 103.03 | 12.01 / 6.49 |
| bytes_sum | 73.35 / 70.57 | 30.85 / 12.46 | 60.19 / 54.30 | 17.11 / 12.29 |
| variant_distinct_comprehension | 57.54 / 56.20 | 36.54 / 16.84 | 55.35 / 52.57 | 10.27 / 4.58 |
| variant_distinct_list | 72.22 / 70.05 | 33.26 / 9.82 | 67.21 / 70.66 | 9.85 / 4.60 |
| variant_distinct_range | 71.27 / 67.60 | 31.97 / 9.82 | 71.86 / 67.90 | 9.92 / 4.60 |
| variant_distinct_tuple | 67.00 / 63.72 | 31.81 / 10.45 | 71.69 / 68.35 | 10.39 / 4.66 |
| view_distinct | 125.88 / 123.22 | 35.65 / 16.05 | 132.80 / 129.41 | 10.04 / 4.70 |

A [separate check](../.cache/collections94/bytecost.log) alternated 30 populated-cache process pairs per program. The median paired changes were −0.014 ms for bytes_max (16 wins) and +0.042 ms for bytes_sum (15 wins). Process cycle counts stayed within 0.3% for both. Resident medians over 48 requests per build varied in opposite directions, 2.145 → 2.410 and 8.491 → 7.927 ms. The evidence supports a launch gain on empty caches for these two programs. Repeat performance was mixed. By contrast, the tuple-input set reduction won 30 of 30 repeat launches, with a median paired reduction of 5.37 ms. Its median resident request went from 5.858 to 0.339 ms.

### Independent programs and controls

[Inputs](../.cache/collections94/benchprep.py) and [results](../.cache/collections94/post.log) use the same eight orders. The mutation case deliberately requires fallback. The final three controls were already supported.

| Program | Stock | Strides93 | Bundled Python | Collections94 |
|---|---:|---:|---:|---:|
| Generated bytes | 26.48 / 24.57 | 24.56 / 7.01 | 23.34 / 24.21 | 10.77 / 5.53 |
| Reversed bytearray views | 30.24 / 28.82 | 37.32 / 30.95 | 27.19 / 26.35 | 13.96 / 8.79 |
| Zero initialization | 15.96 / 15.22 | 22.24 / 16.73 | 13.30 / 13.70 | 9.36 / 5.10 |
| Duplicate keys | 25.53 / 26.24 | 24.16 / 5.45 | 23.27 / 22.83 | 10.82 / 5.67 |
| Changing set keys | 80.67 / 77.51 | 84.32 / 77.16 | 75.22 / 78.52 | 16.54 / 11.30 |
| Nested sets | 35.91 / 36.04 | 26.69 / 8.85 | 35.11 / 39.14 | 14.16 / 9.36 |
| Four elements | 15.10 / 15.35 | 22.72 / 4.59 | 13.77 / 12.52 | 9.15 / 4.35 |
| Mutation fallback | 15.91 / 15.10 | 22.08 / 16.81 | 14.53 / 13.63 | 22.00 / 17.43 |
| State recurrence | 53.04 / 51.18 | 12.23 / 7.23 | 51.90 / 50.49 | 12.55 / 7.17 |
| Clipped extrema | 118.92 / 116.28 | 20.73 / 14.83 | 131.83 / 136.91 | 20.28 / 15.56 |
| Prior flat control | 26.05 / 26.61 | 11.04 / 5.30 | 22.69 / 23.42 | 10.92 / 5.43 |

Duplicate keys cost an additional 0.22 ms on repeat compared with Strides93, nested sets 0.51 ms and mutation 0.62 ms. The mutation fallback lost to both Python configurations. The new path for a set whose keys depend on earlier results removed repeated child launches. [Worker medians](../.cache/collections94/workerbench.log) over four rotations include startup in the first request. For this program the first empty-cache request fell from 97.94 to 15.72 ms and subsequent requests took 6.26–6.41 ms. Starting from a populated cache took 10.92 ms followed by 6.87–7.30 ms. Strides93 used a child on every request in either condition. For nested sets, the empty-cache first request improved from 43.77 to 13.70 ms but the fourth rose from 4.63 to 4.92 ms.

### [Aggregate costs](../.cache/collections94/costs.log)

Seven newly admitted cases over eight orders, 56 pairs per implementation.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 4,529.5 | 4,398.3 | 3.6 | 8,931.4 | 8,437.5 |
| Strides93 | 1,798.9 | 657.2 | 3.1 | 2,459.3 | 2,328.1 |
| Bundled Python | 4,512.7 | 4,409.7 | 3.7 | 8,926.0 | 8,375.0 |
| Collections94 | 639.0 | 341.3 | 3.0 | 983.3 | 734.4 |

Eleven independent cases over eight orders, 88 pairs per implementation.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 3,574.9 | 3,455.0 | 5.5 | 7,035.4 | 6,406.3 |
| Strides93 | 2,462.4 | 1,575.5 | 4.8 | 4,042.6 | 3,718.8 |
| Bundled Python | 3,510.0 | 3,506.2 | 5.4 | 7,021.6 | 6,656.3 |
| Collections94 | 1,215.3 | 770.8 | 4.7 | 1,990.7 | 1,593.8 |

All 159 pinned programs with one rotating pair each. Small changes in this [single sweep](../.cache/collections94/portfolio.log) are descriptive.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 12,657.5 | 12,261.4 | 10.1 | 24,928.9 | 23,078.1 |
| Strides93 | 4,073.7 | 1,226.4 | 8.0 | 5,308.0 | 4,921.9 |
| Bundled Python | 12,763.2 | 12,488.7 | 10.1 | 25,261.9 | 23,984.4 |
| Collections94 | 3,939.6 | 1,198.2 | 19.0 | 5,156.8 | 4,625.0 |

Relative to stock the foreground totals give 3.213× fresh and 10.233× repeat. Relative to Strides93 they give 1.034× and 1.023×. The new build won 84 fresh and 80 repeat comparisons against Strides93. It lost fresh to stock on 10_ray_oop, barnes_hut, deltablue, escaping_windows, ref_fallback and ref_sparse. It won all repeat comparisons against stock.

The added seven programs accounted for more than the net gain. In the single sweep their combined time including drain fell from 317.53 to 130.25 ms. The 36 previous direct cases rose from 657.37 to 658.69 ms and the 116 still requiring runtime support rose from 4,333.11 to 4,367.89 ms. Total additional drain rose by 10.98 ms. A [six-order check](../.cache/collections94/untouched.log) of all 36 previous direct cases found median paired changes of +0.090 ms fresh and −0.010 ms repeat. For 16 other programs selected by source digest they were −0.002 and +0.011 ms.

## Next experiments

The [reader trace](../.cache/collections94/stops.log) still shows 59 lexical refusals. A stop location can hide further missing behaviors. The [offline probe](../.cache/collections94/next.log) changed syntax only for diagnosis. No altered program was executed.

1. Prioritize one shared iteration mechanism for private single-yield helpers and inline generators. Replacing yield with a comprehension let six more mixed programs parse. Preserve eager argument binding, delayed body execution, short circuiting, exception order and the lifetime of captured values. Measure changing inputs and fresh processes. Keep escaping or multiply consumed generators on the existing fallback until proven.
2. Inversion and local deletion each exposed six additional mixed cases in isolation and two more in conjunction with the generator substitution. Use existing integer operations and local binding analysis. Test boolean inversion warnings, reads after deletion and recovery.
3. Replacing tuple hashing with length let four gather programs parse. A correct implementation needs tuple provenance, signed integer hash semantics and an exact wide accumulator. The existing [launcher helpers](../tools/native_run.h) are the starting point. Reducing zip to one input let two more programs parse. Preserve evaluation order, unequal lengths and stateful consumers. None of these substitutions is itself an optimization.

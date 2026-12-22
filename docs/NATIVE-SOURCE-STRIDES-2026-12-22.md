# Signed views and module import order

December 22, 2026 · Strides93 · [previous release](NATIVE-SOURCE-ROWS-2026-12-22.md)

[Windows release](../.cache/strides93/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `b9936a9741375784109e1ab91c44c66e7a192a399216a7aa2c22525dabfc5012`. [Source state](../.cache/strides93/source-state.json) and [patch](../.cache/strides93/strides.patch) SHA-256 `0359011c7bdd3022151b8f06e1b381e77cefa3836e687c60f45f2b1d28488787`. The shared checkout includes uncommitted work beyond `perf/refinement` at `9e14059ab316e4c38e80641c87c687e642a62602`. The commit alone does not identify this build.

## What changed

The [previous experiment](../.cache/rows92b/order.log) enabled nine changing-input programs simply by putting their sys import first. The [source reader](../tools/native_source.h) now processes a plain module-level sys import at its actual position. Only subsequent expressions and calls see the binding. A function can be defined before the import and called afterwards. Calls before the import cannot use the later binding. Local imports, aliases, rebinding and unproven names still decline. The compiler neither moves user statements nor adds a general importer.

The other changes share iteration and position handling.

* Unit slices retain their contiguous representation. A signed view uses the existing first, count and step convention in the [checked reduction runtime](../tools/native_reductions.h). A captured None marks an omitted bound. It cannot become an arithmetic operand, a sequence or an index. Clip explicit bounds to the logical parent, preserving the difference between an omitted reverse stop and an explicit negative one. Count using floor division without negating the step. Defer a zero step to Python before output. Empty and singleton views need no multiplication of potentially extreme strides.
* Subscripts, constructors, generator sums and loops share the logical-to-owner position calculation. Composed slices refer to the original owner with captured offsets and stride. A list or tuple constructor may retain that view when no permitted operation can observe its identity or modify it. Unproven consumers decline. Direct reductions reuse the checked signed helpers. The sum loop recognizes the actual start of the body after position calculation.
* An immutable row table already stores its endpoints in order. Explicit indexing validates the logical index and translates repetitions into an index within the original table. Sequential traversal walks that table directly. For loop-carried state, restart at the beginning only after a complete nonempty period. A zero-length period terminates even with a very large count. The existing proof for scaling independent additive contributions is still required. The change eliminates the extra row-number load and the division per item in sequential traversal.

## Independent checks

The [signed-slice sweep](../.cache/strides93/stridechecks.py) combines four parent sequences, six slice forms and six consumers. Each script received 64 sets of arguments, including empty input, both extremes of signed 64-bit arithmetic, positive and negative steps and changed bounds. All [9,216 answers](../.cache/strides93/stridechecks.log) matched the stock interpreter. Each program completed natively on its first worker request and reused the next 63 times. These tests cover successful values. [Focused release tests](../tests/test_native_source.py) separately exercise zero steps, empty extrema, invalid indices and recovery.

A [separate import-order check](../.cache/strides93/bindings.py) compared stock, Rows92, Strides93 and a copy of the new executable without its runtime. The [results](../.cache/strides93/bindings.log) covered 18 successful programs, ten visibility or rebinding failures and five changing slice or index cases. Each had four argument sets. All 18 successes started directly and reused three times with both the packaged and isolated launcher. For failures, compare packaged status, stdout and the last stock diagnostic line. The isolated launcher must fail without printing when Python fallback is required.

The [Rows92 differential cases](../.cache/strides93/variants.log) still matched on 868 requests per release. The 168 main cases used one native completion followed by three reuses. The separate [oversized repetition check](../.cache/strides93/memory.log) confirmed MemoryError, empty stdout and recovery on a smaller argument.

## Integration and release checks

- The [serial release audit](../.cache/strides93/audit.log) matched 477 outputs, all 168 function observations and the five control groups. Native first requests rose from 31 to 36 of 159. The [opcode cases](../.cache/strides93/opcodes.json) retained reuse on all 37. All earlier [packaged planner recipes and refusals](../.cache/strides93/payloads.log) were byte-identical or still declined.
- [Empty caches](../.cache/strides93/empty.log) confirmed all 36 independent starts with the executable alone plus 120 fresh and changed-argument pairs. [All 159](../.cache/strides93/routes.log) ran from populated caches with only the executable. [Independent variants](../.cache/strides93/positive.log) passed 280 pairs. [Prior versions](../.cache/strides93/cross.log), [eviction and publication](../.cache/strides93/ownership.log), [standalone workers](../.cache/strides93/standalone.log) and [shadowed dependencies](../.cache/strides93/shadow.log) passed.
- [Focused tests](../.cache/strides93/focused.log) passed 170. The [staged selection](../.cache/strides93/stage.log) passed 2,273. [Integration](../.cache/strides93/integrate.py) checked the previous release and applied the verified patch to the reader and its tests. The [adapter refresh](../.cache/strides93/refresh.py) preserved the previous files. [Source verification](../.cache/strides93/source_check.log) matched all 308 packaged sources. The [archive comparison](../.cache/strides93/verify.log) matched 2,306 extracted members. All 318 release inputs and three generated outputs were rechecked after integration.
- The [shared selection](../.cache/strides93/shared.log) passed 1,097. Backend tests passed 122 in [staging](../.cache/strides93/stage-backend.log) and 122 [after integration](../.cache/strides93/shared-backend.log). The [historical selection](../.cache/strides93/historical.log) retained 11 failing IDs and 27 passes, matching [Rows92](../.cache/rows92b/historical.log). Those failures remain unresolved.

The [integrated matrix](../.cache/strides93/checkmatrix.log) retained reuse on 159 pinned, 32 upstream and 64 mixed programs. Executable-only starts were 36 pinned, zero upstream, nine fixed and nine changing-input scripts. The [cross-check](../.cache/strides93/confirm.log) compared all 255 sources, operations, sites, inputs and reference answers with Rows92. Only timing, the five new pinned starts and the expected nine changed variable histories differed. All 21 previously unobserved upstream targets remain unobserved.

## Process measurements

The [newly admitted cases](../.cache/strides93/addedpost.log) and [independent controls](../.cache/strides93/post.log) used four rotating implementation orders before integration and their reversals afterwards. For each order, run each implementation twice in a new directory. RecomPyler uses explicit `run --native`. Median foreground launch times follow in fresh / repeat milliseconds. Validate pinned source and stdout hashes and compare independent outputs with stock.

| Newly admitted | Stock | Rows92 | Bundled Python | Strides93 |
|---|---:|---:|---:|---:|
| list_copy | 52.50 / 49.16 | 23.22 / 4.95 | 59.47 / 55.63 | 9.56 / 4.87 |
| strided_min | 52.05 / 50.80 | 26.28 / 8.36 | 57.92 / 58.27 | 13.36 / 8.31 |
| tuple_copy | 59.99 / 55.81 | 23.70 / 5.02 | 67.96 / 61.23 | 9.99 / 4.97 |
| view_list | 83.82 / 85.53 | 39.88 / 20.28 | 87.61 / 87.93 | 10.56 / 4.73 |
| view_weighted | 112.19 / 110.71 | 29.38 / 10.70 | 112.08 / 112.12 | 10.33 / 4.51 |

Three of these programs were already fast on repeat. Their median repeat differences were under 0.1 ms. The larger improvements were on the two view programs, including 20.28 to 4.73 ms for the list-based computation.

| Independent case | Stock | Rows92 | Bundled Python | Strides93 |
|---|---:|---:|---:|---:|
| Late import | 15.61 / 15.27 | 21.86 / 4.57 | 13.74 / 13.87 | 9.57 / 4.69 |
| Call reading argv | 14.64 / 14.09 | 19.94 / 16.32 | 13.15 / 13.02 | 9.25 / 4.46 |
| Small call | 15.02 / 14.14 | 20.82 / 4.61 | 13.23 / 12.57 | 8.50 / 4.33 |
| Clipped extrema | 113.16 / 114.81 | 34.10 / 15.84 | 129.84 / 129.40 | 20.91 / 14.83 |
| Indexed slice copy | 59.97 / 58.18 | 24.28 / 6.28 | 54.97 / 55.26 | 11.20 / 6.21 |
| Signed weighted sum | 110.95 / 112.48 | 30.21 / 10.24 | 108.62 / 108.63 | 9.76 / 4.77 |
| State recurrence | 53.32 / 51.96 | 14.04 / 8.84 | 47.55 / 46.83 | 12.49 / 7.40 |
| Running dependency | 36.79 / 37.98 | 11.54 / 6.87 | 34.52 / 32.23 | 11.69 / 6.23 |
| Variable row lengths | 50.20 / 48.14 | 9.20 / 4.58 | 46.43 / 47.20 | 8.91 / 4.38 |
| Prior flat control | 24.28 / 24.02 | 10.18 / 5.36 | 24.02 / 22.19 | 10.60 / 5.13 |
| Mutation fallback | 15.05 / 14.12 | 21.83 / 4.43 | 12.37 / 12.84 | 22.03 / 4.47 |

The running dependency that previously lost on repeat improved from 6.87 to 6.23 ms. A separate recurrence improved from 8.84 to 7.40 ms. On the delayed call reading argv, fresh fell from 19.94 to 9.25 ms and repeat from 16.32 to 4.46 ms. Costs were mixed on controls. The late-import sum was 0.12 ms slower on repeat. The running dependency and the prior flat program rose 0.15 and 0.42 ms fresh. The mutation fallback remained slower than stock fresh.

[Worker measurements](../.cache/strides93/workerbench.log) rotated empty and populated caches four times each. For the signed weighted sum, the first empty-cache request including worker startup took 8.57 ms. The third used resident code in 0.33 ms. With a prepopulated cache those figures were 4.10 and 0.31 ms. These request measurements exclude worker shutdown.

## Whole-panel effect

[Totals](../.cache/strides93/costs.log) include additional elapsed time until descendants finish, before rounding. CPU covers the entire process tree and is reported separately. The timer has limited resolution on short launches.

The five newly admitted programs contributed 40 pairs per implementation. Strides93 beat Rows92 in all 40 fresh launches and 29 repeats. Median fresh speedups ranged from 1.97× to 3.78×.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 2,913.1 | 2,846.9 | 3.0 | 5,763.0 | 5,453.1 |
| Rows92 | 1,149.9 | 402.8 | 2.4 | 1,555.1 | 1,359.4 |
| Bundled Python | 3,083.4 | 3,039.7 | 3.0 | 6,126.1 | 5,750.0 |
| Strides93 | 433.1 | 224.9 | 2.3 | 660.3 | 421.9 |

The eleven independent cases contributed 88 pairs per implementation. One [initial mutation fallback](../.cache/strides93/initial.json) accounted for 10.27 ms of the new build's 15.10 ms drain. The measurement includes polling delay.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 4,147.0 | 4,097.3 | 5.4 | 8,249.7 | 7,828.1 |
| Rows92 | 1,756.8 | 712.8 | 4.9 | 2,474.5 | 2,359.4 |
| Bundled Python | 4,030.2 | 4,008.0 | 5.4 | 8,043.6 | 7,781.3 |
| Strides93 | 1,084.9 | 543.9 | 15.1 | 1,643.9 | 1,343.8 |

The [full pinned panel](../.cache/strides93/portfolio.log) used one rotating pair per program per implementation. All 159 sources and stdout hashes matched.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms | CPU ms |
|---|---:|---:|---:|---:|---:|
| Stock | 12,286.3 | 12,031.0 | 10.4 | 24,327.8 | 23,218.8 |
| Rows92 | 4,021.5 | 1,210.4 | 9.6 | 5,241.5 | 4,937.5 |
| Bundled Python | 12,557.5 | 12,108.7 | 10.4 | 24,676.6 | 24,093.8 |
| Strides93 | 3,912.9 | 1,192.9 | 9.4 | 5,115.1 | 4,484.4 |

Against Rows92 the aggregate foreground time fell 2.70% fresh and 1.45% on repeat. Total including drain fell 2.41%. The five new cases accounted for 106.51 ms of the 126.33 ms reduction. Individual results varied. Strides93 beat Rows92 on 91 fresh launches and 68 repeats. Against stock, the aggregate speedups were 3.140× and 10.086×, winning 154 fresh launches and all 159 repeats. Against bundled Python, the ratios were 3.209× and 10.151×. DeltaBlue still lost by 4.58 ms against stock across the launch pair.

The 31 previously admitted cases took 546.54 ms including drain against 538.83 ms in that single pass. [Six alternating orders](../.cache/strides93/untouched.log) measured median paired changes of −0.043 ms fresh and +0.001 ms repeat on those cases. The corresponding changes across 16 still requiring the runtime selected by source hash were +0.074 and −0.001 ms. Small differences on the existing paths remain inconclusive.

## Next investigation

The [reader diagnostic](../.cache/strides93/stops.log) matched all 36 observed admissions. Tokenization stopped on 59 of the remaining 123. An [offline probe](../.cache/strides93/next.py) tested alternative syntax solely to distinguish overlapping barriers. Its changes do not preserve semantics. No hypothetical plans ran. [Removing docstrings](../.cache/strides93/next.log) alone reached the end of zero of 14 programs. Substituting a tuple for a byte constructor reached the end of two of three, and replacing a set cardinality computation by a sum reached the end of five of seven.

Investigate checked bytes and bytearray construction over proven integer inputs. Preserve range errors including negative values and values above 255, distinguish a size argument from an iterable, and decline unproven mutation or identity. For set cardinality, share the existing [map runtime](../src/recompyler/ir/_typed_stencil_maps.h). Restrict allocation-site reuse to proven nonescaping temporary sets. Include duplicates, negative and large integers, an empty input, resizing, changed keys and recurrence across periods. Neither probe is a coverage claim.

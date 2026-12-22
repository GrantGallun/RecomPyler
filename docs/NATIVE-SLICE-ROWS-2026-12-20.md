# Slices stored in private rows

December 20, 2026 · Windows x64 · Diagnostic build

The [fresh-array candidate](NATIVE-ARRAY-SEEDS-2026-12-20.md) accepted 120 pinned programs. The [current planner](../.cache/listbound/snaprows_rescan.log) accepts 121 of 159. All previous payloads are byte-identical. The addition is escaping_windows. Its [fresh and executable-only runs](../.cache/listbound/snaprows_check.log) matched the pinned stdout hash for 25,600 rows. The private [worker](../.cache/listbound/snaprows_worker.log) matched all 23 additions since Entryproof on child, native and two reused requests. Three additional cases correctly replayed in a child and recovered the existing recipe.

## How a row keeps its value

An expression such as `rows.append(xs[i:j:k])` saves a new container. The source may change immediately afterward. A later write to one saved list must leave the source and every other saved list untouched, even when their bounds are identical.

The [compiler](../src/recompyler/_stencil_compile.py) records a slice as eligible when the next instruction appends it directly or feeds it to the enclosing comprehension. Both routes call the existing row builder. The builder traverses the checked slice immediately and copies scalar elements into one private column. Another column holds each exclusive end offset. Adjacent equal offsets still identify distinct empty rows. The original position of each row remains available to refresh its bounds after an insertion or append. The same code handles clipped bounds, both stride signs, checked arithmetic and zero-step replay.

The source must have a known list or tuple layout. Preserve that layout in the row, including immutability. A saved slice, an existing row reference, a slice of the destination’s own column, an array and an incompatible row type cannot take this path. The ordinary snapshot analysis still checks reads against writes through aliases. No runtime helper or output format was added.

Python can fold a list used directly in a for loop into a tuple constant. Short tuple constants now use the shared product iterator at this boundary. When all scalar fields share a type, a projection uses the existing fixed scalar selector. This retains integer indices for subsequent slices. Heterogeneous numeric projections keep their per-value type tags.

## Evidence

The [four original examples](../.cache/listbound/snaprows_before.log) returned correct results through Python on the preceding distribution. The [current tests](../tests/test_native_run.py) check execution with both append syntax and a comprehension. They cover editing one of several empty rows, mutating the source and a stored row, and replay after a failed index or zero stride. During test development one expected reverse-slice length was incorrect. The test now obtains it from Python.

The [independent harness](../.cache/listbound/snaprows_controls.py) checked 11 source variants at 11 argument pairs each. All [121 comparisons](../.cache/listbound/snaprows_controls.log) matched stock. They include integer, boolean and double elements, tuples, extreme strides, edits between appends, mutations through aliases, resizing the source and multiple append sites. The exception checks require one fallback, no partial stdout and the same final exception as Python.

The [eight recipe inspections](../.cache/listbound/snaprows_sizes.log) check append and comprehension with contiguous and strided slices over an owned list or tuple. Each uses three sequence owners in total. The input takes one, and the output takes two regardless of the number of slices. There is no temporary owner per row.

### Full slices and alias checks

The [initial ownership tests](../.cache/listbound/snaprows_owners.log) included three negative assertions for full slices saved to a local. The [earlier private list change](NATIVE-PRIVATE-PREFIX-2026-12-19.md) already lowered those to independent copies. The [cross-build comparison](../.cache/listbound/snaprows_alias.log) ran all three original sources with six arguments on each of the earlier and current diagnostic distributions. All 36 comparisons matched stock including the exception for a write into an empty source. Each full slice has the same payload as an explicit copy. Partial slices retain their write checks in the [binding tests](../tests/test_native_generations.py) and [owner tests](../tests/test_native_sequence_owners.py). The latter now exercise all three original programs through a private worker.

### Serial test groups

The [reduced distribution](../.cache/listbound/snaprows_stage.log) passed 395 focused checks, counted once across the final groups.

| Group | Passed |
| --- | ---: |
| [Slice rows](../.cache/listbound/snaprows_snap.log) | 12 |
| [Field projections and conditional calls](../.cache/listbound/snaprows_products.log) | 36 |
| [Nested sequence plans and guards](../.cache/listbound/snaprows_nested.log) | 139 |
| [Immutable and terminal sequences](../.cache/listbound/snaprows_immutable.log) | 55 |
| [Entry tables](../.cache/listbound/snaprows_tables.log) | 17 |
| [Owners and bindings](../.cache/listbound/snaprows_bindings.log) | 49 |
| [Full slices in a worker](../.cache/listbound/snaprows_portable.log) | 3 |
| [Previous slice and jagged row cases](../.cache/listbound/snaprows_prev.log) | 15 |
| [Periodic totals](../.cache/listbound/snaprows_period.log) | 16 |
| [Private edits and exchanges](../.cache/listbound/snaprows_edits.log) | 21 |
| [Array execution](../.cache/listbound/snaprows_arr.log) | 10 |
| [Hosted list checks](../.cache/listbound/snaprows_host.log) | 22 |

## Remaining work

The [38 offline declines](../.cache/listbound/snaprows_remainder.log) include ten at the list content check and twelve at observable driver statements. A shared opportunity is representing repeated inputs containing opaque references for identity tests. Prove all setup work, preserve references across containers and reject observable conversion, hashing or equality callbacks. The existing array of numeric values cannot convey Python object identity. Separately, spectral still declines in the compiler and requires a trace through the higher-order functions.

These are diagnostic results under the 1% CPU and 64 MiB job limits. There is no new production timing or measured residency result. The [return comparison](../.cache/listbound/snaprows_returns.log) still finds four wrong inlined predicate results on Entryproof and none on this build. Check those six cases first on a fresh production distribution. Follow with serial release audits, independent variants and whole-process comparisons against stock, bundled Python and prior releases. Report resident executions, hosted completions and drain separately.


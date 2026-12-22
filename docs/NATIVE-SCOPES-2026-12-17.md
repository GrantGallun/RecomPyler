# Closed calls, numeric windows and native scans

December 17, 2026. Windows x64. See [engine usage](NATIVE-ENGINE.md) and the [previous release](NATIVE-SEQUENCES-2026-12-17.md).

## What changed

- The planner lifts nonescaping nested functions, passes proven captures at call time and recognizes immediately consumed plain factories. It binds the original signature before simplifying unused inert arguments, keyword-only parameters, defaults and unobserved variadics. It removes inert finally bodies while retaining original syntax validation. Escaping functions, real cleanup, effects or unresolved bindings still use Python.
- The local linker follows explicit relative re-exports in package initializers. It resolves calls in their own namespaces before simplifying the linked signatures. Linking requires PYTHONNOUSERSITE=1. Every participating source and import winner, including initializer files, is rechecked on reuse. Arbitrary initialization stays in a child.
- Numeric products preserve the individual integer, Boolean and binary64 fields. Arguments own their scalar slots and overlapping assignments save endangered values before writing. Immediate zip loops stop at the shortest input. Saved cursors are declined. The typed float hexadecimal inverse retains the original bits and deoptimizes for NaN.
- Filtered numeric generators support proven scalar captures on immediate list and tuple construction. Homogeneous list literals share one typed allocation path. Slice bounds are clipped in Python order. Signed steps use a logical length and physical index transform. An omitted reverse stop is distinct from an explicit minus one.
- Every borrowed mutable slice has a creation point. After inlining and resolving jumps, the compiler walks predecessors from each read to creation, including loop backedges. Any possible intervening owner write through any alias rejects the plan. A fresh snapshot cuts off earlier writes. Empty extrema, unsafe conversions, a zero stride or invalid indices can still require Python.
- Five reductions use a shared typed scan over whole columns, contiguous windows and signed strides. The compiler and launcher check the span width and keep adjacent state slots together. The runtime validates the last selected element without overflowing the signed step. It preserves traversal order, prefix overflow checks, compensated addition, first-value ties and short-circuit truth. Empty unseeded floating sums return to Python for an integer zero. A supplied integer start followed by floats needs Python's original first-add rounding.

## Coverage and evidence

Two independent changes were measured separately. The scope and window build in `.cache/scopes/final` increased whole-application reuse from 38 to 59 of 159 scripts. The scan change targets already-native programs. A child that executes native regions is still counted as a child. The original script remains the fallback. The execution model assumes trusted applications with separate invocation state and shared OS resources. Planning needs Python.

## Warm comparisons

Each row uses two persistent workers with separate caches on the same machine. After three untimed requests, 12 pairs alternated order. Every request checked stdout, stderr, exit status and route. Medians include IPC and validation. The ratio divides previous median time by candidate median time. Planning and worker creation are excluded.

### Previous sequence release versus final release

The 21 newly resident programs won 252 of 252 pairs. The speedups ranged from 5.38x to 129.94x, with a median of 38.70x across programs. This includes avoiding process creation and interpreter startup. The mixed product program is an additional independent case. Sum and calibrate remain native controls. Effect prints twice in a child. Controls varied across runs.

Initial requests still used a Python child. The median first request across those 21 applications was 55.01 ms previously and 53.63 ms in the final build. Each program contributed a single first request per worker with the candidate measured first. This sample cannot establish a cold-start advantage.

| Program | Previous ms | Candidate ms | Ratio | Faster pairs |
| --- | ---: | ---: | ---: | ---: |
| sum.py | 0.1174 | 0.1187 | 0.99x | 7/12 |
| calibrate.py | 0.3322 | 0.3299 | 1.01x | 6/12 |
| entry_float_format.py | 35.1364 | 1.3605 | 25.83x | 12/12 |
| entry_range_capture.py | 37.2970 | 0.3989 | 93.50x | 12/12 |
| entry_range_context.py | 35.8816 | 0.3889 | 92.28x | 12/12 |
| entry_range_handled.py | 33.8070 | 0.3880 | 87.14x | 12/12 |
| entry_range_keyword.py | 34.0011 | 0.4057 | 83.82x | 12/12 |
| entry_range_nested.py | 49.7228 | 0.3826 | 129.94x | 12/12 |
| entry_range_varargs.py | 33.2574 | 0.3857 | 86.23x | 12/12 |
| entry_sequence_context.py | 47.2078 | 1.2198 | 38.70x | 12/12 |
| entry_sequence_nested.py | 60.0060 | 1.1959 | 50.18x | 12/12 |
| float_windows.py | 41.2103 | 7.4591 | 5.52x | 12/12 |
| list_copy.py | 33.9743 | 0.6222 | 54.60x | 12/12 |
| strided_min.py | 34.0817 | 3.9350 | 8.66x | 12/12 |
| tuple_copy.py | 32.5388 | 0.6252 | 52.05x | 12/12 |
| variant_windowdot_slices.py | 46.5147 | 8.2171 | 5.66x | 12/12 |
| variant_windowdot_strided.py | 44.9335 | 8.3469 | 5.38x | 12/12 |
| variant_windowlen_named.py | 30.1707 | 0.2515 | 119.96x | 12/12 |
| variant_windowspan_named.py | 34.3058 | 1.3104 | 26.18x | 12/12 |
| variant_windowsum_named.py | 39.2914 | 1.9296 | 20.36x | 12/12 |
| variant_windowsum_namedloop.py | 40.9826 | 3.5380 | 11.58x | 12/12 |
| variant_windowsum_stridedloop.py | 46.3570 | 3.5491 | 13.06x | 12/12 |
| variant_windowtruth_named.py | 37.7129 | 1.3420 | 28.10x | 12/12 |
| mix.py | 38.7129 | 0.1744 | 221.91x | 12/12 |
| effect.py | 32.4248 | 34.5603 | 0.94x | 5/12 |

### Closed calls and windows versus final scans

Both builds already ran the numeric workloads natively. The ten additional reduction programs use dynamic reverse traversal on separate integer and binary64 columns. The truth tests force a full scan. An intermediate implementation in `.cache/scans` regressed contiguous integer extrema from 1.22 ms to 4.70 ms. Keeping dedicated unit-stride loops brought that comparison back to 1.16 versus 1.13 ms. This table uses the corrected build.

| Program | Previous ms | Candidate ms | Ratio | Faster pairs |
| --- | ---: | ---: | ---: | ---: |
| sum.py | 0.1065 | 0.1137 | 0.94x | 3/12 |
| calibrate.py | 0.3341 | 0.3467 | 0.96x | 5/12 |
| float_windows.py | 23.8834 | 7.6465 | 3.12x | 12/12 |
| strided_min.py | 7.7734 | 3.6750 | 2.12x | 12/12 |
| variant_windowsum_named.py | 1.7862 | 1.7555 | 1.02x | 10/12 |
| variant_windowspan_named.py | 1.1613 | 1.1277 | 1.03x | 8/12 |
| variant_windowtruth_named.py | 1.3422 | 1.1227 | 1.20x | 12/12 |
| variant_windowdot_slices.py | 6.8568 | 6.8178 | 1.01x | 6/12 |
| sum_float.py | 11.9324 | 4.2759 | 2.79x | 12/12 |
| sum_integer.py | 3.6313 | 3.0556 | 1.19x | 12/12 |
| min_float.py | 5.8862 | 2.7027 | 2.18x | 12/12 |
| min_integer.py | 6.7338 | 3.1730 | 2.12x | 12/12 |
| max_float.py | 5.3342 | 2.6410 | 2.02x | 12/12 |
| max_integer.py | 5.7067 | 3.0930 | 1.85x | 12/12 |
| any_float.py | 5.0187 | 1.6043 | 3.13x | 12/12 |
| any_integer.py | 4.3618 | 1.3653 | 3.19x | 12/12 |
| all_float.py | 4.8666 | 1.7003 | 2.86x | 12/12 |
| all_integer.py | 4.6986 | 1.4316 | 3.28x | 12/12 |
| effect.py | 30.4356 | 29.9744 | 1.02x | 7/12 |

## Final validation

- Three passes of 159 applications matched all 477 reference outputs and statuses. All 59 resident routes survived the second change. The function audit found 168 unchanged records with all 114 checks passing.
- The reduction differential passed 10,940 comparisons, including 10,868 resident hits, 33 first native calls and 39 children. It covers all 20 helper variants, extreme strides, cancellation, overflow and signed-zero ties. A separate 36-program differential matched 1,188 requests, including 260 expected exceptions.
- A re-exported package combining mixed columns, slices, tuples and keyword binding ran in a standalone launcher without the bundled interpreter present after planning. It matched 5,000 randomized worker calls. Six application trees with different dependencies passed 3,000 alternating resident requests with 71 handles before and after.
- Both package compilation probes lowered 6, 0, 2 and 0 functions for the initial, moved, edited and reverted versions. Two drives each detected 100 timestamp-preserving edits. The archive passed CRC checks for all 1,695 files. Fourteen selected entries matched their sources or staging bytes.
- The native engine selection passed 1,087 tests. CLI and session selections passed 106 and 189 respectively. The allocator-debug compiler tests passed 1,206 cases and 20 subtests, with a pre-existing deprecation warning. Seven optional skips passed in the separate 317-test write-tracking run. The selections overlap.
- Of the 100 applications still requiring Python, diagnostic passes observed partial native hits in 100 and 99 respectively. First barriers included 33 observable setup statements, 28 unsupported function definitions or names, 14 unsupported driver scopes and 9 failed typed lowerings. These counts identify the first failed check only.

## Reproduction

The release and evidence are under `.cache/traversal`. The original sequence release is under `.cache/immutable` and the intermediate closed-call release under `.cache/scopes`. Use a fresh candidate directory and keep the existing evidence intact. The following assumes a new portable build under `.cache/next/final`.

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/traversal --candidate .cache/next
```

The local files `final_absolute.json` and `final_paired.json` hold per-request timings. The archive SHA-256 is `9a0e872302e9cd76aed5f45dd49f182aedea0f88ad11508889233f960fed44d9`.

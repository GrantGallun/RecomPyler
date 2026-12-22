# Early returns in native loops and repeated record predicates

December 20, 2026 · Windows x64 · Candidate under test

## Confirmed error in the previous release

The [Entryproof comparison](../.cache/listbound/entryproof_control.log) used a fresh private cache for each program and executable. In the following program, Entryproof's Windows `run --native` printed False for both 0 and 9. Stock Python printed True. With `all(x != n for x in range(10))`, the previous launcher printed True instead of False for the same two inputs. Both executables returned the right values for 12. The corrected diagnostic executable matched Python in all six comparisons, including the first and last matching elements. Use stock Python for affected scripts until production verification is complete.

```python
import sys

def choose(n):
    return any(x == n for x in range(10))

def wrapper(n):
    return choose(n)

print(wrapper(int(sys.argv[1])))
```

CPython 3.14 can compile this reduction to an iterator with one return inside the loop and a different return on exhaustion. The [stencil compiler](../src/recompyler/_stencil_compile.py) lowers yielded loop bodies recursively. Each nested body used to patch its own return jumps to its end. That end was the loop backedge, so the exhaustion value overwrote the decisive value. The bug also allowed later code to run despite a decisive answer.

A function now owns its return edges, result kind, owner and moves. Lowering fragments of its loop body share this state. Only the enclosing function patches those jumps. Independently inlined functions and generators still receive independent state. Scalar and tuple exits share the ordinary joins. Unsupported nested reference returns decline. The [regressions](../tests/test_native_run.py) exercise first and last hits, exhaustion, early exits before division by zero, reachable exceptions, mixed scalar types and tuple results.

## Repeated record scans

The [first refusal](../.cache/listbound/declines.log) for the two optional-record programs occurred at list construction. A mixed list of records and None had no single native layout. A repeated list also retained a subsequent append.

The [new pass](../src/recompyler/_native_predicates.py) uses the existing record declaration, driver input and lexical binding checks. It handles a direct, pure any or all reduction over a positive constant repetition of a private list with optional appended elements. For a fixed call, if the first traversal gives a decisive value or raises, no later copy is visited. Otherwise every repeated traversal has the same neutral result. Scanning one block followed by the tail preserves evaluation order. Appended records remain after the block in original order.

Only a direct truth filter can discard None. A proven leading guard can exclude an otherwise unrepresentable field on a neutral row. A reachable opaque field declines. Constructors must store arguments directly. Numeric fields can be widened only when exactly representable and observed exclusively by truth or numeric comparison. The compiler still executes the comparisons using the normal reduction path. Input thresholds remain live across launches. The pass declines mutations, escaping lists, computed fields, uncertain predicates and inexact conversions.

## Evidence and limits

- [Prior planner](../.cache/listbound/pred_before.log) and [candidate](../.cache/listbound/pred_rescan.log) checked all 159 source digests. All 102 accepted recipes from the [private list candidate](NATIVE-PRIVATE-PREFIX-2026-12-19.md) stayed byte-identical. Only `ref_any` and `ref_all` were added. Acceptance reached 104. Entryproof's audited residency remains 98.
- The first diagnostic build reproduced the incorrect exhaustion result. After the return fix, [both archived scripts](../.cache/listbound/pred_check.log) matched the expected output hashes in a fresh native launch and on a second invocation with the copied executable alone.
- [Independent checks](../.cache/listbound/pred_controls.log) compared 100 native outputs with separate stock Python processes. Inputs included both signed 64-bit limits, exact powers of two, neighboring integers around the binary64 precision boundary, negative values and fractions.
- The [diagnostic build](../.cache/listbound/pred_stage.log) used a matching [adapter](../.cache/listbound/pred_adapter.log) and [50 frozen modules](../.cache/listbound/pred_freeze.log). As in the prior study, this reduced distribution used separate assembler data, size optimization for the launcher and disabled optimization for the adapter translation unit. No throughput inference is valid under the 1% CPU and 64 MiB job limits.
- The [combined launcher run](../.cache/listbound/pred_combined.log) passed 68 tests with 226 deselected. This includes the new direct regression and the 38 earlier list-related cases. The [hosted private-list suite](../.cache/listbound/host_tests.log) passed 22 tests on the matching adapter. These are focused checks.

## Release work remaining

Prioritize reproducing the six-case comparison on a new production distribution. Run the full native launcher suite, hosted checks, and serial release audit before changing the baseline. Measure fresh and prepared processes against stock, bundled Python and Entryproof. Compare any and all with short inputs, early matches and full traversals. A previous wrong answer is never a useful speed comparison. Keep background drain separate from foreground time and hosted completions separate from residency.

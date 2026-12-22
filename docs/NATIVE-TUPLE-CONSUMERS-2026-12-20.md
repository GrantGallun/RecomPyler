# Integer tuple consumers and closed literal choices

December 20, 2026 · Windows x64 · Diagnostic candidate

## What declined

The [source scan](../.cache/listbound/period_declines.log) grouped all 53 declines from the [periodic output candidate](NATIVE-PERIODIC-OUTPUT-2026-12-20.md) by the first blocking decision after a simple input probe. These are planning failures, independent of process timing.

| First decision | Count |
| --- | ---: |
| Driver encountered another statement with observable behavior | 12 |
| Import or unconditional failure check | 10 |
| Unsupported direct list elements | 10 |
| Unsupported function body or name | 9 |
| Closed driver argument or helper call | 5 |
| Array import or fresh construction proof | 3 |
| Record layout proof | 1 |
| Module name or unbound input | 2 |
| Inlined call arguments | 1 |

The nine rejected functions all computed sums of tuple hashes. Four other programs accumulated tuples of pairs before reporting length and hash. Substituting simpler consumers exposed existing support for the underlying loops, slices, zip, range construction and indexed reads. Five callers also constructed index lists through a function with string-dependent returns.

## Shared mechanisms

[Closed binding analysis](../src/recompyler/_native_bindings.py) already validates all supplied arguments before it erases an unused parameter. Its [literal choice pass](../src/recompyler/_native_choices.py) selects a return only when every call agrees on each reached comparison of literal strings. The function must have single-return branches and an expression fallback. Disagreement leaves the decision in the function. A selected concatenation, reverse slice or repeated fixed tuple expansion over exact list arguments can become ordinary loops building a new list. The original statement still undergoes Python compilation. No application expression runs at planning time.

The [tuple consumer analysis](../src/recompyler/_native_hashes.py) admits exact integer and boolean fields on 64-bit CPython 3.14 with the expected integer hash modulus. The [stencil compiler](../src/recompyler/_stencil_compile.py) lowers fixed tuples and immutable typed columns. The [dependency and allocation checks](../src/recompyler/_stencil_dependencies.py) require scalar operands for private helpers 304 through 306. Tuple length moves out of its owned descriptor before a helper reads it. The [launcher](../tools/native_run.h) applies CPython's signed integer remainder and reserved-value rule only to integer fields. A nested tuple's completed hash enters the outer calculation unchanged. The unsigned accumulator wraps at 64 bits. The reference implementation is in the local fork's [tupleobject.c](../../cpython-rp-pgo/Objects/tupleobject.c) and [pycore_tuple.h](../../cpython-rp-pgo/Include/internal/pycore_tuple.h).

Two transformations share those operations.

- A private append-only list observed solely by terminal length and tuple hash becomes a rolling hash and count. Each successful append contributes once in source order. For the four pair programs this removes the output list of 524,288 pairs. The result still consumes every pair in original order.
- A zero-seeded integer hash total observed only by the final print becomes a sum of floor quotients and nonnegative remainders in base 10⁹. Checked scalar operations normalize the two words. Output tag 163 renders them directly, including negative values. Either limb overflowing requires Python replay. Arbitrary precision arithmetic inside the general compiler remains open.

An early test of the second transformation printed 3000000005 for an unrelated return of the pair (3, 5). That prototype is obsolete. The corrected proof requires a unique exit for the total. The [launcher regression](../tests/test_native_run.py) checks the pair and the zero-iteration return. The [binding tests](../tests/test_native_bindings.py) cover conflicting calls, exact list construction, tuple arguments and shadowed names.

## What ran

The [reduced distribution](../.cache/listbound/views_stage.log) used the [matching adapter](../.cache/listbound/tuple_adapter.log), [53 frozen modules](../.cache/listbound/views_freeze.log) and a [diagnostic link](../.cache/listbound/views_link.log). The adapter used disabled optimization and the launcher used size optimization. Checks ran serially in jobs with idle priority, 1% CPU and 64 MiB total commit.

- [All 159 inputs](../.cache/listbound/views_rescan.log) matched their source digests. Of those, 119 planned. All 106 previous recipes were identical. The additions were four pair streams, four indexed tuple sums and five list projections. This leaves 40 offline declines.
- [Fresh and cached standalone checks](../.cache/listbound/views_check.log) matched all 26 expected stdout digests. The second launch used only a copied executable with the populated cache. Totals included −5614549357654011364200 and 38465833752637178386400.
- The [isolated worker](../.cache/listbound/views_worker.log) ran each of the 21 additions since Entryproof as child, native, reused and reused. All stdout hashes matched. Three independent periodic drivers took a child fallback after initial native execution and reused their images on a subsequent valid request.
- The [return check](../.cache/listbound/views_returns.log) reproduced the four prior wrong answers on Entryproof and none on this diagnostic build. Continue to use stock Python for [affected scripts](NATIVE-INLINE-RETURNS-2026-12-20.md) until production verification.
- [136 selected launcher tests](../.cache/listbound/views_combined.log), [96 binding and tree tests](../.cache/listbound/views_bindings.log), [31 driver tests](../.cache/listbound/views_driver.log), [57 scan and floating reduction tests](../.cache/listbound/views_layout.log) and [22 hosted list tests](../.cache/listbound/views_host.log) passed. These are 342 focused checks. The [30 initial tuple tests](../.cache/listbound/views_hash.log) are already in the launcher count.

## Production gates and next work

This is a measured change in plan coverage and storage requirements. It does not establish a speedup, a new release or 119 resident applications. Keep the 98-application Entryproof audit separate and retain its correctness warning.

- The [standalone wide-output harness](../.cache/listbound/views_wide.log) matched all 6,400 stock integer pair and nested tuple hashes. It rendered 4,176 valid pairs of limbs, rejected 2,224 invalid remainders and verified that each result required room for its terminator.
- The [remaining-decline trace](../.cache/listbound/views_remainder.log) confirmed 40 current declines. Source line tracing resolved the four returns previously grouped at cleanup. Three failed the array gate and one failed class layout.
- For the next production distribution, verify the six-case inlined-return comparison first. Include the new modules and the modified driver, bindings, dependency checks and launcher in the package and frozen-module audit. Then run the full serial suites and worker audit. Measure fresh and populated whole processes against stock, bundled Python and prior releases. Keep foreground time, background drain, hosted completions and actual worker residency separate.
- The nine indexed reductions still compute a tuple for every traversal of repeated rows. Investigate evaluating a stable period once for exact integer addition. Require replay-safe bounds, pure row reads, repeatable index sources and correct handling of an empty or negative repetition. This argument cannot be applied to the order-sensitive outer tuple hash. Other unresolved groups include mixed reference identity and declaration ordering.

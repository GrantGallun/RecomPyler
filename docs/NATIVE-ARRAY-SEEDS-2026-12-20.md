# Fresh numeric arrays in the standalone compiler

December 20, 2026 · Windows x64 · Diagnostic build

The [previous scan](NATIVE-ROW-PERIODS-2026-12-20.md) separated constructor restrictions from import availability. The [planner](../tools/_native_run.py) still requires the built-in array module and checks all references to the imported name. It now admits an omitted seed, an unstarred literal list, or a comprehension. Either order of repetition can supply a fresh list, regardless of its width. A named seed, an alias captured through an assignment expression, or an unpacked argument cannot authorize a storage transfer.

## One numeric representation

The [compiler](../src/recompyler/_stencil_compile.py) recognizes the resolved constructor on the operand stack followed by the two-argument call. A list literal reaches it through BUILD_LIST or LIST_EXTEND. Both deliver evaluated fields directly to the constructor. Ordinary lists and arrays share the column allocator, fill and indexed stores. The empty case supplies a zero length and still owns an independent typed buffer.

Signed 64-bit arrays accept integer and boolean fields. Double arrays accept those and double fields. Scalar conversion uses the shared numeric cast and gives each converted value its own slot. An evaluated list with several conversions cannot overwrite an earlier value. Comprehensions and repetitions must already have the exact storage type to transfer their allocation. The array marker persists across multiplication, so list-only operations and list formatting cannot observe an array as a list. Other typecodes and unsupported conversions decline.

## Checks

Four new [launcher cases](../tests/test_native_run.py) produced Python results but missed native execution on the [previous build](../.cache/listbound/seed_before.log). The [first reduced build](../.cache/listbound/seed_stage.log) passed [19 array checks](../.cache/listbound/seed_hash.log), [57 layout and floating reduction checks](../.cache/listbound/seed_layout.log) and [22 hosted list checks](../.cache/listbound/seed_host.log). All [90 independent comparisons](../.cache/listbound/seed_controls.log) matched stock.

The first build still required a singleton for a repeated seed. A two-column test with repeated three-element integer and two-element double seeds exposed this restriction. The final planner uses the same freshness check for both multiplication orders and for direct lists. The compiler and hosted adapter are unchanged between these builds.

The [final diagnostic build](../.cache/listbound/seedwide_stage.log) accepts [120 of 159 pinned programs](../.cache/listbound/seedwide_rescan.log), with all 119 prior recipe digests unchanged. The only addition is repeat_load. Its [fresh and executable-only runs](../.cache/listbound/seedwide_check.log) matched the pinned output hash, including the exact hexadecimal floating-point result. Both runs reported one SIMD loop and 1,199,996 SIMD items. Whole-process timings remain unverified.

Both groups of final launcher checks passed, covering [10 execution cases](../.cache/listbound/seedwide_hash.log) and [11 guard cases](../.cache/listbound/seedwide_guard.log). The [private worker](../.cache/listbound/seedwide_worker.log) matched all 22 additions since Entryproof through child, native and two reused requests. Three separate fallback checks recovered the existing recipe after a child request. The [six inlined return controls](../.cache/listbound/seedwide_returns.log) reproduced four errors on Entryproof and none on this diagnostic build.

An [initial comparison](../.cache/listbound/seedwide_controls.log) expected native execution for a tuple containing a hexadecimal string. Its output matched Python through fallback. The float renderer currently handles direct output, but embedding that string inside a tuple also needs Python representation and quoting. Keep the guard. The [separate comparison](../.cache/listbound/seedwide_extra.log) retained this source as a fallback control and covered numeric tuples, scalar hexadecimal output and repeated comprehensions on the native path. Empty input to sum without an explicit seed gives integer zero, so calling hex as a float method must replay the Python exception.

The complete [comparison script](../.cache/listbound/seedwide_all.py) then matched stock on [125 cases](../.cache/listbound/seedwide_all.log). It checks both ends of signed 64-bit range, rounding around 2⁵³, negative zero, boolean conversion, storage ownership, scalar and repeated seeds, invalid element types, evaluation errors, recovery and Python array representation. The full count includes the earlier controls.

## Next checks

The [remaining 39 declines](../.cache/listbound/seedwide_remainder.log) include two SciMark inputs that now pass array validation but fail the record layout check. Their module setup includes class inheritance, methods with special behavior and a table referring to function and class objects. An unused declaration can still execute Python. Preserve those checks. A separate opportunity is to use the private row builder for newly sliced numeric lists that escape into another list. Verify independent mutations, clipping, strides and empty slices. Refuse live references where copying would destroy aliasing.

The Windows diagnostic jobs ran serially at idle priority with a 1% CPU limit and a configured 64 MiB total job limit. Windows reported a 64.81 MiB peak in the first layout test batch. The final array tests ran in smaller groups. No production distribution or broad timing panel ran. Repeat the [Entryproof correctness check](NATIVE-INLINE-RETURNS-2026-12-20.md) first on a production build. Audit serially and compare fresh and prepared whole processes with stock, bundled Python and earlier releases. Measure residency, hosted completions and worker drain separately.


# Closed callbacks and bounded native output

December 20, 2026. Local diagnostic build following [long numeric columns](NATIVE-LITERAL-COLUMNS-2026-12-20.md). The [pinned set](../tools/kernel_lab/native-work-159.json) now yields 136 native plans out of 159. The [rescan](../.cache/listbound/cb_rescan.log) checked every source hash and preserved all 135 previous plan hashes. Only `spectral` was added. The worker completed it natively and reused the result code twice. No production release, panel residency estimate or speedup measurement was made.

## Lowering

The [stencil compiler](../src/recompyler/_stencil_compile.py) carries a resolved function through standalone calls as a compiler value. Calling it still checks identity, namespace, active calls, argument binding and inline depth. No runtime Python callable enters the recipe. An opaque use, escape or invalid binding declines.

For an immediate unary call with a newly built tuple containing a numeric sequence, the inliner shares the hosted leading-unpack proof. The callee must match the resolved target, unpack the right number of fields into distinct locals and never reuse the tuple argument. The proof excludes jumps back into the prologue and unsafe writes. Replacing the original instructions with NOPs preserves branch indices. Existing scalar copies and borrowed sequence descriptors bind the fields. A direct `len(list(xs))` or `len(tuple(xs))` on a known numeric sequence can use the existing length. Stream consumption stays eager.

A loop may start with an integer list and produce floats after its first call. On a failed whole-body bind at a repeated site, record the affected code and local name. Retry once with a tagged owner from the first read. This preserves the seed on zero trips. Enumeration reads the current numeric tags. A repeated call can return a numeric sequence only when the callee allocated that owner, the returned base is unambiguous and existing reuse checks prove the old contents dead. No new recipe opcodes were needed.

## Why planning alone was insufficient

The [first candidate](../.cache/listbound/cb_check.log) saved a recipe but fell back on the full result. The [size comparison](../.cache/listbound/cb_compare.log) showed that 5,033 output bytes exceeded the old 4,608-byte buffer. Smaller variants completed. The [launcher](../tools/native_run.h) and [worker](../tools/native_engine.h) now use one private result type. The initial allocation stays inline. Growth doubles on demand to a maximum of 65,536 bytes including the terminator, with separate space for the worker’s final CRLF. Internal newlines count toward the limit in the encoding used by each sink.

The formatter checks space before adding sizes and rebases a repeated prefix after a move. Only a completed result reaches the sink. Failure discards the private output before fallback. Both callers release heap storage, including on worker send failure. An [isolated MSVC check](../.cache/listbound/cbout_alloc.log) forced moves and then failed each of four growth calls in turn. It checked previous bytes, cleanup, the 65,535-byte boundary, CRLF space and rejection of SIZE_MAX.

## Evidence

The reduced distribution is `.cache/listbound/cbout/dist` with the matching adapter and frame provider from `.cache/listbound/cb_host`. The [staging log](../.cache/listbound/cbout_stage.log) records the compiler and ABI digests. The /Od launcher is for correctness only. Logs and scratch checks linked here are machine-local. Jobs ran serially at idle priority with 1% CPU and a configured 64 MiB Windows job limit. Windows reported 65.0 MiB peak on the independent comparison job.

- [Fresh and bare launcher](../.cache/listbound/cbout_check.log) matched the pinned source and stdout hashes in `native-cold` and `native-run`. The plan uses 57 slots, seven arrays, 279 instructions and 27 fusion groups. [Four sizes](../.cache/listbound/cbout_widths.log) matched twice with 164, 1,439, 4,267 and 5,033 bytes.
- [Forty independent programs](../.cache/listbound/cbout_cases.py) produced [144 matches](../.cache/listbound/cbout_independent.log) against stock Python. There were 32 fresh native runs, 92 standalone runs, four exception replays, ten ordinary Python results and six Python errors. Cases include aliases of the seed, negative and zero trips, signed zero, integers above 2^53, enumeration offsets, changed callbacks, arity errors, observable output and mutation.
- A [private worker](../.cache/listbound/cbout_worker.log) checked all 38 additions since Entryproof against pinned output hashes on child, native and two reused requests each. Three independent controls followed child, native, child, reused through excess output, division by zero or a nonpositive repetition count. [Fresh and cached replay](../.cache/listbound/cbout_replay.log) also preserved an index error without partial output and the integer 9223372036854775811.
- [Formatter boundary tests](../tests/test_native_sequence_output.py) cover 4,607, 4,608, 65,535 and 65,536 bytes plus recovery. [Launcher tests](../tests/test_native_run.py) exercise growing cyclic output, replay and callbacks. [Planner tests](../tests/test_native_callbacks.py) require explicit declines for unsafe cases and equal plans for redundant length conversions.

All 219 selected pytest cases passed across the following runs.

| Scope | Passes |
| --- | --- |
| [Callback planning](../.cache/listbound/cbout_unit.log) and [launch](../.cache/listbound/cbout_live.log) | 16 + 4 |
| [Sequence output](../.cache/listbound/cbout_sequence.log), [cyclic output](../.cache/listbound/cbout_cycle.log) and [compound results](../.cache/listbound/cbout_compound.log) | 20 + 35 + 19 |
| [Hosted lists](../.cache/listbound/cbout_host.log), [admission](../.cache/listbound/cbout_admit.log) and [ownership](../.cache/listbound/cbout_alias.log) | 22 + 22 + 44 |
| [Literal columns](../.cache/listbound/cbout_lists.log) and [record projections](../.cache/listbound/cbout_reference.log) | 8 + 29 |

## Next checks

First on a production build, rerun the [inlined predicate return regression](NATIVE-INLINE-RETURNS-2026-12-20.md). The [current comparison](../.cache/listbound/cbout_returns.log) reproduces four incorrect results in six checks on Entryproof and zero here. Then run the serial release audit and measure whole processes against stock, bundled Python and prior releases, separating fresh and populated caches, drain, native completion and worker reuse. Include short calls and large output to check planning and allocation costs.

The [23 remaining first refusals](../.cache/listbound/cb_remainder.log) group into ten validation failures, five observable driver statements, three class layouts, three unsupported list cases and two module-name checks. Trace the validation and module binding failures before extending admission. Investigate virtual-slot consumption in distinct literal columns independently of physical packing.

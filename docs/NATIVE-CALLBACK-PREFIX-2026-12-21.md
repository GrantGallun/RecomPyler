# Prefix79 · Fast locals across callbacks and short object loops

December 21, 2026. The Windows [portable release](../.cache/prefix79c/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `242b432b213a404c0710ec8e89ac15984d225ee638682afbc3118eae7105fcd5`. Compare with [Watch78](NATIVE-FRAME-OBSERVERS-2026-12-21.md). The packaged source change is confined to [typed lowering](../src/recompyler/ir/typed.py). Ordinary training and cached execution still use Python. The launcher’s explicit `run --native` option and its worker retain their separate behavior.

## Which references can survive Python code

[Watch78 traces](../.cache/watch78b/prefix.log) showed 32 exits at the second call in a function that computes `p += cb(x+1)`. Python reads the local before it invokes the callback. Reloading the local afterwards could read a replacement. Holding one extra strong reference until addition changes what the callback or special method can observe. The [first experiment](../.cache/prefix79/life.log) exposed a reference count of 3 instead of 2 in a custom in-place addition after a return to the interpreter. Discard that build.

CPython 3.14 marks certain fast loads as borrowed when the local keeps the object alive through the consuming instruction. See `optimize_load_fast` in the fork's Python/flowgraph.c, the locals proxy in Objects/frameobject.c and the borrowed stack representation in Include/internal/pycore_stackref.h. Writes through the proxy retain the previous value on the frame. Deleting the fast local through the proxy fails.

The compiler records the result IDs of single and paired borrowing loads of object locals backed by the active frame. Only optimized, non-generator functions on this fork without cell variables qualify. Aliases resolve to their source. A proven borrow may stay below the call arguments on the stack, pass through a generic operation without an extra reference and resume with the borrowed stack tag. The usual reference transfer rules still apply to containers. Unknown object lifetimes and virtual operands retain the existing restrictions. The rule gives no new permission to inline frames or suspend a borrow.

The [nine saved training inputs](../.cache/prefix79/survey.log) showed three refusals at this guard. [Replaying the same inputs](../.cache/prefix79/surveyctest.log) removed the one at DeltaBlue’s `Planner.incremental_remove` offset 314. Two in Meteor’s `solve`, at 214 and 382, remain outside the proof. [Eight direct variants](../.cache/prefix79/prefixctest.log) ran through both synchronization sites. The [new tests](../tests/test_ir_callback_prefix.py) exercise 200 numeric calls each for addition and in-place addition, followed by local replacement, attempted deletion, tracing, exceptions, weak references, reference counts and finalization. [Eleven process cases](../.cache/prefix79c/life.log) matched across stock, bundled Python, Watch78 and Prefix79. See also [local edits](../.cache/prefix79c/edits.log) and [other callback positions](../.cache/prefix79c/active.log).

## Choosing a loop entry

The [second experiment](../.cache/prefix79b/times.log) preserved borrow semantics but increased DeltaBlue’s background time from about 2,397 to 2,518 ms and emitted another loop entry. A short loop can require Python on every iteration through a descriptor or comparison even without a call instruction. The existing graph traversal now accepts a predicate to find a path to the loop latch that avoids generic operations. It checks the latch itself as well. During automatic cache construction the existing screen for loops under 48 operations skips a short loop with no such path and no qualifying unboxed arithmetic. Optional operations with a bypass, larger loops and explicitly requested compilation retain their prior eligibility.

[Eight independent loop controls](../.cache/prefix79c/loops.log) used eight rotating repeats per implementation. Skipping the outer property loop reduced first background time from 296 to 229 ms and repeat median from 37.72 to 26.53 ms. The property itself still had 432,000 attempts and two exits. Stock took 26.09 ms and bundled Python 23.13 ms. Optional property access retained both loop entries. Comparison training fell from 308 to 220 ms while its repeat changed little. Numeric accumulation still cost 37.59 ms against stock’s 28.25 ms.

[Callback controls](../.cache/prefix79c/resume.log) used 16 rotating repeats. Separate statistics runs changed from 48 attempts, 16 exits and retirement to 24,000 attempts without an exit. The mixed callback repeat median fell from 20.29 to 18.58 ms and the variant without edits fell from 19.96 to 18.16 ms. With more work in the caller, the repeat improved from 22.62 to 21.42 ms but initial background time rose from 296.94 to 306.58 ms. A reduction in exits does not guarantee faster launches.

## Is ordinary compilation paying back its cost?

The [16-program process comparison](../.cache/prefix79c/times.json) includes real programs and controls selected to exercise training and callbacks. It used a private cache, one fresh launch and eight rotating repeats per program. The first input can differ from the repeat input. These are sums in milliseconds over all 144 launches of each implementation, excluding separate statistics runs. Sum field 0 for foreground and field 2 for drain on every launch. The test waits for descendants between launches. A foreground user may overlap that work.

| Implementation | Fresh foreground | Repeat foreground | Background drain | Total |
| --- | ---: | ---: | ---: | ---: |
| Stock Python | 598.33 | 4,679.62 | 4.47 | 5,282.42 |
| Bundled Python | 579.25 | 4,474.82 | 4.56 | 5,058.63 |
| Watch78 | 639.87 | 4,358.19 | 10,261.37 | 15,259.43 |
| Prefix79 | 639.28 | 4,318.19 | 10,069.84 | 15,027.31 |

Prefix79 beat stock on 3 of 16 fresh foregrounds and 9 of 16 repeat medians. The repeated foreground savings do not offset training at this frequency. SciMark FFT saved about 39 ms per repeat against stock for about 798 ms in first-launch overhead including drain. It would need about 21 repeats at the same saving. The long caller cost 34.62 ms per repeat against 25.70 ms for stock and added about 875 ms on the first launch. Repeating that workload at the same cost cannot recover the initial investment.

The [entry comparison](../.cache/prefix79c/report.log) accounts for all changes from 89 records to 84. DeltaBlue drops `Planner.add_constraints_consuming_to` offsets 72 and 120 and `Planner.remove_propagate_from` offsets 400 and 448. Offset 554 goes from 13 to 33 attempts with the same 13 exits. Meteor drops a loop at offset 70 that exited on all 16 attempts. Some omitted loops completed natively on Watch78. Entry count alone cannot determine whether generating them was worthwhile.

The [explicit controls](../.cache/prefix79c/explicit.log) measure a separate execution mode. For the full 159-program process comparison see [Start77](NATIVE-START-ADMISSION-2026-12-21.md). The compiler should keep explicit behavior opt-in while measuring which ordinary programs justify the cost of compiling. Neither the 159 worker histories nor the earlier explicit timings predict ordinary launch performance.

## Integrated comparison with Watch78

[Four alternating orders on eleven ordinary programs](../.cache/prefix79c/post.json) used a fresh process and three repeats in each private cache. Every launch matched stock output. Separate statistics runs checked every changed entry. Totals from the [report](../.cache/prefix79c/report.log) include time after the foreground exits, even when later input starts training.

| Time over 44 sequences, ms | Watch78 | Prefix79 |
| --- | ---: | ---: |
| Fresh foreground | 1,858.81 | 1,865.95 |
| Repeat foreground | 4,987.60 | 4,937.58 |
| Drain across all launches | 37,901.98 | 37,224.70 |
| Total | 44,748.39 | 44,028.23 |

The total fell 1.61%. Prefix79 won 26 of 44 pairs and 9 of 11 program totals. DeltaBlue accounted for about 410 ms of the 720 ms saving. Its [median initial drain](../.cache/prefix79c/paired.log) fell from 2,447 to 2,343 ms while repeat time rose from 27.18 to 27.26 ms. Meteor’s repeat also rose, from 85.84 to 86.56 ms. Rebinding and the changing late input cost 6 and 15 ms more across their four sequences. The clearest gain is lower training cost on DeltaBlue. Foreground changes are small enough that timing variation matters.

## Verification and recovery

- The [serial audit](../.cache/prefix79c/audit.log) used [the original fixtures](../.cache/parity-1215/fixtures). All 159 worker histories still start in a child, then execute natively, then reuse the image. The audit matched 477 outputs and 168 function records and passed 114 checks. [Archive and opcode checks](../.cache/prefix79c/verify.log) confirmed 2,305 archive files and reuse on all 37 controls. [Direct planning](../.cache/prefix79c/payloads.log) agreed with Watch78.
- [280 independent variants](../.cache/prefix79c/positive.log) matched stock on fresh and isolated cached launches. The [permutation oracle and inverted assertions](../.cache/prefix79c/oracle.log), [six dependency checks](../.cache/prefix79c/shadow.log), [eight alias controls](../.cache/prefix79c/variants.log) and [loop and mutation controls](../.cache/prefix79c/semantics.log) passed.
- Staged and shared runs each passed [108 backend](../.cache/prefix79c/shared-backend.log), [85 selected typed](../.cache/prefix79c/shared-lists.log), [38 admission](../.cache/prefix79c/shared-admission.log), [26 training](../.cache/prefix79c/shared-training.log) and [1,372 launcher tests](../.cache/prefix79c/shared.log). A [separate historical run](../.cache/prefix79c/historical.log) passed 27 of 38 with the same 11 failing IDs as Watch78. These include monitoring, cold recovery, loop lifetime and mixed result cases. The full suite remains open.
- The [source and test patch](../.cache/prefix79c/prefix.patch) has SHA-256 `31c9a93cf8f9a9873923b3e4d51cdaba03ffe6bcf8287b7c1ce55635e54ae25c`. Prior [source](../.cache/prefix79c/previous.zip) and [generated files](../.cache/prefix79c/previous-adapter.zip) were backed up before applying it and [refreshing the adapters and compiler stamp](../.cache/prefix79c/refreshed.log). Recheck with `python -I -B .cache/prefix79c/integrate.py --check` and `python -I -B .cache/prefix79c/identity.py --shared`. These check 316 release inputs, the new test, the launcher recipe ABI, the compiler stamp and all three generated files. The shared working tree contains changes beyond historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602`.

## Next work

Estimate how much ordinary training could be avoided before starting the compiler process. Compare the same inputs with training suppressed for measurement and count foregone repeat savings. Start with the long caller, a numeric loop that benefits, and changing inputs that must remain eligible for later promotion. Keep the ordinary path’s startup hooks and interpreter semantics. Test whether later hot events still trigger discovery after a decision to defer compilation. Preserve explicit policy. Compare saved repeat time with compilation time across complete process trees before proceeding.

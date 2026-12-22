# Shared call checks and callback visibility

December 19, 2026 · CPython 3.14.4 · Windows x64

[Callshape](../.cache/callshape/final/recompyler-0.2.0-win-amd64.zip) follows [singleop](NATIVE-GENERIC-CALLS-2026-12-19.md). The [archive comparison](../.cache/callshape/files.log) records SHA-256 `d57511e46d6f8e6313a87361fb3a7ce86191236d46acf4cf064bddf8c9ed79bc`. Preserve singleop for comparisons. Its emission experiment grouped checks by the argument count and whether the caller owned a reference to the callable.

## What can execute Python?

In the [original comparison](../.cache/callshape/original.log), stock Python exposed the caller's current local value of 1,070 to an equality method and returned the callback's replacement, 444. An exact list or tuple can contain a Python object with a user-defined comparison. Searching it in the trained caller hid the local and returned 1,070. Adding a colliding key to an exact set had the same problem. A bound dictionary method had a separate failure. Its dictionary survived, but releasing the last reference to the method ran a weak-reference callback. It saw the previous value of 1,001 and wrote 777. Native execution overwrote the change. Both new [tests](../.cache/callshape/red.log) failed.

An independent [lookup probe](../.cache/callshape/lookup-old.log) forced generic lowering by withholding adaptive type feedback. An exact dictionary and a simple integer key could still call a resident key's equality method. An early test for an existing key in a defaultdict executed that comparison and the actual operation executed it again. Set membership also lost a callback mutation. The [lookup regression](../.cache/callshape/lookupred.log) reproduced the lost update.

The packaged [method checks](../.cache/callshape/newprobe.log) and [lookup checks](../.cache/callshape/lookup-new.log) now matched the Python results with the local visible and one equality call. The [focused suite](../.cache/callshape/lookupgreen.log) passed all six cases. The [durable tests](../tests/test_typed_tier.py) include a missing-key factory, frozenset membership, callback releases, integer state changes, a repeated call signature and a unique signature.

## One decision about the operation, another about releasing its inputs

The [typed emitter](../src/recompyler/ir/typed.py) checks the lifetime of each owned operand, including the callable, before selecting the path that may skip publication. The existing release check covers weak references and receiver lifetime. The invocation check can then take a fixed number of object pointers. A module needs at most one such helper per positional argument count. Each site still supplies the actual callable, receiver and operands. A helper with one site is available for LLVM inlining. A second site makes it non-inlinable. There is no cache of a previous runtime answer.

A bound method and a method descriptor have different layouts. Decode those layouts separately, test receiver presence, then share one method-definition switch and argument check. Search methods that may compare arbitrary sequence elements, set operations that may hash or compare user objects and bytes methods that may request user buffers from elements now publish the frame. Ordinary explicit calls to an unbound descriptor still use Python's receiver checks.

Generic subscription, membership and dictionary methods share one check for hashing the incoming key and comparing stored keys. An exact dictionary must pass the existing layout, key and watcher checks. A defaultdict now uses the synchronized path without a trial lookup. Generic set membership also synchronizes. The separate specialized probes keep their guards. This does not establish that all possible C API callbacks are covered.

## Code size on identical observations

The [replay](../.cache/entrywork/ir.py) uses each bundle's own runtime and the same four external snapshots. Exclude the eight entries for the four small scalar controls. Each remaining row covers the same 13 external entries.

| Emitter | LLVM input characters | Object bytes |
|---|---:|---:|
| [Singleop](../.cache/singleop/replay.log) | 4,593,061 | 482,832 |
| [Earlier emission-only experiment](../.cache/singleop/guardprobe.log) | 4,329,562 | 449,784 |
| [Callshape](../.cache/callshape/replay.log) | 4,141,863 | 412,128 |

The [site count](../.cache/callshape/shapes.csv) shows 25 checks in seven entries, grouped into 16 helpers before optimization. There were 12 references to the common dictionary check. Across all 13 entries, LLVM input fell 9.8% and object bytes fell 14.6% compared with singleop. The changes include more conservative admission for operations that could run Python. Code size alone cannot distinguish their contribution to timing.

## Runtime binding scope

The [first CLI run](../.cache/callshape/typed.log) found one unexpected cache hit. The partition program reads a list and never writes to a mapping. Its prior trained object referred to `collections.defaultdict` because of the speculative lookup. Its new object has no such relocation. Replacing that unrelated binding can now keep the trained entry. The result still matches the interpreter.

The [CLI regressions](../tests/test_typed_run_cli.py) check both sides. The partition reader must keep its hit. A generic mapping writer using a string key still emits the relocation. It must hit with the real type and decline the cached entry with a replacement class bearing the same name. The [two focused processes](../.cache/callshape/guard.log) passed. An earlier integer-index control followed a different specialization and retired after guard exits. It could not test the generic store's dependency.

## Release checks

The [typed batches](../.cache/callshape/batches.log) passed 113 tests in groups of at most nine. The [native tests](../.cache/callshape/focused.log) passed 337 and [warm setup and packing](../.cache/callshape/warm.log) passed 36. The [full serial CLI rerun](../.cache/callshape/typed-final.log) passed 109 with one concurrent test excluded. Total 595. Only tests changed between the first CLI run and this rerun.

The [serial audit](../.cache/callshape/audit.log) checked the pinned sources in `.cache/parity-1215/fixtures` against [the work manifest](../tools/kernel_lab/native-work-159.json). All 477 outputs matched, the 168 function records were unchanged and 114 checks passed. The [resident plans](../.cache/callshape/payloads.log) were byte-identical across all 98 resident applications. The other 61 still required a Python child. Additional checks covered [launcher and recipe combinations](../.cache/callshape/variants.log), [direct compilation](../.cache/callshape/direct.log), [callbacks](../.cache/callshape/callbacks.log) and [effects after guard exits](../.cache/callshape/effects.log).

## External applications

The [first order](../.cache/callshape/paired.log) and [reverse order](../.cache/callshape/reverse.log) each ran six rounds per application. Each round used stock CPython, the bundled interpreter and the two launchers, with fresh and populated caches for each launcher. The [harness](../.cache/callshape/paired.py) compared process results and file changes, then waited for descendants before measuring another launch. Each [combined ratio](../.cache/callshape/combined.log) divides a reference median by the callshape median, then takes a geometric mean over nine programs. Above one favors callshape.

| Reference | Fresh cache | Prepared cache |
|---|---:|---:|
| Stock | 0.851× | 0.979× |
| Bundled Python | 0.865× | 0.994× |
| Singleop | 0.962× | 1.016× |

Against singleop, callshape won 48 of 108 fresh and 60 of 108 prepared process pairs. The application resampling intervals span parity in both cases (0.926–1.007 and 0.974–1.058). Stock was faster cold on all nine program medians. No broad foreground win.

After process exit the total wait for descendants fell from 83.77 to 73.44 seconds across 108 fresh launches, down 12.3%. The first order fell from 41.61 to 36.88 seconds and the second from 42.16 to 36.57. Four programs account for almost all of this time. The tree, PSRO, header embedding and YAML programs finished that wait sooner in 12, 11, 12 and 12 of 12 pairs respectively. This is wall time after exit, including scheduling and observation overhead.

## Matched compute programs

The [first order](../.cache/callshape/matched.log) and [reverse order](../.cache/callshape/replicate.log) time through process exit. Use the same driver for stock Python, plain bundled Python, singleop and callshape. Each order has eight prepared rounds per program following an independent first launch of each release. Pool the rounds before taking each program's median.

| Reference | First order | Reverse order | Pooled ratio | Pooled wins |
|---|---:|---:|---:|---:|
| Stock | 3.506× | 3.493× | 3.482× | 186/192 |
| Bundled Python | 3.557× | 3.499× | 3.504× | 184/192 |
| Singleop | 1.017× | 1.023× | 1.008× | 102/192 |

Seven of twelve pooled medians favored callshape over singleop. First-launch waits after exit totaled 7.49 and 7.19 seconds for singleop, 7.64 and 7.08 for callshape. The separate [four-pair suite](../.cache/callshape/compute.log) measured 13.56× inside the work and 3.34× through exit against stock. The [final file check](../.cache/callshape/final-files.log) verified ZIP integrity and compared the selected packaged modules with the extracted bundle and checkout.

The [object replay](../.cache/callshape/reach.log) compared 25 emitted entries from identical snapshots. Only word scoring changed. Its prepared process ratio against singleop was 0.991×. The other eleven programs measured 1.010× combined, including programs without an emitted entry. The small panel difference cannot be attributed to the shared checks. A separate [emission experiment](../.cache/callshape/unique.log) forced all helpers to stay out of line. Across the same 13 external entries it used 4,141,962 LLVM input characters and 413,976 object bytes, 1,848 bytes more than the shipped choice. No process claim for that experiment.

The [independent callers](../.cache/callshape/mixed.log) each made 45,000 visits per process. The difference is the median of paired times through exit, relative to singleop. Positive means time saved.

| Arguments supplied as callables | Saved ms | Wins out of 16 |
|---|---:|---:|
| Built-ins | 1.46 | 12 |
| Built-ins and Python function | −0.89 | 4 |
| Python functions | −3.00 | 4 |
| Callable objects and built-in | −1.24 | 7 |

The mixed and Python-function runs reported guard exits and a retirement in both releases. Repeat the affected cases before choosing a faster rejection path for a Python callable. Keep publication for callbacks and weak references even if cheaper rejection is possible.

The [round trips](../.cache/callshape/roundtrip.log) compared stock with explicit compilation and automatic dispatch on 24 script launches per lane across default and explicit native modes. All 48 output comparisons matched. Both first launches lacked a trained entry. Each of 22 prepared launches recorded 72 attempts on the imported caller with no exits or retirements, including callback writes and exceptions. The [move](../.cache/callshape/moves.log) and [identity](../.cache/callshape/identity.log) controls matched in 96 and 23 runs respectively.

## Next work

The [short program measurements](../.cache/callshape/untrained.log) used four independent caches per program and checked both first and prepared output. Five short bodies had no usable specialization. Each still left a module file, but the manifest listed no trained module. Prepared launches reported passthrough. Median waits after first exit were 217–228 ms. Three trained controls each reported 180 warm hits. A ninth program used the first tier and needed no worker.

The [feedback replay](../.cache/callshape/eligibility.log) found no additional empty modules in ten captured compute snapshots, four external snapshots and four scalar controls. Twelve of fourteen hot compute observations relied on synthesized feedback. The [worker experiment](../.cache/callshape/workerbound.py) classified only a narrow set of unspecialized instructions, retained source stamps and used the existing path for modules with no hot locations. It checked the ready manifest, module names and source inputs in a separate generation per run. [Across four pairs per input](../.cache/callshape/workerbound.log) the five empty workers saved 166–177 ms in all 20 pairs. This measures a separate worker process and its descendants. It is an estimate of the opportunity, excluded from callshape.

Next move the publisher's positive adaptive evidence check into a lightweight shared module. Apply it before importing LLVM or starting a compile child. Preserve the synthesized overlay, bindings, invalidation, retry behavior and later discovery. Check mixed modules and multiple short callees independently. Avoid a duplicate exclusion list.

The [standalone planner trace](../.cache/callshape/refusal2.log) found three successive obstacles on both pinned permutation inputs. Storing a captured private list method failed first. Direct method calls then exposed a full-slice copy stored as a view, and using an explicit copy exposed the prefix store. Replacing the prefix operation with a full reversal allowed both plans even with a leading literal assignment. This last control changes behavior and was used only to locate the guard. No substitute was executed. Review the hosted guards for saved receivers, copied storage and checked bounds together with the standalone decoder. The two actual fixtures remain child launches.

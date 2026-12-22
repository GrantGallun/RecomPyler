# One C API operation per typed call site

December 19, 2026 · CPython 3.14.4 · Windows x64

The [singleop candidate](../.cache/singleop/final/recompyler-0.2.0-win-amd64.zip) follows [pickref](NATIVE-SCALAR-SELECTION-2026-12-19.md). Archive SHA-256 `2450209d87c7ea584e69e31f8edd82cf80485a5588e033395535509c00f63618`. Preserve the [intermediate frame reload build](../.cache/frametake/final) for attribution.

## Why share the operation

The [last study](NATIVE-SCALAR-SELECTION-2026-12-19.md) found installed entries with no attempts. The captured job still has separate hot starts, independent bindings and no proof that all future calls enter the trained wrapper. Omitting the callee outright loses coverage when it is called directly or the caller falls back. This release retains both. Four more expensive captures each train a single module. Spreading the worker startup cost over more modules would leave these captures unchanged.

The [typed compiler](../src/recompyler/ir/typed.py) previously emitted the same operation, operand cleanup, result handling and exception handoff once on each side of a runtime test. A path that could call Python published all locals and live iterators first. The other path could keep them in native storage. Only one copy ran per invocation.

Now the paths join before the operation. Both have the same strong operands. The original test still controls when to publish. On success, only a path that exposed the frame reloads it and checks for new observers or changes to locals. The result and method receiver already dominate both continuations. Only iterator state that differs across paths needs a join. On failure, a path that skipped publication must first publish the current frame. Both paths unwind at the original instruction with the consumed arguments removed. The guarded operation is never retried after effects.

Reloading a checked integer now uses a private helper returning both the integer and success flag. Entry guards still use the same conversion inline. Taking reference ownership uses the original stack word and skips an unbound slot. A borrowed word gains an owned reference before its frame slot is cleared. Ownership transfer still follows all validation. Both helpers use the [existing frame helper builder](NATIVE-FRAME-WORD-2026-12-19.md).

## Training input and generated code

The [replay](../.cache/entrywork/ir.py) reconstructs the same four local external snapshots and four small controls in each packaged Python. It writes the pre-optimization LLVM input and records emitted object sizes. Exclude the eight control entries from this table. The four external snapshots contain 13 entries. The initial checkout replay in shared.log could not publish after a source stamp change. The comparisons use rebuilt packages.

| Build | LLVM input characters | Object bytes | Vector-call sites | Frame reloads |
|---|---:|---:|---:|---:|
| [Pickref](../.cache/entrywork/ref.log) | 5,074,469 | 491,312 | 58 | 44 |
| [Shared reloads](../.cache/frametake/replay.log) | 4,718,047 | 487,712 | 58 | 44 |
| [Shared operations and reloads](../.cache/singleop/replay.log) | 4,593,061 | 482,832 | 33 | 44 |

The [generated sites](../.cache/entrywork/shapes.csv) span seven of the 13 external entries. They include 287 ownership transfers and 58 integer reads in the reload helpers. All 25 conditional call sites shed a duplicate vector call. Across the 13 entries LLVM input fell 9.5% and object bytes fell 1.7%. Some entries grew. Tree._build rose from 41,136 to 41,584 bytes. These are compiler sizes. The single instrumented replay does not establish a wall-time gain.

## Correctness checks

The [reload check](../.cache/entrywork/red.log) and [operation count check](../.cache/entrywork/red2.log) first exposed the absence of shared helpers and four emitted vector calls for two observations. The [final test](../.cache/entrywork/green3.log) checks two emitted calls. It also compares iterator advancement, exceptions, observable callback counts, changed local types and the remaining iterator contents against Python. The [direct native replay](../.cache/singleop/direct.log) matched 16 cases with two different local layouts. The [launcher replay](../.cache/singleop/callbacks.log) matched 16 fresh and prepared cases, including a callback that raises. Its entry trace shows the observer running natively. The direct tests separately compile the outer function.

The [native and reduction suite](../.cache/singleop/focused.log) passed 337 tests. The [typed tier](../.cache/singleop/batches.log) passed all 110 [collected cases](../.cache/singleop/nodes.log) in batches of at most nine. The [warm setup suite](../.cache/singleop/warm.log) passed 36 tests, and the [serial CLI suite](../.cache/singleop/typed.log) passed 108 with the concurrent trainer case deselected. This totals 591. The [variant comparison](../.cache/singleop/variants.log) checked 32 further cases.

The [serial application audit](../.cache/singleop/audit.log) against pickref matched 477 outputs and 168 function records. All 114 checks passed. The [payload comparison](../.cache/singleop/payloads.log) found all 98 standalone plans byte-identical. The remaining 61 applications still need a Python child. The hosted compiler result does not change their residency.

## Ordinary application launches

The [first order](../.cache/singleop/paired.log) and [reversed order](../.cache/singleop/reverse.log) each contain six rounds on nine applications with fresh directories. Launches use default dispatch. Each subprocess finishes before the next starts, including its descendants. [Combined results](../.cache/singleop/combined.log) use the geometric mean of per-application median time ratios. Values above one favor singleop.

| Comparison | Cold process | Prepared process |
|---|---:|---:|
| Stock | 0.895× | 0.944× |
| Bundled Python | 0.902× | 0.951× |
| Pickref | 1.040× | 1.009× |

Resampling across the nine applications gave 95% intervals against pickref of 1.019–1.063× cold and 0.984–1.041× prepared. There were 65 of 108 cold wins and 54 of 108 prepared wins. The cold result includes cases where the detached compiler never ran. Do not attribute the cold difference to the worker change alone. There is no clear prepared improvement.

The stronger evidence is the time from foreground exit until all descendants finish. Total waiting across 108 cold launches fell from 80.58 to 74.71 seconds, or 7.3%. The four applications that trained in the background accounted for essentially all of it. Waiting improved in 42 of their 48 paired rounds. This is elapsed waiting with process-tree polling, separate from both process time and CPU consumption.

| Application | Pickref seconds | Singleop seconds | Shorter waits out of 12 |
|---|---:|---:|---:|
| Tree | 33.179 | 30.365 | 12 |
| PSRO | 10.445 | 10.204 | 7 |
| Header embedding | 19.444 | 17.924 | 12 |
| YAML | 17.513 | 16.213 | 11 |

## Compute panel and follow-up

[Eight rounds](../.cache/singleop/matched.log) measured 0.981× pickref through exit and [eight in the other order](../.cache/singleop/replicate.log) measured 0.977×. Pooling process times within each workload gave 3.451× stock, 3.475× bundled Python and 0.984× pickref. Singleop won 86 of 192 process pairs against pickref. Post-exit waiting across both preparations totaled 13.39 seconds against 13.78 seconds. The [four-pair standard suite](../.cache/singleop/compute.log) measured 13.45× in computation and 3.38× through exit against stock. Keep the small slowdown in the matched panel visible.

To locate it, [capture](../.cache/singleop/capture.py) once per workload and [replay](../.cache/singleop/compare.py) the same local input using [pickref](../.cache/singleop/code-pickref.log) and [singleop](../.cache/singleop/code-singleop.log). The [comparison](../.cache/singleop/reach.log) found matching object digest prefixes in 24 of 25 emitted entries. Two workloads emitted no typed objects. The eleven unchanged or untrained workloads measured 0.989× pickref. Only the word-scoring backedge changed. Its paired panel ratio was 0.921×.

A new [40-pair comparison](../.cache/singleop/trials.log) on each of three word-scoring inputs found 21, 24 and 17 wins respectively. Median paired process savings were 0.17, 0.52 and −0.50 ms. The [larger workload](../.cache/singleop/larger-singleop-stats.log) still used the trained backedge and five native traversals. No consistent loss reproduced across the three. Use singleop as a verified consolidation and training-cost improvement. Retain pickref for foreground comparisons.

## Observable effects

The [effect replay](../.cache/singleop/effects.log) compared each release with stock. The mapping subclass exited at the subscription and the exact mapping at local deletion. A finalizer ran before the next statement when the last reference was dropped. A surviving alias delayed it until the alias was deleted. The descriptor getter ran once during the first two reads and again when its class gained a setter. The unchanged control saw one call. Removing an imported member produced the same ImportError and position, and restoring it returned the replacement. That case exited at IMPORT_NAME each time. It checks interpreter resumption only.

The [local selection replay](../.cache/singleop/moves.log) matched all 96 cases and the [imported replay](../.cache/singleop/identity.log) matched all 23. The initial [expanded](../.cache/singleop/dispatch.log) and [explicit](../.cache/singleop/calls.log) three-callback trials did not train the intended short caller. A [longer arithmetic caller](../.cache/singleop/mixed.py) did. It completed 45,000 calls with no deoptimizations on every tested route. The [16 paired rounds](../.cache/singleop/mixed.log) per input checked values and side effects. Process medians are in milliseconds. Savings use paired differences against pickref.

| Three calls per iteration | Stock | Bundled | Pickref | Singleop | Savings | Wins |
|---|---:|---:|---:|---:|---:|---:|
| Built-ins | 27.87 | 27.82 | 24.73 | 23.46 | 0.68 | 11 |
| Built-ins and a Python function | 32.18 | 29.17 | 28.73 | 29.10 | −0.20 | 6 |
| Python functions | 34.06 | 35.40 | 33.81 | 31.29 | 0.73 | 9 |
| Callable objects and a built-in | 35.31 | 33.35 | 32.48 | 30.85 | 1.00 | 11 |

## Remaining costs and experiments

In an [eight-pair replay](../.cache/singleop/worker.log) of the imported lower-bound helper, singleop took 222.62 ms from worker process creation to exit. The median cache-module import took 89.52 ms, the additional typed import 6.26 ms and publication 91.27 ms. These are [instrumented worker phases](../.cache/entrywork/worker.py) from a fresh Python process. The foreground launch and its parent worker are outside this clock. A speedup in lowering alone cannot remove these fixed imports.

A separate [compiler-only experiment](../.cache/entrywork/classify.py) groups call checks by argument count and ownership of the callee. Keep ownership and release checks for individual operands at each use. The [probe](../.cache/singleop/guardprobe.log) generated 17 distinct helpers across 25 sites and reduced total object bytes to 449,784 from 482,832. The same checks reappear at different sites in three of the four external programs only if the helper key matches. Count duplicate keys directly. The experiment only emitted objects and did not execute them. It is excluded from this release. Next verify native execution, repeated and unique arities, descriptor ownership, dictionary key callbacks, guard failure and finalization. Compare a single shared check with keeping unique sites inline.

Preserve the [verified bundle](../.cache/singleop/final-files.log). Build a new one before fork cache tests. Use separate processes for each batch of typed tests and run one job at a time. Use `python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/singleop --candidate .cache/<new>`.

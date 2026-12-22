# Live loop results and shared compiler checks

December 17, 2026 · Windows x64 · [Engine guide](NATIVE-ENGINE.md) · [Architecture](ARCHITECTURE.md) · [Optimization inventory](OPTIMIZATION-INVENTORY.md)

The final release is `.cache/shared/final`. Preserve `.cache/lifetime` as the earlier baseline and `.cache/distinct` as the control with ownership and assignment changes alone. The three builds used the same fixed application inputs. The compiler never reads the studies, fixture identities or timing results.

## What became possible

```python
import sys

def produce(n):
    return list(range(n))

total = 0
for k in range(int(sys.argv[1])):
    current = produce(k)
    if k == 1:
        saved = current
    if k > 1:
        saved.append(k)
        total += len(saved) + len(current)
print(total)
```

A variable can retain a list after the next iteration constructs another one. The engine binds each eligible name to its current allocation. It splits shared storage on fresh construction, keeps aliases together on mutation and preserves pending values on swaps. When the old binding is dead the existing direct reuse path remains available. The bounded implementation uses at most eight sequence descriptors, including temporaries. Active cursors, unsupported layouts, nested references created in loops and borrowed views with possible intervening writes can still require Python.

The solver follows normal control flow and joins possible stale bindings and possible missing assignments. Where a proof is incomplete, a checked read can test a flag for a scalar or numeric sequence. This includes exits through a break and loops that never ran. Only a real store marks a binding present. A failed guard restarts the original Python program before output. Saved comprehension locals and inlined calls get separate handling.

Review caught three hazards before release. Rebinding an immutable tuple can invalidate a borrowed slice. A comprehension can shrink its source through a second alias. A binding flag cannot preserve virtual record fields reused on the next iteration. The final build checks tuple snapshots, uses a growing output when a resize could change the trip count and declines unproven record retention. The scratch builds under `.cache/gen-dev`, `.cache/generations` and `.cache/loop-control` are superseded.

## What consolidation changed

* The [tree passes](../src/recompyler/_native_tree.py) share one proof for converting ordered keywords under a fixed signature. Required positional-only parameters, argument order and the original arity are checked before lifting a closure, erasing a receiver or adding captures.
* The [flow solver](../src/recompyler/_stencil_liveness.py) serves both stale-binding and definite-assignment analyses. Comparisons on 25,000 generated graphs agreed with both previous analyses.
* The [compiler](../src/recompyler/_stencil_compile.py) and [launcher planner](../tools/_native_run.py) agree on iterator and reduction names. Direct calls and stream callbacks share helper validation. A generator and a unary stream can now reach the existing signed-range traversal. Single-use restrictions still apply.
* Integer exponentiation already had a checked implementation. It moved into the [shared stencil core](../src/recompyler/ir/_typed_stencil_core.h). Both runtimes use it with scalar operands. Negative exponents and overflow restart Python. The planner has no rule for a particular power or reduction expression.

For the four square-sum spellings, `.cache/shared/four.py` puts a list of integers in a closed function. Before consolidation the generator and explicit loop reused native plans. After consolidation the named `map` callback and the comprehension with `**` also reused plans. All four matched CPython on six inputs across all three builds. These routes can use different instructions and have different allocation costs. Floating-point folds and compensated sums are tested against separate Python oracles.

| Measurement | Earlier baseline | Ownership control | Final release |
| --- | ---: | ---: | ---: |
| Applications with resident execution, out of 159 | 64 | 64 | 64 |
| New loop programs with reuse, out of 149 | 2 | 115 | 115 |
| Semantic study with reuse, out of 46 | 29 | 29 | 39 |
| Square-sum forms with reuse, out of 4 | 2 | 2 | 4 |
| Planner Python lines | 13,627 | 13,887 | 13,857 |
| Planner Python bytes, LF normalized | 641,448 | 653,310 | 651,786 |

The size comparison includes the same 23 packaged `_native_*.py`, `_stencil*.py` and `_native_run.py` files. Consolidation saved 30 lines and 28 Python statements. Moving the power helper left the combined size of the two stencil headers unchanged in lines. The launcher added four validation and dispatch lines. Across the entire cycle, planner Python grew by 230 lines and the launcher also gained the owner table. The reduction applies to the consolidation stage only.

The [semantic study](../tools/kernel_lab/semantic_routes.py) includes generated loops, helper calls, comprehensions, generators, maps and filtered variants over ranges and lists. The identity control is excluded. Ten more programs reused native execution, with no losses. The seven remaining child routes all involve predicates. At 13 elements no case beat a warm Python function. At 100,003 elements 38 did. At each size all 39 reused programs beat launching Python for each steady request. No first request beat a fresh Python process. Three trials per case used fresh caches and three steady requests per trial. These diagnostic runs overlapped regression testing, so absolute times are indicative.

## Measured costs

Medians in milliseconds include the client and transport. Each program used argument 2,400 and six fresh workers per build in all six permutations of the three releases. Each first request includes startup and planning, the second can load a saved plan, and three subsequent requests measure steady latency. Each output was checked against the bundled CPython. The first two columns of times compare the earlier baseline with the final release.

| Program | Earlier first | Final first | Final second | Earlier steady | Control steady | Final steady |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Mutate retained list | 55.24 | 61.60 | 2.40 | 39.558 | 0.202 | 0.204 |
| Three live generations | 57.08 | 59.04 | 2.59 | 36.858 | 0.221 | 0.260 |
| Conditional loop exit | 53.49 | 62.00 | 2.48 | 37.924 | 0.124 | 0.127 |
| Previously resident alias | 56.12 | 56.40 | 2.15 | 0.184 | 0.161 | 0.172 |
| Ordered keyword in a closure | 53.43 | 56.38 | 2.38 | 37.516 | 39.705 | 0.131 |
| Named map callback | 53.89 | 58.81 | 2.02 | 36.543 | 37.091 | 0.122 |
| Previously resident generator | 54.43 | 53.71 | 2.13 | 0.130 | 0.125 | 0.122 |

The five newly resident programs took longer on their first request. Their later speedups include avoiding a child process. A long-lived Python function remains a stronger comparison for tiny jobs. These programs were generated to test the mechanisms and cannot establish a speedup on unfamiliar applications.

The [paired application test](../tools/kernel_lab/compare_native_latency.py) verified all 159 fixture hashes. It timed the 64 applications resident in either build and excluded 95 that always required a child. Each comparison used two passes of six alternating request pairs per application, followed by a second run with reversed starting order. Each ratio is the geometric mean of per-application median baseline latency divided by final latency.

| Baseline | First run | Reversed run | Final faster on median latency |
| --- | ---: | ---: | ---: |
| Ownership control | 1.0080× | 1.0104× | 41 of 64 in each run |
| Earlier release | 0.9862× | 0.9935× | 28 of 64 then 33 of 64 |

Consolidation showed a small measured gain relative to the larger ownership control. Across the complete cycle, the final build measured slightly slower on the fixed set. Small differences in these Windows process timings are sensitive to scheduling. The first comparison overlapped the end of regression testing. The reverse-order repeat ran separately. The application results provide no evidence of a broad performance or coverage gain.

## Verification and reproduction

* The [fixed audit](../tools/kernel_lab/verify_native_release.py) matched 477 outputs, 168 function records and 114 focused checks. The route snapshots and function work records agree across all three builds. The 95 programs without end-to-end reuse still run in a child. Separate child diagnostics found hits in 94 of them.
* Seven differential runs matched Python across 19,546 requests, including 515 expected exceptions in the new loop set. The latter used 12 linked programs and verified 115 isolated launches. The earlier 110-program loop set rose from 40 to 76 reused programs. The 190-script matrix went from 127 to 152 plans. A separate 169-program callback, range and alias sweep matched another 1,859 requests.
* The native suite passed 1,440 tests. The CLI suite passed 127 tests and 14 subtests with one optional ahead-of-time build skipped. Session checks passed 214 with two filesystem skips. The journal suite passed all ten on a supporting volume. Debug allocation checks for stencils and views passed 585 with seven optional list-epoch checks skipped. Portable import, startup and cache checks passed 31. The same-stamp source and helper edits, both console settings, isolated launcher, module launch, linked scripts, archive CRC, stream separation, exit status and long-lived worker checks passed.
* The ZIP contains 1,795 entries and 398 hash-based bytecode files. SHA-256 is `b36b2a3f47ca19eea62a359ce699d7338d02b6007c6554e8d4f490df0c3e8e9f`. The launcher SHA-256 is `9341a83291db43661e1d4e239b92e9db20d5ea31afce6e0d9fdda0be8755ddd0`.

The final logs, scripts and timing samples are under `.cache/shared`. The control and candidate study reports are under `.cache/semantic-study`. Build future releases into a fresh sibling directory, then run from the repository root.

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/shared --candidate .cache/next
python -I -B -u .cache/shared/differential.py --run-root .cache/next
python -I -B -u tools/kernel_lab/semantic_routes.py --run-root .cache/next --output .cache/next/semantic.json
python -I -B -u tools/kernel_lab/compare_native_latency.py --baseline .cache/shared --candidate .cache/next --pairs 6 --repeat 2 --output .cache/next/paired.json
```

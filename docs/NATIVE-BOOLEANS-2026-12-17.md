# Boolean values, capture analysis and first requests

December 17, 2026 · Windows x64 · [Engine guide](NATIVE-ENGINE.md) · [Architecture](ARCHITECTURE.md) · [Inventory](OPTIMIZATION-INVENTORY.md)

The verified release is `.cache/boolean/final`. The comparison uses `.cache/shared/final`. Both use the PGO CPython 3.14 runtime. Keep the earlier release for comparisons. It has a known Boolean correctness bug. Development directories `bool-dev` and `bool-check` are superseded.

## What changed

Python can use a comparison to pick a branch, store a Boolean, or return an operand selected by `and` or `or`. In the old decoder, eliminating every `TO_BOOL` also discarded observable conversions. For input 7, `not not (n - 3)` could print `4`. The [decoder](../src/recompyler/_stencil_ops.py) now leaves the conversion to a branch only when the branch consumes it directly.

The [compiler](../src/recompyler/_stencil_compile.py) shares truth tests between ordinary branches, stream predicates and materialized values. It freezes comparison results before another expression can change an operand. Compatible short-circuit paths merge the selected value into a fresh slot. Only a truth-only consumer can discard the original operand type. Boolean identity and numeric equality have separate rules.

```python
import sys

def selected(x):
    return x % 3 == 1

def report(n):
    flags = [selected(i) for i in range(n)]
    return (sum(flags), any(flags), flags)

print(report(int(sys.argv[1])))
```

An owned Boolean sequence uses integer storage and retains its logical element type. The existing descriptor, alias, slice, iteration and reduction paths can use it. Summation counts true values as an integer. A nonempty minimum or maximum preserves the Boolean type. Printing and indexing also preserve it. Mixed writes that change the element kind, unresolved identities and some mixed-type control-flow joins still need Python.

One [regression test](../tests/test_native_booleans.py) caught a second bug in fallback. A native guard correctly detected division by zero in a list comprehension. The hosted compiler then fused the list into a short-circuit consumer, skipped the failing element and printed `True`. A traversal proof now protects deferred eager producers through stream adapters and loops. A generator can still stop as soon as its consumer has the answer.

The [shared capture solver](../src/recompyler/_native_tree.py) propagates each captured name with its lexical owner through callers. Both nested functions and setup forwarding use it. Original signatures, initialization order and shadowing still matter. The comparison in `.cache/arch-boolean/compare.py` matched 9,600 decisions and all 2,722 accepted syntax trees including locations. The three affected modules shrank by four lines and 528 bytes. Across all 23 packaged planner Python files this cycle grew from 13,857 to 13,934 lines and from 651,786 to 655,056 bytes after normalizing line endings.

## Correctness and reach

| Independent check | Earlier release | New release |
| --- | ---: | ---: |
| Programs with reuse, Boolean study out of 206 | 36 | 156 |
| Programs with reuse and every call correct | 22 | 156 |
| Wrong results out of 2,252 requests | 124 | 0 |
| Generated computations with reuse out of 46 | 39 | 46 |
| Applications resident out of 159 | 64 | 64 |

All 124 earlier mismatches came from 14 programs that exposed a discarded truth conversion. No previously correct reusable program in the Boolean study lost reuse. An additional 180 programs exercised nested conditions, loop joins, side effects and alias snapshots. All 1,800 calls matched CPython and 140 programs passed isolated reuse checks. Together with the eight existing request sets, 25,457 differential requests matched. This count excludes separate concurrency, soak and application checks.

The [semantic study](../tools/kernel_lab/semantic_routes.py) compares generated computations at 13 and 100,003 elements, excluding its identity control. All seven newly admitted forms use predicates. Every reusable form beat starting Python anew on steady requests. None beat an in-process Python function at the smaller size and 40 did at the larger size. No first request beat a fresh Python process. The study ran alongside other tests, so use it for reach and directional comparisons. The compiler does not read these programs or their measurements.

The [release audit](../tools/kernel_lab/verify_native_release.py) matched 477 outputs, 168 function records and 114 checks. Among the 95 applications using a child, 95 reported internal native hits on the first call and 94 on the next call in both builds.

## First-request cost

Reopening a newly written protected file cost 4.31 ms in a local trace, compared with 0.20 ms for unsealing it. A planning child can now transfer up to two open files across atomic publication to the [launcher](../tools/native_run.h). The launcher verifies the source, ABI, file identity, checksum, DPAPI protection and linked dependencies before execution. Handles close before execution or ordinary lookup. [Startup tests](../tests/test_native_planner_startup.py) cover replacement, deletion, source edits, short writes, unavailable file sharing and cache opt-out. Four competing processes per cache produced 64 correct outputs. All 16 follow-up launches ran natively without leftover temporary files.

The five-case run used 20 alternating pairs per program after a warm-up pair. Each trial used fresh caches with the default hidden console, user-site imports and bytecode writes disabled. The client started timing after worker creation. Results include transport and planning. The candidate won 87 of 100 first requests. The median of the paired percentage reductions was **7.34%**. Pooled first-request medians were 46.22 and 42.68 ms.

| Program | Earlier first ms | New first ms | Earlier second ms | New second ms | Earlier third ms | New third ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sum | 45.236 | 41.172 | 1.966 | 1.842 | 0.121 | 0.120 |
| Field alias | 46.163 | 43.681 | 1.906 | 1.984 | 0.130 | 0.133 |
| Linked calibration | 48.070 | 43.430 | 3.526 | 3.506 | 0.371 | 0.380 |
| Control | 47.589 | 44.928 | 1.999 | 2.196 | 0.127 | 0.135 |
| Retained list | 43.885 | 41.684 | 1.823 | 1.851 | 0.132 | 0.129 |

A second study included worker creation. It ran 12 pairs on each of seven previously resident programs with argument 2,400. First requests improved in 65 of 84 pairs, with a median paired reduction of 7.75%. Second-request medians were 1.944 and 1.963 ms. Two additional programs changed routes. Summing a mapped predicate went from 32.04 to 0.114 ms in steady use. An eager predicate list consumed by `any` went from 31.15 to 0.122 ms. Those large gains include avoiding a child process.

Two [paired latency runs](../tools/kernel_lab/compare_native_latency.py) on the 64 resident applications measured geometric mean speedups of 1.0043× and 1.0024×, with the second run reversing the order. Each used 768 pairs over two passes. Treat steady latency as essentially unchanged. The first-request saving depends on the local Windows storage stack.

## Verification records

The native suite passed 1,486 tests. CLI passed 127 tests with 14 subtests and one optional ahead-of-time skip. Sessions passed 214 with two filesystem skips. All ten source guard checks ran on the system drive. Debug stencil and view tests passed 585 with seven optional write-watch skips. Cache, imports and startup passed 38. Some suites overlap. The build emitted six existing weak-reference deprecation warnings. The 1,795-file archive had 398 checked-hash bytecode files. The linked worker retained the same handle count after 3,000 reused requests.

The reports under `.cache/boolean` include `audit.log`, `signatures.log`, `study-compare.log`, `joins.log`, `first.log`, `timings.json`, `paired.json` and `reverse.json`. The independent harnesses are in `.cache/boolean-study`. First-request samples are in `.cache/start-boolean/boolean.json`. The semantic study is in `.cache/semantic-study/boolean.json`. Use fresh sibling output directories for future builds.

Archive SHA-256 is `c5194e8d2f6c19c8f281cfb6a6904fc9a1ef265e9c2faa496b4fb45320885edb`. Launcher SHA-256 is `b2b79850ae6c943689b911b84527814d494d56509eb0c51d07662f08ad864d54`.

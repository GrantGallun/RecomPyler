# Read function defaults without executing user hooks

December 21, 2026 · Private candidate · Gaming limits active

[defaultmeta.patch](../.cache/publishcost/defaultmeta.patch) SHA-256 `4c46e0ef4777f20435eb4e207dc4e3df66fd6000385b85ed4ff47d0c64b6adb6` follows [shared argument binding](NATIVE-SHARED-ARGUMENTS-2026-12-21.md) on stack-198f21iu. [Replay](../.cache/publishcost/defaultmeta/replay.log) matched all 63 paths and Python syntax after 45 patches in stack-lcxquipp. The shared production checkout and verified archive are unchanged.

## Observable behavior

[Three independent scripts](../.cache/publishcost/defaultmeta/cache_paths.py) attach dictionary subclasses to `__kwdefaults__` on a fully supplied function. One reports an empty dictionary as full, one reports a populated dictionary as empty, and one raises during truth testing. Python calls none of the overrides. [TrainReach and the previous overlay](../.cache/publishcost/defaultmeta/cachefinal.log) printed an extra line from user code on both launches of each program. They also reused a cache entry where the declared policy excludes populated keyword defaults. The candidate matched stock and bundled Python, retained one hit per process and reused only the two empty mappings.

The source of the difference was the compiler asking the container for its truth value. Batch sharing and training profile validation now use the same stored-size checks as symbol validation. The common binder module stays lazy on the ordinary cache path when no keyword defaults exist. Two typed arity checks no longer inspect defaults when the call already supplies the full argument count. The anonymous helper identity optimization now requires absent defaults to match the null pointer check it emits.

Symbol and constructor recipes share one numeric-default snapshot. Only exact int, float and bool values can enter it. Subclass storage is copied through the tuple implementation before iteration or serialization, with oversized subclasses declined before copying. Persistent records contain no subclass instances. Unsupported defaults still decline. The existing binary value representation distinguishes types and the sign of zero.

## Verification

- The same focused selection yielded [14 failures and 168 passes before](../.cache/publishcost/defaultmeta/baseline.log) and [182 passes after](../.cache/publishcost/defaultmeta/tests.log). Checks cover misleading truth and length methods, mutable values, empty mappings and refusal to restore a positive-zero recipe for negative zero, integer zero, False or a changed float.
- The [function and constructor probes](../.cache/publishcost/defaultmeta/tupleafter.log) retained the prior correction from 136,000 to 8,512. Both now had one native hit without importing the compiler on repeat.
- [Isolated typed planner checks](../.cache/publishcost/defaultmeta/typedfinal.log) kept 30 method and function arity decisions and reduced hook calls from four to zero. The [harness](../.cache/publishcost/defaultmeta/typed_checks.py) extracts the two Python methods from the actual code object and supplies a stub child plan. It does not exercise LLVM or emitted machine guards. The disk worker reconstructs functions without defaults. Live profile tests directly pass the original functions. Do not infer disk worker behavior from them.
- The [same-cache exercise](../.cache/publishcost/defaultmeta/process.json) passed 3, 3, 7, 7 to each of two separate scripts and repeated the first pair in the opposite runner order with fresh directories. Each passed value sets the function or constructor default. Stock and bundled controls gave 66,048 → 67,072 and 31,872 → 30,848. Both overlays matched on all 24 runner launches, each with one hit. Candidate imports went on, off, on, off. All six repeated values logged stencil reuse. The previous overlay imported the compiler on all 12 launches. Intercepted worker requests fell from 12 to 3. Both constructor ready files held only monitor metadata, with no typed entries. No workers ran.

## Whole-process comparison

Median fresh / repeat milliseconds over two opposite orders using one idle process at a time. Python controls ran twice for the original value. [Changing-default scripts](../.cache/publishcost/defaultmeta/process.py) and [ordinary controls](../.cache/publishcost/defaultmeta/stack-lcxquipp-pairs.json) used the bundled runtime and instrumented overlays. The last four rows also matched across all 48 process outputs. Their worker requests and hits stayed unchanged.

| Program | Stock | Bundle | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Tuple subclass on a function | 32.75 / 29.81 | 31.47 / 27.01 | 59.17 / 63.20 | 60.93 / 62.66 |
| Tuple subclass on a constructor | 41.70 / 28.19 | 28.37 / 29.68 | 86.28 / 60.44 | 67.13 / 62.63 |
| Single positional call | 31.71 / 39.69 | 27.61 / 25.74 | 57.75 / 51.91 | 56.21 / 58.60 |
| 22 positional calls | 33.06 / 27.61 | 28.79 / 26.00 | 57.64 / 51.38 | 57.80 / 57.91 |
| Ordinary default | 26.89 / 25.17 | 28.64 / 25.09 | 58.61 / 52.34 | 64.30 / 53.31 |
| Keyword override | 27.66 / 26.26 | 41.14 / 26.28 | 67.76 / 68.61 | 61.59 / 52.90 |

The timing results are mixed. Both runners lost to Python on the tiny scripts. The constructor still paid for monitored startup despite recipe reuse. Next isolate the remaining work on that path. Verify the dictionary correction first when limits lift. Recheck both defaults regressions with the integrated frozen launcher, live and disk workers, native completions, drain and residency before promotion.

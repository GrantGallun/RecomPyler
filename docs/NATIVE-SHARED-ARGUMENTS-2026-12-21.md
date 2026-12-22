# Bind native calls with one set of argument rules

December 21, 2026 · Private candidate · Gaming limits active

**Correctness finding for TrainReach.** A tuple subclass assigned to a function's `__defaults__` can change the compiled result. The [whole-process reproducer](../.cache/publishcost/callsetup/hook_launch.py) stores 3 but overrides indexing to return 999. Ordinary Python uses the stored 3 without invoking the overrides. Over 128 loop iterations, stock and bundled Python returned 8,512. Both the TrainReach runner and the previous private candidate returned 136,000 with three length calls and one indexing call. This reproduced for a function and a constructor on fresh and repeat launches. The runner probes use the bundled executable with worker and timer interception. The installed launcher still needs a release-level check.

[callsetup.patch](../.cache/publishcost/callsetup.patch) SHA-256 `445cf56edf06b8e4a6636177df7b692dcd87265538df0419493e09f6abe6b115` follows [helper decode](NATIVE-HELPER-DECODE-2026-12-21.md) on stack-po1isghk. [Replay](../.cache/publishcost/callsetup/replay.log) matched all 62 paths and Python syntax after 44 patches in stack-198f21iu. Shared production files are unchanged.

## Design and checks

The AST rewrite, closed frames and stencil compiler share the argument binder in `_native_arguments.py`. It preserves supplied evaluation order, positional-only rules and extra keyword handling. A stencil callback converts only omitted defaults into slots. The compiler creates this converter and the binding adapter once per lowering. Previously it recreated both for each call instruction. Exact positional calls reuse the argument list directly and skip importing the binder. The source parser stays out of ordinary launches.

The [first regression](../.cache/publishcost/callsetup/before.log) confirmed four unexpected hook invocations. A [fallback candidate](../.cache/publishcost/callsetup/hooks2.log) returned the correct values but lost native execution. The selected version uses the tuple implementation directly to take the trailing defaults, bypassing subclass methods as Python does. [Both probes](../.cache/publishcost/callsetup/hooks3.log) now return 8,512 without hooks and report one hit each on fresh and repeat. Every launch still requested a worker. Tests also change defaults after installation and require deoptimization before reusing stale constants.

- [168 focused checks](../.cache/publishcost/callsetup/tests.log) and [86 source planner cases](../.cache/publishcost/callsetup/source_tests.log) passed. The latter use the private planner path and exclude the two portable subprocess tests.
- [Python comparisons](../.cache/publishcost/callsetup/layout.log) matched 21 accepted and 139 invalid stencil calls, with 63 hits on valid inputs. Closed frames matched 87 accepted and 153 invalid calls including positional-only names, keyword-only arguments, variadic arguments and extra keywords. Three default replacements matched after installation.
- [Constructor controls](../.cache/publishcost/callsetup/defaults.log) covered plain and slotted objects, keyword and positional overrides, and method calls. The eight slotted cases declined. All eight plain cases compiled and returned the original Python value.
- [31 further comparisons](../.cache/publishcost/callsetup/compare.log) matched complete lowering results across parent and candidate, including three refusals. The other 28 matched Python at five inputs each. Median lowering time for 22 calls moved from 1,329.6 to 1,292.2 µs. Eight calls using omitted defaults moved from 658.8 to 680.5 µs.
- The [private freeze check](../.cache/publishcost/callsetup/frozen.log) compiled and round-tripped the new module with the launcher's planner compiler. The source pass and frames shared the same callable and a keyword/default stencil completed natively. The release build still needs to verify packaging, discovery and clean imports.

## Process costs

[Raw data](../.cache/publishcost/callsetup/stack-198f21iu-pairs.json) from [four ordinary programs](../.cache/publishcost/callsetup/pairs.py) at idle priority on one core. Runner entries are fresh / repeat medians in milliseconds over two opposite orders with independent caches. Stock and bundled Python each ran twice. The overlays intercepted timers and worker launches without LLVM.

| Program | Stock | Bundle | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| One positional call | 31.40 / 29.08 | 31.11 / 29.65 | 64.09 / 58.36 | 64.83 / 65.43 |
| 22 positional calls | 33.14 / 30.80 | 28.80 / 28.48 | 61.47 / 58.08 | 63.80 / 58.42 |
| Omitted default | 30.84 / 26.60 | 28.49 / 27.43 | 70.22 / 57.91 | 61.33 / 61.23 |
| Keyword override | 30.91 / 28.06 | 43.50 / 28.10 | 63.70 / 64.05 | 67.87 / 60.42 |

All 48 ordinary outputs matched. All 32 runner processes reported one hit each. Both runners requested workers on every fresh launch and none on repeat. Only fresh default and keyword launches imported the new binder. Repeats skipped compilation. Both runners lost to Python on these tiny programs. Timings varied widely across trials and cannot establish a release speedup. Background drain, worker publication and interpreter-free residency remain unmeasured.

Keep the correction and shared mechanism for review. Next audit truth checks on defaults in batch stencils and typed compilation, especially worker admission and anonymous helpers. After limits lift, verify the outstanding dictionary correction first and run the defaults reproducer against the integrated launcher with real workers and populated caches before promotion.

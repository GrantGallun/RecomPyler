# Reducing record planning and offline code generation costs

December 21, 2026 · Windows x64 · Admit64 from [Spatial63](NATIVE-PRIVATE-GRAPHS-2026-12-21.md)

The pinned worker result remains **156 of 159**. The three remaining applications still launch Python children in each worker round. All 156 residents initially need a child in that test. The workers, explicit native script launches and ordinary script launches have different lifecycles. A resident result is neither a measurement of process startup nor proof that every instruction runs without Python.

## Ordinary launches

[Feedback captures](../.cache/admit64/observe.log) on Spatial63 showed that expensive work after exit does produce usable code. Barnes–Hut reported 67,401 hits in a prepared run. The [profile of offline compilation](../.cache/admit64/profile_work.log) spent 1.05 seconds in object emission and 0.42 seconds in LLVM optimization out of 2.88 seconds for that snapshot. The profiler adds overhead. Actual process measurements follow separately.

Only background object emission for [shared frame reloads](NATIVE-FRAME-PASSES-2026-12-20.md) changes. The [LLVM lowerer](../src/recompyler/ir/lower_llvm.py) supplies machine level 1 for those objects and records it in the object key. IR passes, validation, strict arithmetic, CPU features, other compilations, training eligibility, promotion and retirement stay unchanged.

I rejected [machine level 0](../.cache/admit64/level0/warm.json). Across eight programs the sum of typed module sizes rose from 900,266 to 1,570,359 bytes. On Barnes–Hut all twelve paired repeat cycle measurements favored Spatial63. With [level 1](../.cache/admit64/warm1.json) the sum fell to 891,264 bytes. Both trials preserved the same 62 entry rows with 48,037 attempts, 749 deoptimizations and 34 retirements in the instrumented runs. Entry attempts, native hits and application completions are separate measures.

The [fresh-cache comparison](../.cache/admit64/paired.json) alternated order across four pairs per program with ordinary execution, followed by a repeat after waiting for the process tree. All 16 pairs spent less time draining on Admit64. Total drain fell from 32.05 to 31.00 seconds, first-launch tree CPU from 31.47 to 30.59 seconds, and total elapsed time for both launches including drain from 33.73 to 32.68 seconds. First foreground time improved in 8 of 16 pairs and repeat time in 9 of 16. Foreground changes are mixed. The sample deliberately includes four expensive training workloads.

| Program | First foreground ms | First drain ms | Repeat foreground ms |
|---|---:|---:|---:|
| Barnes–Hut | 46.61 → 47.36 | 2402.39 → 2327.91 | 43.28 → 42.80 |
| DeltaBlue | 42.53 → 42.71 | 3211.05 → 3087.80 | 29.57 → 30.01 |
| Meteor | 93.15 → 93.98 | 1385.32 → 1345.19 | 90.43 → 88.50 |
| FFT | 40.19 → 37.93 | 1004.27 → 967.12 | 34.90 → 34.21 |

The medians compare Spatial63 with Admit64. The separate fixed-cache run rotated stock and bundled Python into four rounds and alternated the releases for eight more. Paired median repeat cycle ratios across eight programs ranged from 0.994 to 1.015 relative to Spatial63. Small losses remain plausible. Timing one repeat directly after each fresh launch showed higher Barnes–Hut CPU cycles in all four pairs.

## Source planning

The [facts pass](../tools/_native_run.py) remembers empty list literals, avoiding another tree walk. A [shared declaration predicate](../src/recompyler/_native_tree.py) lets the planner exclude unsupported direct class and method declarations before importing the numeric record compilers. Nested declarations in unused bodies do not trigger the exclusion. The [operation table](../src/recompyler/_stencil_ops.py) now supplies the existing append identifier to graph, array and stencil lowering. This removes the need to import the full stencil compiler just for one constant.

[Planner traces](../.cache/admit64/declines.json) show six fewer modules loaded for a property and three fewer for a program that prints inside a method. These times measure packaged source planning in Python, separate from frozen launcher wall time. All [18 relevant pinned sources](../.cache/admit64/payloads.log) retained identical plan digests or refusals.

In [16 alternating controls](../.cache/admit64/control.log) the property fallback was faster fresh in 14 pairs with a median paired improvement of 2.69 ms. Richards was faster fresh in 11 pairs by a median 1.15 ms. The [integrated comparison](../.cache/admit64/report.log) measured the following medians across four more rounds. Each cell shows fresh and populated-cache foreground time in milliseconds with explicit native execution for the two releases.

| Program | Stock | Bundled | Spatial63 | Admit64 |
|---|---:|---:|---:|---:|
| FFT | 67.54 / 65.59 | 65.05 / 64.30 | 28.40 / 5.72 | 26.50 / 5.74 |
| Richards | 38.27 / 38.54 | 38.26 / 37.73 | 34.64 / 7.26 | 33.59 / 7.34 |
| Barnes–Hut | 34.94 / 34.23 | 33.83 / 33.16 | 47.63 / 13.49 | 45.59 / 13.57 |
| Independent rotation | 33.74 / 33.26 | 31.99 / 31.85 | 24.21 / 7.14 | 22.19 / 7.05 |
| Independent tree | 38.19 / 37.59 | 37.38 / 36.83 | 27.93 / 11.18 | 25.55 / 10.84 |
| Property fallback | 14.11 / 13.65 | 12.44 / 12.21 | 20.84 / 15.28 | 18.87 / 15.19 |

The high repeat speedups against stock reflect earlier compiler gains. Repeats changed little relative to Spatial63, with some losses. Barnes–Hut still loses cold to stock, and the fallback loses in both phases. These selected comparisons cannot establish a 159-program speedup.

The [ordinary rerun after integration](../.cache/admit64/warm2.json) matched all 62 measured entry records. Barnes–Hut spent 2,246 ms draining after its first ordinary launch and repeated in 35.08 ms against 35.44 ms on stock. FFT repeated in 27.65 ms against 66.60 ms on stock. In each checkout [1,537 launcher tests](../.cache/admit64/shared.log) and [75 backend tests](../.cache/admit64/shared-backend.log) passed. All 311 release inputs, both test files and the three [generated files](../.cache/admit64/refreshed.log) matched after integration.

## Verification and remaining work

[Admit64 ZIP](../.cache/admit64/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `8042329bb7f603d28077a487d248fa001305694b26b0930c9e74f51aa992b4e6`. The [serial release audit](../.cache/admit64/audit.log) matched 477 outputs, 168 function records and 114 semantic checks. All [37 opcode controls](../.cache/admit64/opcodes.log) retained reuse. [128 independent graph variants](../.cache/admit64/matrix.log) matched stock on fresh and isolated repeat launches. [72 callback runs](../.cache/admit64/holdouts.log) matched stock, bundled Python and both releases under edits, deletion, type changes, exceptions and recovery. The straight-line case used a native entry on prepared runs and the loop served as a fallback control.

An initial combined test invocation used stock Python for fork-only operations and omitted a development provider from the isolated copy. The final runs separate the launcher suite and the fork-specific backend tests, using the same development provider for both trees. The untouched [Spatial63 admission suite](../.cache/admit64/baseline-admission.log) reproduced three failures. The old test conflated a rejected list field with rejection of a whole program that only needs a length. The [revised test](../tests/test_native_admission.py) retains the backend rejection assertion and verifies that the independent closed path actually prints the correct result on fresh and isolated repeat launches. The [new tests](../tests/test_native_record_admission.py) cover import avoidance, declaration scope and object identity.

DeltaBlue still needs ordered collection mutation and inherited calls with shared class and global state. Meteor needs compatible import handling, recursive set operations, list copies and ordered text output. Widgets needs provenance and semantics for dataclasses, enums and stable ordering. A useful next experiment is to isolate ordered list removal and inherited dispatch on independent programs, then measure how much of DeltaBlue that enables. Keep measuring the work remaining after ordinary launches. Their training bill still overwhelms short reuse windows. Do not relax the native opt-in, guard checks or late promotion to turn a worker count into a speed claim.

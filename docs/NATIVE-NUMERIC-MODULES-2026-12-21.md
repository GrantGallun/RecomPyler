# Closed numeric modules and private arrays

December 21, 2026 · Windows x64 · Numeric61 from [Proof59](NATIVE-SET-ORDER-2026-12-21.md)

## What changed

The [previous investigation](NATIVE-HOSTED-ITERATION-2026-12-21.md) found that a program with numeric loops could fail before its first loop. The general record path required layouts for unused classes. The module planner also needed evidence that constructing a registration dictionary was safe. Even removing the unused table in an isolated diagnostic left initializer calls unresolved.

The [source planner](../tools/_native_run.py) now tries a [closed numeric module proof](../src/recompyler/_native_numeric.py) when the original module imports the double array constructor. The packaged interpreter must provide the imported modules as builtins. The proof visits declarations and assignments in order and checks the original compilation scope. It checks literal defaults, bases and the contents of unused string-keyed tables. An unused function body does not need lowering. No application code executes during the proof.

* Fixed positional calls share the [frame compiler](../src/recompyler/_stencil_frames.py) for slots, constant prologues, class and instance descriptors, branch targets and instruction limits. Statements consume its visit budget even when a chain of calls emits no instructions. A separate runtime loop budget bounds execution.
* Constructor-created fields, buffer aliases and scalar reads have distinct lifetimes. Receiver fields are read before later arguments can change them. Simultaneous assignment snapshots the right side. Conditional initialization cannot introduce a field that an earlier return might skip.
* Array construction, indexing, range stepping and math use existing checked stencils. Integer and float arithmetic use [shared promotion rules](../src/recompyler/_stencil_ops.py). Mixed comparisons require exact conversion. The [launcher](../tools/native_run.h) can render the elements of an owned double buffer as a tuple or list of quoted hexadecimal strings with the existing scalar formatter.
* There is one terminal print. A runtime guard failure discards private state and buffered output before Python replay. Dynamic providers, arbitrary decorators, recursive calls, allocations inside loops and unknown effects cannot use this proof. Existing alternative plans remain available. There are no application names, source fingerprints or input-specific dispatch rules in the implementation.

## Verification

[Original script check](../.cache/numeric61/original.log) used the exact pinned source. Stock, fresh native and isolated executable repeat produced identical 49,160-byte stdout with SHA-256 `a7a88e8a9846d1d5a3eec874e6b2b41208e78967f8265dc60305ff93db2f8b30`. The plan has 619 instructions. Each of [104 generated programs](../.cache/numeric61/matrix.json) matched stock on fresh and isolated repeat launches. The [generator](../.cache/numeric61/cases.py) varies stateful calls, signed strides, swaps, lengths, scalar reductions and formatting.

The [initial build](../.cache/numeric61/initial/audit.log) passed the panel. Review found that repeated empty helper calls could expand during planning without consuming instruction space. The revised build charges the compiler visit budget and includes a regression test. The [serial release audit](../.cache/numeric61/audit.log) on that build matched all 477 outputs and all 168 function records. All 114 checks passed. The [37 opcode controls](../.cache/numeric61/opcodes.json) retained reuse. The resident count rose from 153 to **154 of 159** through SciMark FFT alone. Callguard had 98. The resident metric requires worker requests to reach child, native, then reused. It allows the initial Python process.

The [isolated suite](../.cache/numeric61/stage.log) and [shared suite](../.cache/numeric61/shared.log) each passed 1,297 selected tests. The [41 new checks](../tests/test_native_numeric.py) exercise signed strides, calls, aliasing, subnormals, output overflow, exceptional paths and declaration refusals. The [direct planner comparison](../.cache/numeric61/payloads.json) covered all seven scripts with the relevant import. The only preexisting direct payload that changed was SciMark Monte Carlo. Its [eight paired orders](../.cache/numeric61/monte.log) went from 37.57 to 29.03 ms fresh and 7.49 to 7.44 ms repeat. All its outputs matched the pinned hash. Direct planner results alone do not include alternate runtime paths.

[Numeric61 archive](../.cache/numeric61/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `7615c66ff247cf05fb9c48f0bdc095b7561e159dbfa12a6a34f444431f11f1f2`. The [archive check](../.cache/numeric61/verify.log) matched 2,293 files. The [integration check](../.cache/numeric61/applied.log) verified Proof59 before applying [the patch](../.cache/numeric61/numeric.patch) with SHA-256 `0df5ec5b901202cc34a207f9c71f2c3da44f9a20eec3eea254ae059b6204fb4b`. The original two shared files remain in [previous.zip](../.cache/numeric61/previous.zip). All 309 integrated input hashes matched, and the three previously verified generated files in the shared checkout stayed unchanged. The recipe ABI covers the new source. The work is uncommitted at historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602`.

## Whole-process results

The [test programs](../.cache/numeric61/benchmarks.py) include the unchanged pinned FFT source and a separately written two-way smoothing filter with a stateful input generator. The [timing harness](../.cache/numeric61/timing.py) rotates stock Python, bundled Python, Proof59 and Numeric61. Each fresh temporary cache sees a complete launch, a wait for descendants and a second launch. Both outputs must match stock. The explicit native measurements use `run --native` with no stats. The worker tests start separately with fresh caches.

[Eight orders before integration](../.cache/numeric61/timing.json) gave 31.86 and 6.09 ms on FFT against 62.37 and 34.16 ms on Proof59. The filter fell from 67.67 and 24.38 ms to 25.73 and 7.66 ms. Four worker trials for each new case followed child, native and three reused requests. Median first, native and steady request times for FFT were 43.75, 3.10 and 1.58 ms. The earlier build used a child on every request and took 46.91 ms steady. A previously resident oscillator rose from 1.14 to 1.51 ms steady. The short filter still lost on cold startup to stock and bundled Python.

[Four orders after integration](../.cache/numeric61/post.json) gave the following medians in milliseconds. Each cell lists fresh foreground, repeat foreground and the measured pair including descendant drain. The [summary](../.cache/numeric61/report.log) includes separate drain and paired wins.

| Program | Stock Python | Bundled Python | Proof59 | Numeric61 |
| --- | --- | --- | --- | --- |
| FFT | 66.20 / 66.35 / 133.14 | 65.37 / 64.85 / 130.92 | 58.06 / 33.01 / 1045.04 | 29.11 / 5.88 / 35.01 |
| Smoothing filter | 49.89 / 51.69 / 101.36 | 48.99 / 48.07 / 97.51 | 64.01 / 22.94 / 440.41 | 23.23 / 7.38 / 30.82 |
| Short filter | 17.60 / 17.25 / 34.62 | 14.88 / 14.54 / 29.36 | 25.62 / 20.99 / 46.67 | 20.06 / 4.33 / 24.61 |
| Oscillator | 49.60 / 49.69 / 100.85 | 48.06 / 47.02 / 95.12 | 24.38 / 5.15 / 29.59 | 20.92 / 5.35 / 26.40 |
| Unsupported property | 17.21 / 16.78 / 34.36 | 14.91 / 14.35 / 29.21 | 21.43 / 17.38 / 39.14 | 21.48 / 17.20 / 38.87 |

FFT and both filters improved in all four pairs in each phase versus Proof59. The oscillator lost three of four repeats even though combined time improved. The other unsupported case took 33.17 ms combined on both builds. Integer and collision controls were within 0.6 ms of their prior combined medians. These comparisons characterize selected workloads. They cannot establish a panel-wide speedup.

## What is still expensive

[Ordinary launches](../.cache/numeric61/ordinary.json) omit the native flag. Across four rotated orders, FFT on Proof59 took 41.41 ms fresh and 33.56 ms repeat, compared with 38.48 and 34.13 ms on Numeric61. Including final descendant exit for both calls took 1,059.63 and 1,085.83 ms respectively. The filter took 449.92 ms combined on Numeric61 against 106.82 ms stock. Background training still dominates these totals. These figures do not support a general ordinary-launch speedup.

The [remaining routes](../.cache/numeric61/all_apps.json) align with the [previous refusal trace](../.cache/iter60/remaining.log). None of the five imports the double array constructor. Widening the gate alone would leave the following work.

| Program | Behaviors the compiler still needs |
| --- | --- |
| Barnes–Hut | Particle lists, recursive quadtree construction and traversal, object identity and force pairs |
| Richards | Packet links, per-instance lists, task inheritance and mutable scheduling state |
| DeltaBlue | Collection subclasses, class methods, class attributes and a mutable constraint graph |
| Meteor | Import provenance for bisect, recursive sets, copied boards, ordered solution insertion and text |
| Widgets | Standard library decorators, enums, nested comprehensions, dictionaries and stable tuple sorting |

The strongest shared opportunity across the first three is private, mutable records with reference fields. Start with an independent program that reuses references across calls and mutates a per-instance list. Verify alias visibility, distinct allocations, null links and fallback before extending to dispatch or recursion. Measure whether any original program moves past the current refusal and whether foreground time and drain improve. Separately examine unproductive ordinary-launch training, especially where repeated hits still fail to repay initial compilation. Keep late promotion possible.

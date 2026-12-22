# Growable reference lists and recursive numeric graphs

December 21, 2026 · Windows x64 · Spatial63 from [Records62](NATIVE-PRIVATE-RECORDS-2026-12-21.md)

## Approach

[Records62 observations](../.cache/records62/live.json) showed 771 simultaneous records during Barnes–Hut and 2,796 constructor entries for distinct objects over the full run. The old private pool held only 1,024 words. Widening it alone would still leave recursion, mixed numeric fields, list growth and pair results unresolved.

The [source planner](../tools/_native_run.py) uses the [graph lowering](../src/recompyler/_native_graphs.py) for closed record programs with list literals and a supported import or empty lists. [Record lowering](../src/recompyler/_native_records.py) now shares module handling, signature binding, scoped locals, class checks, inherited dispatch and guarded fields with this path. [Numeric lowering](../src/recompyler/_native_numeric.py) continues to supply checked arithmetic and control flow. No new opcode, runtime library or launcher change was required.

* A shared private array grows with the existing append helper. References are word indices. A list descriptor holds its logical length and current data offset. A full block doubles on append. All aliases observe the new data through the same descriptor. Each iteration reads the current length and data offset, including after calls. No machine address survives an allocation in a user slot.
* The allocation budget is 1,048,576 words for one invocation, including abandoned blocks. The implementation does not collect individual records or list blocks during execution. Reaching a guard discards pending output and replays the original source.
* Recursive calls use one compiled body, an explicit return site and a separate private array of saved scalar slots. The compiler excludes constants, shared storage, inputs and results from restoration. It copies arguments on entry and supports paired results. Calls require consistent argument kinds and an earlier established return shape. The activation depth is limited to 32 and saved state to 1,024 words in total. An instruction budget and runtime loop counter also apply.
* Numeric fields can hold a float or the exact integer zero. The shared bit pattern alone cannot determine Python's result type. Operations track the possible integer until a float operand or true division resolves it. Unsupported mixed arithmetic and ambiguous output types decline. Comparisons require exact conversion of integers. Negative zero retains its sign.

A separate [diagnostic of the emitted rows](../.cache/spatial63/profile.log) reproduced the exact energy using 97 slots. Its private array reached 58,186 words. The peak suspended state was 138 words and the deepest recursive call reached level 7. These are observed sizes, not workload-specific bounds. The diagnostic was excluded from timings.

## Correctness and integration

The [first executable](../.cache/spatial63/initial/original.log) saved a plan but returned through hosted Python. A trace of the emitted rows exposed a collision between the integer missing-value marker and negative zero. The graph path now uses a NaN payload as its missing marker. A collision forces replay. The [second executable](../.cache/spatial63/second/timing.log) solved Barnes–Hut but lost Richards because the launcher's frozen AST subset omitted a tree walker used by the import-free branch. The final gate uses the compiler's shared walker. Both preliminary packages remain isolated.

The [final original-file check](../.cache/spatial63/original.log) used the exact pinned source. Fresh native execution and an isolated repeat both printed `0x1.f875c83f4d8dap+10`, identical to stock Python. The final recipe has 3,130 instructions and 216 fusion groups. The [payload comparison](../.cache/spatial63/payloads.log) covered 18 modules containing classes, lists and attribute access. Only Barnes–Hut changed. The previous Richards recipe matched byte for byte.

[The serial audit](../.cache/spatial63/audit.log) matched all 477 outputs, all 168 function records and all 114 checks. The [worker routes](../.cache/spatial63/all_apps.json) moved from 155 to **156 of 159**, with no losses from Records62 or the original 98 residents at Callguard. The first child request is included separately from native execution and reuse. All [37 opcode controls](../.cache/spatial63/opcodes.json) retained reuse.

[Independent checks](../.cache/spatial63/matrix.json) covered 64 generated trees and 48 numeric record loops. The [generator](../.cache/spatial63/cases.py) also varied the original simulation 16 ways, including empty and odd input sizes. All 128 matched stock on fresh and isolated repeat runs. [Focused tests](../tests/test_native_graphs.py) cover signed zero, subnormals, multiple recursive sites, allocation while suspended, list growth during iteration, overflow and replay after failed guards. Both the [isolated suite](../.cache/spatial63/stage.log) and the [shared suite](../.cache/spatial63/shared.log) passed 1,504 selected tests.

The [archive](../.cache/spatial63/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `4b6aa1016806c8b04cf1fa9f72d063ce97bba7a5bbcc1b8c368fd28820fe6271`. The [extraction check](../.cache/spatial63/verify.log) matched 2,297 files. The [integration log](../.cache/spatial63/applied.log) records the [patch](../.cache/spatial63/graphs.patch) SHA-256 `b7eb71f0310b4273c4ea02b271d7593df8df24b4616afbf3ae75d48e3e710ec2`. All 311 integrated input hashes and the new test matched the stage. The previous two source files remain in [previous.zip](../.cache/spatial63/previous.zip). Shared generated files remain at their verified versions. Changes are uncommitted at historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602`.

## Whole-process performance

The [harness](../.cache/spatial63/timing.py) compared stock Python, bundled Python, Records62 and Spatial63 on [nine programs](../.cache/spatial63/benchmarks.py) with rotated launch order. Both packaged builds used `run --native`. Each temporary cache saw a complete fresh launch followed by a repeat. The harness waits for descendants after each foreground exit and compares all output digests to stock. Worker comparisons use separate fresh caches.

[Eight orders before integration](../.cache/spatial63/timing.json) took 48.08 ms fresh and 13.81 ms repeat on Barnes–Hut against 58.58 and 40.50 ms on Records62. Stock Python took 34.92 and 34.67 ms. Four worker trials on the new build gave median first request, first native and steady times of 61.35, 10.68 and 5.16 ms respectively. Records62 used a Python child on every request with a 50.24 ms steady median.

[Four rotated orders after integration](../.cache/spatial63/post.json) gave the following medians in milliseconds. Each cell lists fresh foreground, repeat foreground and measured time for both including descendant drain. The [summary](../.cache/spatial63/report.log) gives paired wins and drain separately.

| Program | Stock Python | Bundled Python | Records62 | Spatial63 |
| --- | --- | --- | --- | --- |
| Barnes–Hut | 35.14 / 34.22 / 69.75 | 34.31 / 33.42 / 68.24 | 59.41 / 40.41 / 2416.22 | 47.75 / 13.54 / 61.47 |
| Sample rotation | 33.69 / 33.24 / 67.29 | 32.49 / 31.42 / 63.86 | 47.09 / 21.82 / 451.47 | 23.88 / 7.15 / 31.36 |
| Recursive tree | 38.40 / 38.30 / 76.67 | 37.10 / 36.72 / 74.57 | 53.30 / 40.82 / 322.90 | 28.25 / 11.03 / 39.34 |
| Small tree | 14.28 / 13.85 / 28.14 | 12.49 / 12.18 / 24.68 | 23.12 / 16.29 / 39.55 | 20.94 / 4.43 / 25.39 |
| Property fallback | 14.03 / 13.75 / 27.98 | 12.40 / 12.37 / 24.84 | 18.90 / 15.57 / 34.55 | 20.86 / 15.43 / 36.39 |

The four new residents beat Records62 in every pair in both phases. Stock won cold on Barnes–Hut and the small tree. The combination of a slower initial launch and a faster repeat means the benefit depends on reuse. These cases do not establish panel-wide speedup.

Richards and the property fallback lost all four integrated fresh pairs. In [16 more controls](../.cache/spatial63/control.log), median paired fresh penalties were 0.60 and 2.08 ms respectively. Their repeat differences were below 0.03 ms. A [source planner diagnostic](../.cache/spatial63/declines.log) in separate packaged Python processes found six additional modules loaded for a declined property and a second program with an output effect. These include discovery, stencil analysis and stencil compilation. Their planning medians rose by about 4.8 ms. The diagnostic excludes process startup and uses source modules, so those numbers are separate from the frozen launcher's wall times. Next test deferring compiler imports until needed, and reuse the existing facts pass to avoid walking unaffected trees twice.

## What remains

The [ordinary path](../.cache/spatial63/ordinary.json) shows a different result. Without the native flag, Barnes–Hut took 45.49 and 39.25 ms on Spatial63 compared with 45.47 and 39.45 ms on Records62. The two launches including descendant work took 2,408.09 ms against 2,403.03 ms previously and 70.46 ms on stock Python. Median drain alone was 2,323.62 ms. The independent rotation and recursive programs also spent 381.51 and 228.10 ms draining respectively. The worker improvement does not remove this ordinary training cost.

Three original applications still require Python children. The [call profiles](../.cache/records62/frontier.log) and original sources indicate distinct next requirements.

* DeltaBlue uses a list subclass, ordered removal, shared class attributes, class methods, explicit base dispatch, a mutable global and constraint objects that can reference one another. Storage growth removes one obstacle. The next proof needs to preserve collection aliasing and inherited calls while limiting code expansion. Measure first refusal and the cost of sharing method bodies before increasing compiler budgets.
* Meteor uses imported bisect, recursive sets, list copies and sorted text output. The recursive path here cannot yet preserve all those operations.
* Widgets needs import provenance and the semantics of dataclasses, enums, filtering and stable ordering. Importing arbitrary dependencies during planning would invalidate the effect proof.

Separately, measure ordinary foreground and descendant costs on the residual programs. Attribute work to specific training and discovery sites before changing admission. Preserve late promotion and test programs that only become profitable after more observations.

# Shared call bodies and declaration analysis

December 21, 2026 · Windows x64 · Share66 from [Queue65](NATIVE-RECORD-QUEUES-2026-12-21.md)

## Why share a body

Queue65's [size experiment](../.cache/queue65/expansion.log) ran out of instructions while scalar storage stayed flat. A repeated polymorphic call with a reduction added 52 rows per site. A pair of queue edits added 82 rows. The [new experiment](../.cache/share66/expansion.log) required 1,529 rows for 96 method sites and 1,168 rows for 48 rotations, including return dispatch. Both fit under the existing 4,096-row limit. These compact programs use more slots, 56 and 73 compared with the inline attempts' 40 and 42. The unchanged limits still reject larger expansions.

The [graph compiler](../src/recompyler/_native_graphs.py) first tries the normal inline plan. Only instruction exhaustion, including the constant prefix, permits a retry. A repeated method name or direct function is a candidate for a shared body. Specialization keys distinguish the actual target, argument kinds including the receiver and the current size of the append-only module namespace. Adding a class or global starts a separate group. Signatures with different arities, including omitted defaults, stay separate. Ordinary method lookup and receiver guards still run in the generated body.

Each call evaluates arguments in source order, copies values into private input slots and selects its continuation. The body owns a separate scratch pool. Locals are reinitialized on every entry and the result is copied back before another call can overwrite it. A balanced branch tree returns to the selected caller. An active shared body cannot start another shared call. Recursive activations retain their own bounded stack and do not enter shared lowering. Existing instruction, slot, visit, depth, storage and output guards still apply. The retry may decline if private storage is too large or a proof needs literal information unavailable in a parameter slot.

## Removing repeated analysis

[Numeric lowering](../src/recompyler/_native_numeric.py) now gathers local names, stores, tuple bindings, possible self-calls and record eligibility together. [Record lowering](../src/recompyler/_native_records.py) uses these facts for argument binding and initialization. The cache is keyed by declaration node and lives for one planning attempt including its retry. It contains no generated instructions, values or cross-request state.

The [first trial](../.cache/share66/profile0.log) had shared bodies and repeated analysis. The [second trial](../.cache/share66/profile1.log) shared both. On the same four independent programs plus Barnes–Hut and Richards, cProfile recorded 184,812 and 60,840 tree-walk resumptions respectively. Total profiled time was 603 and 324 ms. These totals include profiler overhead.

In the [alternating packaged comparison](../.cache/share66/compare.log) the two builds produced [identical plans or refusals](../.cache/share66/matching.log) across the 128 generated scripts and nine timing programs. Fresh explicit native launches with the consolidated analysis won 47 of 48 pairs on the four new programs. The median paired savings ranged from 2.28 to 16.16 ms. On Barnes–Hut and Richards the savings were 3.21 and 2.94 ms respectively, winning all twelve pairs each. An independent rotation and a property fallback had paired differences below 0.2 ms.

## Whole processes

All [four generated examples](../.cache/share66/benchmarks.py) exceeded the instruction budget before sharing. The new plans used [1,590, 1,543, 2,380 and 2,826 rows](../.cache/share66/inspect_size.log) respectively. Each Queue65 worker launched a child in all five rounds. Each Share66 worker launched one child, completed one native compilation and reused it three times.

The [process measurements](../.cache/share66/timing.json) rotated four executables over eight rounds with fresh cache roots. The release runs used explicit native execution. Cells show medians in milliseconds for fresh and repeat foreground launches.

| Program | Stock | Bundled | Queue65 | Share66 |
|---|---:|---:|---:|---:|
| Polymorphic methods | 21.94 / 21.41 | 20.12 / 20.16 | 50.15 / 24.38 | 36.05 / 7.56 |
| Queue edits | 17.81 / 17.16 | 15.22 / 14.80 | 33.42 / 18.33 | 27.21 / 5.28 |
| Conditional field updates | 30.10 / 29.49 | 27.97 / 27.78 | 63.54 / 27.22 | 37.27 / 6.43 |
| Two return values | 34.85 / 33.76 | 33.17 / 32.52 | 70.02 / 27.39 | 45.80 / 10.36 |
| Barnes–Hut | 34.60 / 34.44 | 33.33 / 33.18 | 46.02 / 13.54 | 42.88 / 13.55 |
| Richards | 38.93 / 38.24 | 37.91 / 38.11 | 34.47 / 7.31 | 31.54 / 7.23 |

On the new programs Share66 won all 32 pairs against Queue65 in each phase. Cold starts lost to stock and bundled Python on all four. The [separate four-launch comparison](../.cache/share66/crossover.log) measured cumulative wall time including descendants, in six rotated orders. The two arithmetic cases beat stock and bundled Python after two launches in all six rounds. With queue edits the first two launches beat stock in five rounds and bundled in none. With method calls the first two beat stock in two rounds and bundled in none. By three launches Share66 was ahead of both in all 24 comparisons per interpreter.

The [ordinary path](../.cache/share66/ordinary.json) still launched Python and drained for about 223–294 ms on Share66. All four repeat medians were slightly to materially slower than Queue65 in that small two-round sample. The ordinary execution policy did not change. Neither these timings nor the four new examples support a panel-wide speed claim.

## Verification and limits

[Share66 ZIP](../.cache/share66/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `02a684815505440222497200b33aa8e47bd19926f4de0b102386f265fd15b541`. The [serial audit](../.cache/share66/audit.log) matched 477 outputs, 168 function records and 114 checks, retaining **156/159** resident applications. The [37 opcode controls](../.cache/share66/opcodes.log) retained reuse. [27 pinned class and attribute sources](../.cache/share66/payloads.log) had identical plans or refusals. The [128 variants](../.cache/share66/matrix.log) matched stock on fresh and isolated repeat launches. The [23 focused tests](../tests/test_native_shared_bodies.py) cover ordering, independent caller state, defaults, heterogeneous arguments, class declarations between sites, branch-local state, exceptional replay, analysis lifetime and rejection at limits.

Both the [isolated](../.cache/share66/stage.log) and [shared](../.cache/share66/shared.log) launcher suites passed 1,602 tests. All 311 release inputs and the new test matched the [staged changes](../.cache/share66/applied.log). The generated files retained the Admit64 hashes. The [integrated rerun](../.cache/share66/summarize.log) won all 16 new-program pairs against Queue65 in each phase. Repeat medians were 7.53, 5.36, 6.41 and 10.30 ms in table order. Barnes–Hut and Richards started in 41.84 and 31.63 ms respectively, down from 46.48 and 33.79 ms on Queue65.

DeltaBlue still needs class attributes and class methods. A next experiment should preserve the order of class-level initialization and guard inherited binding when a base or subclass receives a later assignment. Check cached reads, rebinding, aliasing and method lookup against independent programs. Never treat a populated class dictionary as immutable solely because the first read succeeded. Global rebinding, mixed numeric fields and string formatting remain separate constraints. Meteor and Widgets still require additional import and collection semantics.

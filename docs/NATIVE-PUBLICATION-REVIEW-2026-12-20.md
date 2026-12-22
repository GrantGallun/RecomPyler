# Training publication cost and Whole 46 review

December 20, 2026. TrainReach remains the verified release. The two candidates below are isolated and have no integrated speedup result. The [TrainReach report](NATIVE-TRAINING-ENTRIES-2026-12-20.md) covers the last release and its sparse discovery tradeoff.

## What a trained object hit still costs

Before the gaming request, the [replay driver](../.cache/publishcost/profile.py) used the TrainReach packaged runtime and four saved snapshots, expr, yielding, n116 and n091. Each snapshot had three independent cache roots. In each root a fresh child compiled once, a second reused the object with phase timers, and a third reused it without the nested hooks. All three read the same observations and checked admission. The parent timed each process through exit. The [36 observations](../.cache/publishcost/replay-trainreach/data.json) measure compiler children in fixed order. They exclude application work and parent scheduling. They cannot establish user-visible launch speedup, background drain or residency.

| Median over 12 children, ms | Empty cache | Object hit |
| --- | ---: | ---: |
| Process wall time with phase timers | 301.98 | 155.48 |
| Worker startup inside script | 3.02 | 3.16 |
| Read feedback and screen | 6.23 | 5.82 |
| Import typed cache and dependencies | 75.43 | 78.07 |
| Import remaining typed modules | 6.45 | 6.72 |
| Runtime signature | 8.00 | 8.71 |
| Prepare trained object | 6.89 | 17.55 |
| Publish module | 2.53 | 2.03 |

All 12 fresh roots emitted an object. All 24 later children reported a trained hit with no LLVM write. Median wall time on the third launch was 145.46 ms. On a miss the median typed compile took 147.68 ms, including 12.25 ms for assembly parsing, 28.25 ms for optimization and 77.53 ms for object emission. Nested intervals and separately aggregated medians do not add to wall time.

The largest visible cost on hits was importing the typed cache and its dependencies. Separate the identity and object lookup path from compiler imports if the same build ID, target, profile, dependency graph and validation can be checked before loading the backend. Measure startup on misses as well. A hit still needs object preparation and publication.

## Scheduler experiment

The [isolated patch](../.cache/publishcost/scheduler.patch) and [input hashes](../.cache/publishcost/scheduler.json) cover the adaptive entry rules, cache worker, typed cache and worker admission tests. The existing [instruction stream](../src/recompyler/_instruction_stream.py) supplies original offsets, control flow and resolved global names. Adaptive bytes are read only at instruction offsets. Explicit feedback still overrides generic instructions under the existing rules. The live path without a snapshot retains adaptive disassembly. A worker with no ranked modules can publish a dependency-checked empty generation without importing subprocess support.

On stock CPython 3.14.4, the [comparison](../.cache/publishcost/screencheck.py) matched TrainReach on 26 observations across 12 snapshots and 24 synthetic combinations. Checks covered feedback, entry and dependency decisions, loop steps, global names and the specialized operation sequence. Controls included a large operand, nested loops, a yield outside a loop and a conditional bypass. A fresh isolated worker published and reopened an empty generation without importing dis, subprocess or llvmlite. All 13 [admission tests](../.cache/publishcost/scheduler/test_worker_admission.py) passed with plugin autoload disabled and a fresh private temporary directory. The typed cache edits have syntax and field comparisons only. No packaged timing or LLVM execution has been run for this patch. The heavy cache import above is still present.

## Whole 46 correctness review

The [private report](../../whole46-lab/docs/whole46.md) uses Join51 as its control. Its 24 programs improved on worker repeat, with a cold median regression from 40.621 to 41.850 ms. Those timings belong to the original private candidate. The [frozen patch](../../whole46-lab/whole46.patch) needs the [review corrections](../.cache/publishcost/review.patch) before integration.

* A map lookup initialized a writable result by copying zero. The new constant tracker could continue treating that slot as zero after a match. For example, indexing ["wrong", "right"] by {3: 1}[3] emitted "wrong". A loop over range({3: 2}[3]) lost both iterations. Allocate a writable join slot explicitly. Resolve a proven integer key against the current closed map and preserve its value, including a dynamic slot. Keep runtime checks on unknown keys.
* A range object can raise during construction even when unused. The original planner accepted range("bad") and could drop the TypeError handler. Check supported scalar arguments at construction and decline unsupported inputs before executing effects.

The [original probe](../.cache/publishcost/whole46-before.log) and [reviewed probe](../.cache/publishcost/whole46-after.log) show the differences. The review adds four execution cases and six decline cases. Five of 43 planner controls failed before correction. [All 43](../.cache/publishcost/guard-reviewed.log) passed in the reviewed planner. [All 24](../.cache/publishcost/verify.log) pinned source and plan checks matched. These checks inspect plans. The new execution cases still require a built worker.

## Integration order and gates

Only the designated integrator should update the shared product paths. Recheck the handoff and input hashes immediately before editing. The [stack check](../.cache/publishcost/stackcheck.py) applied the following changes in a disposable repository, verified all 13 final file hashes after LF normalization and compiled Python syntax. The shared production files remain unchanged.

| Order | Artifact | SHA-256 |
| --- | --- | --- |
| 1 | Whole 46 | `20d4f369cd193b2ac135f2692e498b8394bb4d13a0d965b23a0ce4934a242dd0` |
| 2 | Correctness review | `82ee87ee60da5ea11390c492abbce6797dda9e59b661f25dc3a2c13795c0376c` |
| 3 | Independent scheduler experiment | `e71c3b420e1ff07d91ea1e6f76613a3a60bee14b3ddc2b58477ce4f9395d391d` |

After gaming limits lift, validate the first two changes together over TrainReach. Run focused packaged checks for map lookup, construction failures, caught exceptions, replay, output integrity and prior closed frames. Compare whole-process cold and populated launches and worker reuse separately against TrainReach, stock and bundled Python. Check independent variants and existing workloads. Evaluate the scheduler separately on that baseline, including the frozen opcode table, cache invalidation, changing generators, mixed modules, live feedback, empty publication and actual compiler hits. Record foreground exit and drain separately. Keep one test or build at a time and audit each proposed release before promotion.

## Follow-up experiment · Delay typed lowering until a miss

The [fourth patch](../.cache/publishcost/hit.patch) depends on the scheduler changes in step 3. SHA-256 `1d462dd7d1b1a630951b912ef95f0bd6f187ea6144900c7df4ba9d506f997d94`. The [manifest](../.cache/publishcost/hit.json) names five paths. The [four-patch check](../.cache/publishcost/hitstack.py) verified the starting files, applied in order to private copies and checked all 17 resulting LF-normalized hashes and Python syntax. No shared product changes.

An isolated training process previously loaded the compiler before looking for a stored object. The new [configuration module](../.cache/publishcost/hit/_typed_config.py) supplies the same default limits, builtin argument rules and runtime relocation objects to both the cache and the compiler. It participates in both the compiler digest and the native cache build ID. The first build with this change invalidates old objects.

The [reader](../.cache/publishcost/hit/typed_cache.py) uses the adapter's Python image bounds when no typed compiler is loaded. The existing compiler still decides eligibility if present, including trace settings and altered budgets. Only a miss requires importing the typed compiler in a fresh trainer. Publication still processes per-owner bindings, observed entries, object digests and the lazy image. Ordinary JIT linking still constructs the process symbol table.

The real key still requires llvmlite binding for the host CPU, LLVM version and target triples. The binding package also imports llvmlite.ir. This experiment defers RecomPyler's builder, typed compiler and lowerer. It cannot claim the entire 78.07 ms import cost as a saving. The module import cost must be measured through the end of the child because some work moves into lookup.

### Evidence while gaming

* [Definition comparison](../.cache/publishcost/compareconfig.py) matched the original 35 runtime roles, 23 builtin rules and 14 option combinations. The host name was supplied identically to both paths. Both build input lists contain the new module.
* [Focused checks](../.cache/publishcost/hitcheck.py) on stock CPython 3.14.4 passed 14 lookup and 13 scheduler cases. The [lookup tests](../.cache/publishcost/hit/test_trained_lookup.py) model a hit through publication, 12 changes that must leave work for the compiler and delegation to an already loaded compiler. Test doubles supply the platform, protected storage, CPU and build identity and image conversion. No generated code was run.
* One test was skipped on stock Python. On the matching fork it must compile two functions in a fresh child, recover both in a second child without importing typed or lower_llvm, compile just the changed profile in a third, and recover both in a fourth. It loads each resulting pack and checks both functions. Recheck the existing native cache corruption, alias, trace and generator controls on a rebuilt package.
* The [paired replay](../.cache/publishcost/hitreplay.py) dry run found four distinct snapshots and started zero children. Once builds are permitted, use the scheduler-only release as control and the fourth-patch release as candidate. Pass their two directory names under `.cache` followed by `--run`. Four counterbalanced rounds use separate roots for each build and case with a cold child followed by a hit. The earlier profile driver explicitly imports the compiler and depends on the previous module layout, so keep it for TrainReach evidence only. Follow up with application timings, drain and release gates as above.

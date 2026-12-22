# Shared wrapper screening and nested call observation

December 21, 2026. Private candidate after [first-call range screening](NATIVE-RANGE-SCREEN-2026-12-20.md). TrainReach remains the verified release. The shared compiler and runtime sources are unchanged.

## Findings

The ordinary runner paid for lowering a function that only bound a local helper, even when its branch never ran. A module-level name scan cannot see this local. In the parent, a single 32-iteration helper requested training without completing a native invocation.

The [candidate](../.cache/publishcost/wrappers.patch) shares the session's local binding test with lightweight discovery. After indexed and cached opportunities, a simple name-free wrapper can stay in Python and watch actual calls within the existing caller budget. The predicate excludes exception tables, captured variables and immediate lambda calls. For named wrappers the ordinary runner uses the session's live dependency check and preserves candidate inner ranges. Direct range-only functions keep their previous path. A retry carries decoded instructions, checks live bindings again and keeps a possible field access eligible for a layout sample.

A second distinction matters for training. The [Windows runtime](../src/recompyler/ir/_typed_stencil_rt.h) installs the stencil on a function when the function API is available. The caller recorded attempted installs by code. With seven newly created functions sharing one code object, the [instrumented check](../.cache/publishcost/wrappers/watch.py) saw seven calls and only one dispatch. Re-enabling observations alone [still lost the repeat request](../.cache/publishcost/wrappers/stack-30wvoyva-screen.json) because one restored hit removed that code's counts. Training now remembers a weak reference to the installed nested function. A different function at a watched site reopens observation and drops the layout's claim to cover every invocation. No native entry is transferred to another function.

## Verification

* [88 focused tests passed](../.cache/publishcost/wrappers/verified.log) on bundled Python, including the two [initial failures](../.cache/publishcost/wrappers/before.log) for local binding and exclusions. The session tests check changed constructor bindings and retained reductions.
* [23 scripts](../.cache/publishcost/wrappers/comparison.log) ran twice per overlay with the [parent](../.cache/publishcost/wrappers/stack-gdttmbqh-screen.json) and [candidate](../.cache/publishcost/wrappers/stack-lkrd7_od-screen.json). All outputs matched stock. No case lost a reported hit. The leaf and unused helper avoided both imports. Four named wrappers avoided lowering. A method kept 32 hits and the inner reduction kept its region. A helper plus a separate loop went from one to two hits. Monitoring slots were released and LLVM stayed unloaded.
* [Three launches of the portable test body](../.cache/publishcost/wrappers/stack-lkrd7_od-chain.json) shared one cache. Inputs 72, then 72 and 3, then 72 and 96 each produced one hit. The two repeats reused the recipe. Only the last requested training. The portable launcher's publication assertion still needs a real worker.
* Recreated functions still execute in Python after the first installed instance. The wide-integer case produced the stock value with zero hits and a single declined dispatch. It deferred training where the parent requested it. The caught division error also had zero hits. The delayed branch requested training only on repeat when a cached recipe first ran on a short input. Check the worker outcome and repeated guard misses before promotion.

## Whole-process smoke measurements

Milliseconds, first / repeat. [Two opposite orders](../.cache/publishcost/wrappers/pairs.json) per overlay, one direct control per position. Serial idle priority on one core during gaming. The overlays include statistics, intercept timers and worker requests and use private caches. Only cases with reusable entries populate those caches. No background compilation, publication or persistent engine residency was measured.

| Input | Stock | Bundled | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Local scalar helper | 31.77 / 31.54 | 31.41 / 42.04 | 54.59 / 54.82 | 50.08 / 48.84 |
| Nested loop | 27.97 / 27.47 | 28.97 / 29.86 | 63.59 / 54.24 | 59.46 / 55.28 |
| Sequence with global scale | 27.79 / 25.95 | 28.99 / 25.51 | 61.49 / 68.07 | 51.64 / 54.68 |
| Direct range control | 29.54 / 27.28 | 28.64 / 41.18 | 57.53 / 54.56 | 57.86 / 52.33 |

The nested loop gained a native completion but its repeat median regressed by 1.04 ms. The direct range control regressed by 0.33 ms cold. The direct interpreters won all four. The two-order sample is insufficient for a release claim.

## Replay and next work

[Manifest](../.cache/publishcost/wrappers.json) and [replay](../.cache/publishcost/wrappers/replay.log) cover the four changed files on stack-gdttmbqh. All 39 patches matched across 61 paths on stack-lkrd7_od. Patch SHA-256 is `89185eaf14b7a698d40391fe7dbbbc7f1bc0d7bdf173e09d9988737cc787e2c6`.

Next examine whether the existing recipe restore path can reuse analysis for a newly created function with all guards intact. Compare work against keeping observation alone, including tiny helpers, late inputs, different globals and the caller cap. After gaming, verify the dictionary correction first. Exercise the frozen launcher, worker publication, warm pack execution and integrated semantic and performance gates before promotion.

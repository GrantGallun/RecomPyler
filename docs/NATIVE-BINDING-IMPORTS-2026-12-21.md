# Remove callback imports introduced by shared argument binding

December 21, 2026 · Isolated candidate · Gaming limits active

[callbackimports.patch](../.cache/publishcost/callbackimports.patch) SHA-256 `a0c28c01b07efe66574b079b42bd0f680a7b00ad892a876159681e4a40bea19f` follows [default metadata](NATIVE-DEFAULT-METADATA-2026-12-21.md) on stack-lcxquipp. [Replay](../.cache/publishcost/callbackimports/replay.log) verified 46 patches and 62 remaining paths in stack-h9vft0pl, including absence of the experimental binder module. The retirement affects only a private module introduced two patches earlier. No shared production files changed.

## Scope and evidence

The private binder introduced a regression. Python invokes an application import hook even when a requested module is already loaded. [A focused check](../.cache/publishcost/callbackimports/before.log) saw four extra imports in compilation, packing and restoration. On five [fresh and repeat probes](../.cache/publishcost/callbackimports/after-import.log), the parent introduced seven observable binder import calls including three for one expression and one on a cached launch. Stock Python, the TrainReach runner and the candidate had no such calls.

The source planner, closed frames and stencils now use the same call binder in the existing frozen instruction module. Batch and training profiles also reuse its default presence check. Cache validation reads exact dictionary storage directly so it can restore a cached function without loading the decoder. No new package is required. The [full trace](../.cache/publishcost/callbackimports/importseq.log) still shows existing cold imports from both runners through execution of the loop. All five candidate repeats saw no import calls in this interval. Broader cold hook transparency remains open.

[183 focused tests](../.cache/publishcost/callbackimports/tests.log), [86 source tests](../.cache/publishcost/callbackimports/source_tests.log) and [400 layout comparisons](../.cache/publishcost/callbackimports/layout.log) passed. [Dictionary subclass checks](../.cache/publishcost/callbackimports/cache.log) remained correct. [Changing defaults](../.cache/publishcost/callbackimports/process.json) still caused compilation only on new values. Hits, compiler imports and intercepted worker requests matched the parent.

## Process observations

Fresh / repeat median milliseconds from two opposite orders in [ordinary controls](../.cache/publishcost/callbackimports/stack-h9vft0pl-pairs.json) and the changing-default probes. Each overlay ran one idle-priority process at a time. Timers and worker launches were intercepted. The first stock keyword run was an outlier and is included.

| Case | Stock | Bundle | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Positional | 29.43 / 27.90 | 27.34 / 26.07 | 58.38 / 50.63 | 73.64 / 50.55 |
| 22 calls | 27.35 / 26.11 | 26.73 / 39.06 | 59.64 / 52.90 | 61.84 / 52.10 |
| Default | 27.37 / 38.90 | 26.43 / 25.38 | 56.34 / 50.63 | 56.47 / 50.15 |
| Keyword | 351.17 / 27.12 | 27.36 / 26.05 | 56.47 / 50.64 | 57.51 / 57.76 |
| Changing helper | 29.88 / 26.43 | 27.36 / 26.39 | 59.44 / 52.04 | 58.14 / 60.66 |
| Changing constructor | 31.82 / 26.28 | 26.47 / 25.34 | 58.30 / 60.95 | 58.35 / 69.92 |

Keep the semantic correction. No timing win established. Next prevent compiler imports under application hooks, check recovery when the original hook is restored, and continue isolating monitored startup cost. Full frozen packaging and worker validation remain deferred.

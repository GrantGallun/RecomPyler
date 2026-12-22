# First-call range screening and launch costs

December 20, 2026. Private candidate on [shared recipe data](NATIVE-RECIPE-DATA-2026-12-20.md). TrainReach remains the verified release.

## Attribution

[Instrumented runner launches](../.cache/publishcost/launchcost/stack-49xujukq-split.json) put all 16 layout encodes together at 0.033 ms for eight functions. Publication took 6.373 ms. A plain script spent 3.122 ms arming the runner. Keep independent binding snapshots. Avoiding a second serialization appears unlikely to move process time appreciably.

A short direct range paid for the stencil operations module even when the first call stayed in Python. The overlay loaded it in 2.016 ms including the instruction reader and opcode metadata. This measurement includes filesystem imports. The launcher generator already [freezes these modules and the opcode table](../.cache/publishcost/stack-49xujukq/tools/freeze_launcher.py). The import times overlap and cannot be added or treated as packaged startup costs.

## Shared implementation

The instruction reader now owns bytecode expansion, direct range operands, the existing bound proof and weakly held decoded state. First-call discovery checks for a direct range after existing installation and cache opportunities. A short traversal can defer with this state alone. The full stencil plan extends it, reusing the same decoded instructions, offset map and bounds on admission. A different code identity cannot inherit the observations. Existing complete plans return directly on retry without repeating an import. No thresholds, builtin guards or worker decisions changed.

This moves code into a module also used by training and generator discovery. Its marshalled size increased from 10,372 to 18,331 bytes. The stencil operations module fell from 43,636 to 36,649 bytes. Check costs for clients that only use the instruction reader.

## Verification

* [84 focused tests passed](../.cache/publishcost/launchcost/verified.log), including instruction parity with disassembly, extended jumps, guard and cache checks, retry identity, and shared foreground and worker admission. The first candidate [repeated an import](../.cache/publishcost/launchcost/import-red.log) on an already complete plan. The final candidate avoids it. Tests requiring the extension ran with the bundled interpreter. The harness explicitly puts the candidate IR directory first so both consumers use the same admission function.
* [14 scripts across both versions](../.cache/publishcost/launchcost/stack-gdttmbqh-retry.json) matched stock output and each other's runtime counters, timer and worker requests, and manifest presence. Five short inputs skipped the planner. Both small-to-large sequences completed the large invocation natively and requested training. Three calls with four iterations produced two native completions and deferred training. Other cases include a wide integer, a replaced range, a rebound argument, nested loops and the admission boundary.
* An [in-memory module check](../.cache/publishcost/launchcost/resident.log) isolated deserialization, module execution and the first range decision with opcode metadata available. The four-iteration case saved a median paired 111.75 microseconds across 12 orders and won every pair. At 4,096 iterations the candidate lost 9 of 12 pairs and added a median 21.35 microseconds. This is a component measurement, excluding launcher initialization and later compilation.

## Whole-process smoke results

Milliseconds per process, first / repeat with the same private cache. [Two alternating orders](../.cache/publishcost/launchcost/pairs.json) per overlay. Direct controls each have one process per position. These were serial idle-priority launches on one core while gaming. The overlays include a statistics harness and intercept timers and compiler requests. The short cases use the same directory again without publishing a ready pack.

| Input | Stock | Bundled | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Four iterations | 34.64 / 48.40 | 29.39 / 26.81 | 53.15 / 52.29 | 54.90 / 68.03 |
| Descending by two | 29.93 / 40.48 | 28.02 / 25.99 | 52.28 / 60.77 | 50.33 / 51.79 |
| 85 iterations | 43.14 / 26.47 | 27.95 / 27.22 | 58.62 / 54.33 | 57.23 / 54.89 |

The candidate's two four-iteration repeat launches took 86.56 and 49.50 ms. Both four-iteration medians regressed. Descending improved in both positions. Direct Python won all three. These samples support a narrower import path, without proving a release speedup or background completion.

## Replay and next checks

[launchcost.patch](../.cache/publishcost/launchcost.patch) SHA-256 `64240458285f42ac5c0da520b9a4488edd7249865bdc6f0545bd3de93e4b17f8` follows dedup.patch on stack-49xujukq. The [file manifest](../.cache/publishcost/launchcost.json) names five paths. [Replay](../.cache/publishcost/launchcoststack.py) checked [38 patches and 61 paths](../.cache/publishcost/launchcost/replay.log) in stack-gdttmbqh. Artifacts are local to the cache.

Use the bundled interpreter with [tests.py](../.cache/publishcost/launchcost/tests.py) and [resident.py](../.cache/publishcost/launchcost/resident.py). The [split](../.cache/publishcost/launchcost/split.py), [retry](../.cache/publishcost/launchcost/retry.py) and [paired](../.cache/publishcost/launchcost/pairs.py) probes use stock Python as a controller. Pass the replay name and run serially.

After the resource limits lift, recheck the dictionary correction, frozen and disk module paths, generator eligibility and worker publication. Compare large first calls and short-to-large promotion against the integrated parent. Check whole-process cold, repeat and drain times separately. Next compare wrapper admission in the session and ordinary runner. The session already asks whether the wrapper itself needs Python before attempting full lowering. Preserve independent callee probes and eligible inner regions when evaluating that decision.

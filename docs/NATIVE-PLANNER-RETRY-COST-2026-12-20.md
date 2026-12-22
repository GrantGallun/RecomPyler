# Reuse scope validation and defer fallback trees

December 20, 2026. Isolated candidates after [ordered mapping values](NATIVE-ORDERED-MAPPING-VALUES-2026-12-20.md). TrainReach remains the verified package. No shared compiler edits, launcher builds, workers or release panels in this step.

## What changed

A script can reach the original planner, a guarded alternative, then a scalar fallback. For 19 of 29 probes, the retry compiled the original module again even though the ordinary planner had compiled every statement. An appended synthetic entry still includes the complete original body. Rewritten declarations alone cannot establish that fact.

1. Keep successful scope checks local to one retry sequence. Mark the original only after compilation succeeds. An early decline or failed compile still requires validation. Preserve the source validation callback and compile generated trees independently. An edited tree starts with no proof on its next request.
2. Prepare guarded variants first. A deferred function fills missing locations on the scalar reduction, or clones the proved mapping edits and fills locations, only after the preferred plans decline. The eager normalization functions still return complete trees. A preferred plan returning nothing or raising ValueError keeps the fallback. A final ValueError propagates.

## Evidence

[Cost probe](../.cache/publishcost/plancost/cost.py) with the bundled 3.14 interpreter and private parser. Twelve training inputs, eight Whole 51 inputs, seven mapping variants and two controls. O denotes the original, W the complete original plus a wrapper and G generated code. The [parent](../.cache/publishcost/plancost/base.log), [scope change](../.cache/publishcost/plancost/verified.log) and [combined](../.cache/publishcost/lazyplan/verified.log) have identical outcomes, 28 recipes and one decline.

| Work across 29 plans | Parent | Scope reuse | Both |
| --- | ---: | ---: | ---: |
| Compiles covering the original | 48 | 29 | 29 |
| Generated compiles | 26 | 26 | 26 |
| Scalar reduction location walks | 14 | 14 | 5 |
| Mapping fallback clones and location walks | 8 | 8 | 1 |
| Median batch ms with modules loaded | 52.375 | 50.786 | 49.521 |

[Counts before deferral](../.cache/publishcost/plancost/analysis.log) and [after](../.cache/publishcost/lazyplan/analysis.log). [Six orders](../.cache/publishcost/lazyplan/paired.log) exercised all permutations with rotating source order. The [paired probe](../.cache/publishcost/lazyplan/paired.py) checked recipe equality every time. Median paired reductions were 2.89% and 5.45%. The combined batch won all six comparisons. Single instrumented runs varied, including a slower scope-only total. These brief idle-priority, single-core observations exclude startup, imports, execution and cache publication. They establish no whole-process gain.

[51 independent sources under two warning policies](../.cache/publishcost/lazyplan/controls.log) matched across all three versions. Each had 26 native results, 34 declines, 32 syntax failures and 10 ValueErrors. Warning categories, messages and positions matched. [Controls](../.cache/publishcost/lazyplan/controls.py) include duplicate keys, early exits, invalid scopes and arithmetic faults. The [104 archived results](../.cache/publishcost/digitpanel-lazyplan.log) retain the same three previously accepted digit changes. [Twelve training recipes](../.cache/publishcost/lazyplan/training.log) and [23 mapping recipes](../.cache/publishcost/lazyplan/mapping.log) held. These groups overlap.

[Freeze input check](../.cache/publishcost/lazyplan/frozen.py) confirmed private AST bindings on all three changed modules. Their [uncompressed marshalled code](../.cache/publishcost/lazyplan/frozen.log) grew by 1,165 bytes combined. Check startup and final executable size on the integrated build.

## Integration order

29. [plancost.patch](../.cache/publishcost/plancost.patch) SHA-256 `793092db982eb931f733c2265aabbdfa28105e7592c8d4c205f0a3c2e4c9b3b0` on maptotal.patch. [Manifest](../.cache/publishcost/plancost.json), [50 files verified](../.cache/publishcost/plancost/replay.log) in stack-661548, [453 passed and 53 skipped](../.cache/publishcost/plancost-stack-661548-tests.log).
30. [lazyplan.patch](../.cache/publishcost/lazyplan.patch) SHA-256 `6d9228a27a7072038ddd2d6edd25be25c951c2896c7cf05ec494efa27cfa6ad1`. [Manifest](../.cache/publishcost/lazyplan.json), [replay script](../.cache/publishcost/lazyplanstack.py), [51 files verified](../.cache/publishcost/lazyplan/replay.log) in stack-636744, [461 passed and 53 skipped](../.cache/publishcost/lazyplan-stack-636744-tests.log). The offline runner deliberately excludes launcher-dependent coverage.

Callguard retains integration. Check claims and hashes again before editing product files. Preserve Whole 46 with review.patch and siteclear. Once resource limits lift, check corrected dictionary indices first, run the original-source worker and process checks, then serial package audits. Compare small declines, successful first attempts, reduction retries and populated-cache launches against stock, bundled Python and TrainReach. Include eventual promotion and keep background drain separate from native completion and residency.

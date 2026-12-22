# Cold planning for nested output

December 20, 2026. Private candidate on the [corrected Whole 46 planner](NATIVE-PUBLICATION-REVIEW-2026-12-20.md). The [original private results](../../whole46-lab/docs/whole46.md) reported a 40.621 to 41.850 ms increase in median cold time against Join51. TrainReach remains the verified shared baseline. This investigation counts work. It does not measure launch latency.

## How the planner chooses a path

The scalar driver can capture a sequence of top-level print statements. It generally rejects intermediate output inside a loop, handler or called frame. The previous ordering tried function normalization, loop rewrites and synthetic entry construction before attempting direct closed-frame lowering on these programs.

The [candidate](../.cache/publishcost/driver/_native_run.py) records nested calls to the name print during the existing scan of the syntax tree. An ordinary terminal print under the main guard stays visible through the same application_body helper used by the scalar driver. This distinction eliminated one unnecessary attempt in an independent script. A bare reference to print does not count as a call.

Only the existing closed-program candidates enter the new ordering. Imports, known failures, asynchronous function definitions, lambdas and assignment expressions stay on their existing path. For nested output, try the original program's closed frames first. The usual binding checks, control flow, iteration limits, exception rules, formatting checks and checked arithmetic decide admission. A declined attempt leaves the original tree and validation callback for the scalar planner. No source names, application IDs, expected outputs or timing thresholds enter policy.

## Evidence

| Offline measure | Reviewed Whole 46 | Reordered |
| --- | ---: | ---: |
| Selected planner calls on 24 scripts | 133 | 71 |
| Calls to ast.iter_child_nodes while planning | 6,041 | 5,310 |
| Distinct native planning modules loaded across those scripts in one bundled process | 17 | 8 |
| Matching original pinned recipes | 24 | 24 |
| Matching earlier recipes | 80 | 80 |

The [counter](../.cache/publishcost/adriver.py) checks each source hash and records calls to the tree, reduction retry, frame, driver, normalization, analysis, ordering and lowering functions listed in the script. Fourteen of the 24 call sequences changed. Counts are given for the same planning scope in the [reference](../.cache/publishcost/reviewed-work.json) and [candidate](../.cache/publishcost/driver-work.json). Function costs vary. These counts do not translate proportionally into milliseconds. The future-annotations case uses the closed-script path directly after identification.

The [independent comparison](../.cache/publishcost/compareplans.py) used 37 opcode controls, 19 upstream inputs, 16 closed-frame examples and eight earlier whole programs. [All 80 recipe digests](../.cache/publishcost/driver-compare.log) matched and no prior case needed an additional closed-script attempt. The comparison reproduces the relevant future-annotations normalization before planning. Provider path validation and protected cache publication remain release checks.

The [private parser control](../.cache/publishcost/privateplanner.py) used TrainReach's bundled Python 3.14.4, the release builder's private AST transformation and disposable patch outputs. It matched all 104 recipes under both the [previous order](../.cache/publishcost/private-reviewed.log) and the [candidate order](../.cache/publishcost/private-driver.log). Module counts are the union after the first 24 scripts in each of two fresh interpreters. This exercise did not freeze a new executable, run source programs or load LLVM.

[Ten focused tests passed](../.cache/publishcost/driver-tests.log) on the disposable copy. They check early successes, guarded terminal output, imports, aliases, unsupported syntax and preserving the original diagnostic path after a decline.

## Handoff

[driver.patch](../.cache/publishcost/driver.patch) SHA-256 `2e215549dedbdc919d5c541b3720a0d8f3ba0f5200c2fef37e0032139dabb5b0` changes tools/_native_run.py and adds tests/test_closed_output_order.py. [Manifest](../.cache/publishcost/driver.json). Apply after Whole 46 and its correctness review. The patch is independent of scheduler, hit and mixed. The [six-patch check](../.cache/publishcost/driverstack.py) applied all changes to a disposable copy and verified 21 LF-normalized hashes and Python syntax.

Compare the corrected pair alone against the pair plus this change before attributing cold gains. Rebuild the launcher with the updated planner. Check fresh and populated native runs, ordinary launches and resident reuse separately. Include common scalar drivers, repeated print output, unprofitable nested output that falls back, syntax warnings, unsupported hooks, failed guards, uncaught exceptions and side effects. The additional test during the ordinary syntax scan and earlier imports on a decline can cost time. Retain this ordering only if end-to-end evidence supports it.

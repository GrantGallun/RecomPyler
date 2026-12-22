# Fitting computed integers into closed output

December 20, 2026. Candidate based on [closed membership](NATIVE-CLOSED-MEMBERSHIP-2026-12-20.md). TrainReach remains the verified release. The executable checks below concern the earlier isolated Whole 46 package.

## Executable evidence

The [serial control](../.cache/publishcost/outcli.py) used the unmodified executable from the Whole 46 candidate archive with SHA-256 `60d927f45682b144cfd834af681e2da6c4b03e21bb210fdd810dbb97fa418dcc`. The extracted executable matched the archive. Each source had a separate empty cache followed by one populated launch with native mode explicitly enabled. Stock Python 3.14.4 provided expected bytes.

| Control | Fresh launch | Populated launch |
| --- | --- | --- |
| [12 lines of computed integers](../.cache/publishcost/out-cli-619432/results.json) | native-cold, exact | native-run, exact |
| Same program with 13 lines | Hosted, plan unavailable | Hosted, cached decline |
| [Literal text](../.cache/publishcost/out-cli-664724/results.json) | native-cold, exact | native-run, exact |
| Multiplication overflow after one line | Hosted, plan saved, output once | Hosted, guard fallback, output once |
| Dictionary result used as a list index | native-cold, wrong | native-run, wrong |

The last case printed `wrong` where stock printed `right`. The original package must stay isolated. Keep the [correctness review](NATIVE-PUBLICATION-REVIEW-2026-12-20.md) attached to Whole 46. The [same-source check](../.cache/publishcost/outcontrol.log) on the candidate produced the expected 13-line bytes, selected the right index, retained the overflow exit and preserved literal text in the hosted diagnostics.

## Change

The encoder and closed program planner now use a common numeric field limit. The executable format still allows 12 fields and 512 encoded bytes. Previously the planner reserved a field for every computed integer, even if the exact result was known after successful execution. Surplus literal integers already had a text representation.

The [patch](../.cache/publishcost/output.patch) keeps the existing layout when the computed fields fit. On overflow it visits the fields from the end and converts only as many proven signed integer results as needed into decimal text. Adjacent text is combined to reduce length prefixes. Unknown results retain their slots. Every producing instruction and arithmetic guard runs before any output is visible. If unknown fields alone exceed capacity, this path declines. The ordinary encoder still checks the final bytes and character set. An independent sequence plan can still succeed.

## Candidate checks

* The general planner accepted [four of nine inputs before](../.cache/publishcost/outplan-base9.log) and [nine after](../.cache/publishcost/outplan-final9.log). Four additions are successful output examples. The fifth is the deliberate overflow case, which must execute in Python after the guard. Counting all five as native completions would be incorrect.
* The [bundled private parser](../.cache/publishcost/private-output.log) selected the closed path for exactly those five new plans. The other four kept separate paths. All 104 reference recipes matched and the 18 membership examples retained their paths.
* The [wire check](../.cache/publishcost/outwire.py) unpacked candidate headers and rows, checked scalar slot references and decoded length prefixes, printable bytes and line breaks. It used TrainReach's hosted stencil adapter to read individual result words and a separate Python decoder for the output. [Thirteen outputs matched and three guarded exits occurred](../.cache/publishcost/outwire.log) across 85 calls. The exits covered multiplication overflow, division by zero and negative shift. One 120-value print fit in 388 encoded bytes.
* [82 focused tests passed](../.cache/publishcost/output-tests.log). The 27 packaged worker checks remain deferred, including nine in this change. Two tests distinguish a closed format decline from the availability of an owned sequence plan.

## Integration

The [manifest](../.cache/publishcost/output.json) records SHA-256 `e197264644bd3decf076eab327b971a2724668e9baa9cbd084229dc11aa5531b`. The [nine-patch replay](../.cache/publishcost/outputstack.py) verified 26 normalized file hashes and syntax in stack-666856. The new files or edits are tools/_native_run.py, src/recompyler/_native_programs.py, src/recompyler/_stencil_ops.py and tests/test_closed_output_fields.py. The shared product is unchanged.

The launcher includes planner sources in its cache identity. Keep cache roots separate and rebuild each candidate with its own planner. Verify the dictionary regression first in both native modes, then worker reuse, blank lines, negative results, over-limit output and replay after earlier lines. Compare first and repeat whole-process time against the same parent plus stock, bundled Python and prior releases. Include arithmetic programs that already fit and near-limit plans that decline. Extra planning can cost more than a short program saves. No timing or packaged candidate execution is claimed.

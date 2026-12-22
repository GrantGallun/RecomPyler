# Runtime limits for native integer reductions

December 20, 2026. Private candidate on [decimal prefix reuse](NATIVE-DECIMAL-PREFIX-2026-12-20.md). TrainReach remains the verified release. Ordinary startup policy is unchanged.

## What changed

The previous reduction pass dropped an entire class of programs when the driver obtained its bounds from the command line. The native driver already knows how to validate arguments at each invocation. The reduction pass now retains the leading unaliased sys import and leaves proved integer reads in the final driver. A range starting at zero can reuse decimal prefixes for any integer stop. A negative stop gives an empty range.

The tree utility `argv_input` centralizes the syntax for sequence, integer and float reads. The driver checks the sys binding and interprets the returned conversion and position. The integer reduction retry admits only unshadowed `int(sys.argv[i])` at the output boundary with an exact integer index from 1 through 16. Reads inside helpers, aliases, module mutation, unproved attributes, boolean indices and other conversions remain outside this proof. The ordinary driver retains its original capabilities. There is no new wire format or runtime operation.

- [Before](../.cache/publishcost/argreduce/before.log) and [after](../.cache/publishcost/argreduce/verified.log) show three more plans on six constructed inputs. One scans to a dynamic exception boundary, one overflows on longer runs, and one uses reversed argument positions with factorial weights and a filter.
- The [argument comparison](../.cache/publishcost/argreduce/matrix.py) matched [154 classifications and 21 existing payloads](../.cache/publishcost/argreduce/stack-592476-matrix.log). [Archived private-parser replay](../.cache/publishcost/digitpanel-argreduce.log) preserved the previous 104 results including all three decimal changes.
- [116 focused passes and 20 skips](../.cache/publishcost/digitblock-stack-592476-tests.log) include original, scalar and optimized semantics, negative proofs and guard expectations. Tests requiring a matching launcher are still pending.

## What the released executable verified

The release freezes its planner. To check execution without rebuilding or mixing compiler identities, unparse the lowered tree to ordinary Python and let TrainReach plan that source itself. Require identical recipe lengths and SHA-256 digests for the candidate original and the release equivalent under the respective private parsers. The launcher creates every cache entry normally in a fresh private directory. No recipe crosses build identities.

| Inputs | Recipe comparison | Launcher result |
| --- | --- | --- |
| Seven small fixed controls | [Candidate](../.cache/publishcost/decimalcli/original.log) and [release](../.cache/publishcost/decimalcli/peer.log) | [Selected and skipped branches](../.cache/publishcost/decimalcli/smoke.log) and [bounds](../.cache/publishcost/decimalcli/boundaries.log) matched stock. Five reached native cold and repeat, then child, native and reused in an independent worker cache. Overflow and a selected error fell back. |
| Three full pinned programs | [Candidate](../.cache/publishcost/decimalcli/full-original.log) and [release](../.cache/publishcost/decimalcli/full-peer.log) | [All six launches](../.cache/publishcost/decimalcli/bare.log) matched saved stock output including the formatted label. The package reported native-cold and a copy of the executable alone reported native-run. |
| Three variable-bound reductions | [Candidate](../.cache/publishcost/argreduce/original.log) and [release](../.cache/publishcost/argreduce/peer.log) | [19 sequential worker responses](../.cache/publishcost/argreduce/recover.log) matched stock exit status, stdout and final exception messages. After a guard exit the next valid input reused the resident code. No saved recipe changed. |

The [cold failure check](../.cache/publishcost/argreduce/coldguard.log) started each variable-bound program on a failing input. Division by zero and missing arguments raised exactly once with empty stdout. Addition overflow returned the full Python integer. Each second failing invocation reported guard-fallback and preserved the saved bytes. A valid invocation then completed with the executable alone using that cache.

The failure checks used the launcher's private child mode with stats to suppress background training. The full pinned checks used public explicit native mode. The executable-only repeat still depends on prior publication. These checks establish runtime behavior for matching instructions. Planning cost on original source, original traceback locations, integrated worker behavior and end-to-end speed still require the candidate package. Treat isolated process times in the logs as diagnostic only.

## Reproduction and integration

Apply [argreduce.patch](../.cache/publishcost/argreduce.patch) after choice.patch. SHA-256 `d3a97bee8e591f9c90fd5e82f1874e1f2a9911ae9db576e2474b3b8cdadfc19e`. The [manifest](../.cache/publishcost/argreduce.json) covers the shared tree utility, reduction pass, planner and tests. The [replay](../.cache/publishcost/argreducestack.py) checked [24 patches and 42 final files](../.cache/publishcost/argreduce/replay.log) in stack-592476. Start with reviewed Whole 46 and the siteclear branch.

Recheck file claims before integration. First validate corrected dictionary indexing and the skipped launcher tests. Both [worker recovery](../.cache/publishcost/argreduce/recover.py) and [cold recovery](../.cache/publishcost/argreduce/coldguard.py) accept a path to a matching integrated executable as their sole argument to run original source. Without it, they use equivalent inputs with TrainReach. Recheck full programs and short filters against stock, bundled Python and prior releases, separating publication, repeat, worker residency and background drain.

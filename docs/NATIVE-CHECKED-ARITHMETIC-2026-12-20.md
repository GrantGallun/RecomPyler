# Shared power and remainder emission

December 20, 2026. Isolated experiment on [short.patch](NATIVE-SCALAR-ENTRY-2026-12-20.md). TrainReach remains the verified package.

## Change

The previous scalar entry path loaded the whole compiler for an integer power. Mixed float remainders entered the scalar builder and then retried through the full compiler. Both now share checked integer emission and floating-point operand conversion through `_stencil_ops`. The existing power-of-two division rule stays common. No native ABI change.

Only two exact integer arguments can select the checked power helper. Negative exponents and out-of-range results replay in Python. Mixed remainders use the standalone helper, which reads both doubles before storing the result, preserves the divisor's sign on zero and declines nonfinite operands or a zero divisor. The scalar region builder keeps both helpers disabled for partial hosted paths. The regular compiler retains its existing integer power support and float power specializations.

## Evidence

- [136 arithmetic variants](../.cache/publishcost/arith/variants.log) retained 134 plans and two declines, with identical payloads. The lightweight route covered 122, up from 118.
- A separate [104-source arithmetic probe](../.cache/publishcost/arith/exact.py) increased coverage from 57 to 58. The [new case](../.cache/publishcost/arith/delta.log) is integer `x %= y` with a float divisor. The straight-line builder gives the new float value a separate slot. This keeps any old integer binding distinct.
- Six existing recipes changed register allocation or removed copies. An [independent wire decoder](../.cache/publishcost/arith/flow.py) compared ordered operations, inputs, helper identities and result types. [All seven matched](../.cache/publishcost/arith/flow.log) the parent or the verified direct-expression equivalent. Two negated operands now share their slot with the result. The [launcher](../.cache/publishcost/stack-665956/tools/native_run.h) reads both operands first. Original-source runtime validation of these two aliases remains open.
- [23 serial process comparisons](../.cache/publishcost/arith/execution.json) used stock Python on the original augmented assignments and TrainReach on equivalent expressions with byte-identical recipes. Four fresh native runs, twelve native repeats and seven fallback runs matched, including five expected errors. The final valid request in each sequence resumed native execution. Cases included negative powers, overflow, invalid arguments, division by zero, signed zero and a value above the binary64 exact integer range.
- The [archived 104](../.cache/publishcost/arith/reach.log) retained all previous recipe digests and [380 audit events](../.cache/publishcost/arith/audit.log). [Twelve training recipes](../.cache/publishcost/arith/training.log) matched. [667 focused tests passed with 93 skips](../.cache/publishcost/arith-stack-665956-tests.log). [42 patched-runtime checks](../.cache/publishcost/arith/hosted.log) also passed, with overlap. Only the tests changed between the three [identical compiler snapshots](../.cache/publishcost/arith/identities.log).

## Costs

Six alternating pairs of [fresh planner imports](../.cache/publishcost/arith/fresh.log) gave median savings of 1.528 ms for the previous power fallback and 1.510 ms for mixed remainder. The compiler stayed unloaded for both. Four measured pairs in a separate [bundled process probe](../.cache/publishcost/arith/times.py) used the same 15-module inventory, one priming pair per case, a single idle-priority core and JIT off. Each process exited after planning. [Data](../.cache/publishcost/arith/times.json) and [summary](../.cache/publishcost/arith/times.log). Negative paired changes favor the candidate.

| Source | Parent process median ms | Candidate process median ms | Paired process change ms | Paired planning change ms |
| --- | ---: | ---: | ---: | ---: |
| Integer power | 35.472 | 32.691 | -1.711 | -1.724 |
| Float remainder | 35.738 | 39.269 | +2.246 | -1.930 |
| Branch control | 33.559 | 33.456 | -0.123 | +0.004 |
| Simple scalar | 30.645 | 30.690 | +0.043 | -0.127 |

Power and remainder planning improved in every pair. Each process comparison split two wins each. The float remainder process median regressed. No whole-application win is established.

## Integration

33. [arith.patch](../.cache/publishcost/arith.patch) SHA-256 `76ef1488141ee68b790cf8c36ae465f931d9fa57ffb2235f9c3eb684f39a35a1` follows short.patch. [Manifest](../.cache/publishcost/arith.json), [isolated replay](../.cache/publishcost/arithstack.py) and [56 paths verified](../.cache/publishcost/arith/replay.log) in stack-665956.

Callguard retains integration. Recheck shared claims and hashes first. Keep Whole 46 paired with review.patch and use siteclear only. Verify dictionary indices first after gaming limits lift. Pass the integrated executable as the second argument after `stack-665956` to [execute.py](../.cache/publishcost/arith/execute.py) to switch to original sources and add negated operands. Run the portable worker tests, serial release gates, cold and repeat comparisons against stock, bundled and prior releases, and late promotion checks before advancing the baseline.

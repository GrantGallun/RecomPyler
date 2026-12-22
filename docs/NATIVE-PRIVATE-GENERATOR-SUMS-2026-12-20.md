# Immediate generator sums and checked wide totals

December 20, 2026. Two isolated candidates follow [runtime reduction inputs](NATIVE-REDUCTION-INPUTS-2026-12-20.md). TrainReach remains the verified release. The new paths are for explicit native execution. Ordinary cold startup, background training and late promotion retain their existing policies.

## Private consumption

All six long generator programs from the [training study](NATIVE-TRAINING-ENTRIES-2026-12-20.md) were missing explicit native plans. The previous pass could expose a simple stream by substituting constants or stable caller parameters. Repeating a command-line conversion this way could duplicate, delay or discard a failing argument read.

Keep the producer's own function call and argument binding. Replace each standalone yield with an addition at that point. Start at zero and return the accumulator on fallthrough or a bare return. Preserve filters, local assignments, repeated yields, continue and break. Share recognition of returned generator expressions and delegated generators with named stream lowering. Route their terms through the existing private-target reduction logic.

Every reference to a transformed function must be the direct callee inside a single-argument builtin sum. Keep the existing checks for shadowing, imports, integer operations and original scope errors. Reject aliases, partial consumption, observable suspension, value-bearing returns from yield functions and cleanup. Resolve all consumers before cloning an outer generator. The [first attempt](../.cache/publishcost/consume/nested-old.log) left an extra sum around an integer and declined the plan. The corrected nested regression returns 56.

- [Five of twelve](../.cache/publishcost/consume/parent.log) became [eleven of twelve](../.cache/publishcost/consume/verified.log) planned. All five old plans are byte-identical. The remaining mapping example uses a dictionary construction and a separate repeated driver.
- [Twelve independent sources](../.cache/publishcost/consume/independent.py) matched Python across ten argument combinations each. All [twelve](../.cache/publishcost/consume/independent.log) planned. This included an unused parameter whose conversion must still fail.
- The [private candidate parser](../.cache/publishcost/consume/stack-663652-private.log) and [released parser](../.cache/publishcost/consume/release-private.log) matched recipe digests on 18 original and equivalent lowered programs. TrainReach planned the equivalent source itself in a new cache. [62 sequential responses](../.cache/publishcost/consume/check.log) matched stock. Four dense inputs ran on resident code. Two exceeded the signed accumulator and fell back. Subsequent small inputs reused their saved code.

## Output-only totals

The two larger answers were 3889657043867699370000 and −7777622378806129540834. The terms still fit a signed word. Share the zero-seed, private-update and sole-return proof with tuple hash summation. Keep the hash path's original single-update restriction. Try a wider variant for a directly printed fused stream with a runtime argument and no other uses. Keep the existing scalar planning fallback.

Use the existing base of one billion. Evaluate each term once. If the low word and the term both have magnitudes below 2⁶², their sum fits a signed 64-bit word. Otherwise split both by floor division and remainder, add their quotients to the high word and keep the sum of the remainders in the low word. Normalize once more at output. Checked operations retain fallback on a term, absolute value or high-word failure. An intermediate tuple must never escape to user code.

The [final candidate](../.cache/publishcost/sumwidth/stack-665364-private.log) uses the existing wide integer output tag. A released executable cannot take this internal output marker from source. Instead [verify](../.cache/publishcost/sumwidth/verify.py) that the equivalent pair-output program has identical arithmetic instructions, input slots and arrays through the result. Its only extra operations are [two verified output moves](../.cache/publishcost/sumwidth/release-private.log) before tuple formatting. Recombine the pair in the harness and compare the complete output digest with saved stock runs.

All six dense [pair controls](../.cache/publishcost/sumwidth/check.log) completed on resident code with both accumulation strategies. [Twenty additional requests](../.cache/publishcost/sumwidth/edge.log) covered signed boundaries, cancellation, zero iterations, an out-of-word term and reuse after fallback. The [arithmetic comparison](../.cache/publishcost/sumwidth/edge.py) checks both output moves on these controls too. This proves the arithmetic and recovery on equivalent programs. The integrated build must still verify publication under the original source and final wide decimal formatting.

## Cost and selection

The first guarded noresume request measured 17.706 ms. [Six alternating repeat checks](../.cache/publishcost/sumwidth/repeat.log) did not reproduce that delay. Times below are median resident request milliseconds under gaming limits, with no cold launch included.

| Dense input | Single word | Split every term | Guard the split |
| --- | ---: | ---: | ---: |
| noresume | fell back | 1.599 | 1.142 |
| filter | 1.197 | 2.553 | 1.450 |

Guarding reduced time relative to splitting unconditionally. The filter still paid about 0.25 ms over the scalar control. Its pair output also costs extra moves and formatting. Larger recipes add cold work. Prefer the guarded variant for further testing. Assess a cheap bound on the whole reduction or a lower-cost carry operation before making a default selection. No whole-process speedup claim follows from these timings.

## Replay and gates

25. [consume.patch](../.cache/publishcost/consume.patch) SHA-256 `6cfcb88f7c5de250b4ed7238b9654460eefd7f996a3ad3d7b9ecc56acf52b8bc`. [Manifest](../.cache/publishcost/consume.json), [replay](../.cache/publishcost/consumestack.py), [306 passed and 29 skipped](../.cache/publishcost/consume-stack-663652-tests.log).
26. [sumwidth.patch](../.cache/publishcost/sumwidth.patch) SHA-256 `f41acecba939b64e23c9e59c597b5237c915885e400ed52410d5cb3d190259c2`. [Manifest](../.cache/publishcost/sumwidth.json), [replay](../.cache/publishcost/sumwidthstack.py), [47 files checked](../.cache/publishcost/sumwidth/replay.log) in stack-665364. [368 focused passes, 30 skips and 443 deselections](../.cache/publishcost/sumwidth-stack-665364-tests.log). Only the relevant additional launcher tests were selected. [104 archived recipes](../.cache/publishcost/digitpanel-sumwidth.log) retained the preceding results.

Recheck the handoff and hashes before applying anything to the shared checkout. Keep the reviewed Whole 46 correction and the siteclear branch. After resource limits lift, validate dictionary indexing first. Pass the matching integrated executable to [the stream check](../.cache/publishcost/consume/check.py) and [the boundary check](../.cache/publishcost/sumwidth/checkedge.py) for original-source verification. Require all six dense cases to remain resident. Run the skipped checks, full serial audits and separate cold, repeat, worker and ordinary-process comparisons before promotion.

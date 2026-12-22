# Decimal prefix reuse and conditional reductions

December 20, 2026. Isolated candidates for explicit native execution. TrainReach remains the verified release. The shared compiler and launcher have not changed.

## What the profiles show

The [training snapshot comparison](../.cache/publishcost/digitprobe-parent.log) covered eight pinned programs from [Join51](NATIVE-INTEGER-REDUCTIONS-2026-12-20.md). All eight already have whole-program recipes. Three saved profiles fail the worker's training-input check. They repeatedly compute decimal weights in separate generators. Changing admission alone would supply no new way to execute that work. The [ordinary path](NATIVE-TRAINING-ENTRIES-2026-12-20.md) keeps its startup and eligibility contract.

## Shared lowering

For a closed integer reduction over one proven nonnegative unit-stride range, reuse the contribution of the digits above the units place. Precompute the ten weights from a literal exponent from 0 through 18 or a proven read-only power or factorial table. Recompute the prefix on the first value and whenever the units digit wraps. A partial first block can begin at any digit. Zero contributes exactly one weight even when that weight is nonzero. Advance the counter on every iteration, including filtered values. Only the proven pure helper is eligible for this reuse.

The original binding checks and original-scope compilation still apply. Fresh names keep the generator target private. A missed proof or a declined alternative retains the scalar route where available. Arithmetic still uses the existing checked operations. No opcode or helper ID was added.

For a conditional expression at the root of the term being summed, evaluate the condition after the filters, then accumulate only its selected arm. This works for general reductions. Nested choices inside other operations retain their existing restrictions.

## Evidence and limits

The [hosted probe](../.cache/publishcost/digitfull.py) used bundled CPython 3.14.4 with JIT off and the existing stencil adapter. Each [observation](../.cache/publishcost/digitfull.log) is one fresh probe process per version per source, with version order alternating across sources. The call column averages two native executions. Process time includes imports, planning, installation, both calls and exit. The parent was stack-667952 and the candidate was stack-668604.

| Source | Recipe bytes | Native call ms | Probe process ms | Stock output |
| --- | ---: | ---: | ---: | --- |
| n030 | 940 → 1868 | 80.59 → 3.74 | 297.70 → 128.03 | 443839 |
| a0301 | 1644 → 1868 | 34.45 → 3.96 | 289.79 → 117.90 | 443839 |
| a0341 | 1632 → 1856 | 121.86 → 10.79 | 358.03 → 155.34 | solution() = 40730 |

All three matched saved stock output for the same source hashes. The [adapter harness](../.cache/publishcost/digitnative.py) returned the scalar directly for the first two. For a0341 it returned the recorded integer slot and rendered the label in Python. These measurements isolate computation. Larger recipes may cost more on short runs. Packaged cold and repeat performance, output handling, cache residency and ordinary execution remain unmeasured for this candidate.

- [Final private parser replay](../.cache/publishcost/digitpanel-final.log) preserved 24 reviewed recipes and 77 of 80 other archived plans byte for byte. The three changed recipes matched [the measured candidate](../.cache/publishcost/digitprobe-replayed.log) after the conditional change.
- [95 tests passed and 19 skipped](../.cache/publishcost/digitblock-stack-666720-tests.log) with no test launcher. The [earlier pass](../.cache/publishcost/digitblock-stack-668604-tests.log) had 89 passes and the same skips.
- [32 independent inputs](../.cache/publishcost/digitvariants.py) matched original, scalar and prefix execution. Hosted completions went from [26](../.cache/publishcost/digitvariants-replayed.log) to [32](../.cache/publishcost/digitvariants-final.log). [Ten further inputs](../.cache/publishcost/digithold-final.log) included empty ranges, decimal boundaries and overflow. Nine completed twice. The oversized result exited twice with zero completed hits.
- All four conditional controls without digit helpers already planned. [Three matched Python twice](../.cache/publishcost/choicehost-final.log). The selected division by zero produced two guard exits and zero hits. Equivalent controls with a digit helper went from [zero plans](../.cache/publishcost/choicescore-stack-668604.log) to [four](../.cache/publishcost/choicescore-stack-666720.log) with the same completion and guard behavior. The Python reference raised ZeroDivisionError. Actual launcher replay of the exception remains to be checked.

## Integration order

Start with the preferred [siteclear stack](NATIVE-GENERATOR-SITE-COUNTS-2026-12-20.md), including the review correction for Whole 46. Keep sitecount separate.

22. [digitblock.patch](../.cache/publishcost/digitblock.patch) SHA-256 `4896db3f2770de7f89ddb6db66261b29be655534a761f93807da9e49f3e4ea64`. [Manifest](../.cache/publishcost/digitblock.json) and [replay](../.cache/publishcost/digitblockstack.py).
23. [choice.patch](../.cache/publishcost/choice.patch) SHA-256 `f2c989de6face068f0bd71e9708c8969185de3e87baf3a93279fdebdcc9518a2`. [Manifest](../.cache/publishcost/choice.json) and [replay](../.cache/publishcost/choicestack.py). Final stack-666720 checked 23 patches, 42 file hashes and Python syntax.

Recheck handoff claims and source hashes before integrating. When resources permit, verify corrected dictionary indexing first. Exercise the skipped worker cases and guarded replay with fresh and populated caches. Compare stock, bundled Python, TrainReach and the integrated build in serial, including small filtered ranges where setup may dominate. Keep ordinary launch, explicit native execution and background drain separate.

[Launcher follow-up and runtime limits](NATIVE-REDUCTION-INPUTS-2026-12-20.md) checked equivalent instruction streams on the released executable. Full formatted output, guarded replay and recovery passed. The integrated package still needs original-source checks.

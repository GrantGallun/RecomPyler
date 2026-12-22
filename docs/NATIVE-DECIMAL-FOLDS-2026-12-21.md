# Ordered decimal folds over signed integer ranges

December 21, 2026 · Windows x64 · Fold54b from [Decimal53](NATIVE-DECIMAL-2026-12-21.md)

## Mechanism

The [previous varying-term example](../.cache/decimal53/varying.py) used its generator index. Decimal53 could only move an entire closed producer before a sum. The [new compiler](../src/recompyler/_native_decimal.py) lowers explicit updates and index-dependent sums to the same counted loop. It uses the [frame emitter](../src/recompyler/_stencil_frames.py) for checked integer operations. [Counter lowering](../src/recompyler/_native_counts.py) and the decimal compiler share [literal range validation](../src/recompyler/_native_tree.py) and retain their different operand limits. Each caller proves that the name still denotes the builtin.

The compiler distinguishes integer arithmetic from decimal arithmetic through nested expressions and calls. An integer quotient using // or a remainder uses the existing checked integer instructions. Integer true division, which produces a float, declines. A decimal operand triggers exact conversion of the other integer operand before applying the selected context. Closed helpers take fixed positional integer arguments. The compiler evaluates each argument in its caller's scope. A helper cannot read a generator variable by accident.

For positive-length ranges with either stride direction, the loop checks the last element before advancing. This avoids an overflow after the last representable index. The upper bound remains 500,000 terms per fold. Before moving work out of the loop the compiler marks the index, incoming state, reduction result and repeatedly written slots as varying. It propagates those dependencies through straight-line instructions. Only independent arithmetic and conversions move. Repeated uses of a single integer slot can share its conversion within that iteration. Context flags cannot be observed, output remains buffered, and a guard failure restarts the original source in Python.

[Emitted operations](../.cache/fold54b/operations.json) show that the weighted sum converts its index once per term, even though it reads it twice. It computes the fixed quotient before entering the loop. The reduction still rounds every addition. The planner counts invariant helper calls once and repeated calls for every term against the existing million-operation request limit. For the original varying expression, [333,332 terms](../.cache/fold54b/operations.log) require 999,998 calls. One more term would need 1,000,001 and declines. These are counts from emitted rows. Dynamic while loops outside the counted body still rely on the runtime limit.

## Evidence

[Decimal53](../.cache/fold54/before.log) declined all 20 initial execution or replay tests. The [first candidate](../.cache/fold54/focused.log) failed four cases that set precision before defining a helper. The follow-up processes inert declarations in source order. A call before definition still declines. All [171 focused tests](../.cache/fold54b/focused.log) passed, including [new coverage](../tests/test_native_decimal_folds.py) for endpoint overflow, signed strides, parallel assignment, guarded exceptions, late integer overflow and subsequent worker recovery.

The [independent generator](../.cache/fold54b/cases.py) produced 148 variants covering eight rounding modes, precision from 1 to 256, signed floor and remainder, state updates, function arguments, multiple contexts and the high operation count. Each [matched stock](../.cache/fold54b/matrix.json) in a fresh cache and on repeat with a copied launcher separated from the runtime.

## Whole-process results

The [driver](../.cache/fold54b/timing.py) ran [ten programs](../.cache/fold54b/benchmarks.py) in eight rotated orders including reversals. Every configuration received an empty cache for a fresh and a repeat launch. The [640 timed process launches](../.cache/fold54b/timing.json) compare stock and bundled Python with the native CLI option on two portable releases. Each entry below gives fresh / repeat foreground medians in ms.

| Program | Stock | Bundled | Decimal53 | Fold54b |
| --- | ---: | ---: | ---: | ---: |
| Reciprocals | 60.80 / 59.56 | 60.89 / 56.63 | 63.76 / 60.01 | 35.97 / 20.28 |
| Weighted terms | 106.39 / 111.30 | 112.00 / 112.89 | 120.89 / 118.36 | 46.63 / 30.57 |
| Helper and descending range | 75.87 / 77.62 | 73.62 / 73.71 | 85.43 / 76.23 | 40.52 / 26.12 |
| Explicit accumulator | 64.72 / 59.25 | 60.60 / 64.75 | 70.74 / 60.62 | 35.43 / 20.12 |
| Original varying terms | 22.36 / 21.60 | 17.78 / 18.52 | 24.04 / 21.77 | 21.98 / 6.14 |
| Five terms | 22.28 / 21.76 | 19.75 / 19.38 | 23.43 / 20.78 | 23.17 / 5.94 |
| Filtered terms | 21.33 / 21.11 | 17.82 / 17.07 | 24.47 / 20.44 | 24.05 / 20.44 |
| Integer control | 18.86 / 18.65 | 16.78 / 16.92 | 21.52 / 4.68 | 20.72 / 4.83 |
| Invariant quotient | 49.81 / 49.95 | 49.09 / 47.84 | 25.22 / 9.13 | 23.64 / 9.36 |
| Pinned decimal program | 107.12 / 110.94 | 107.42 / 105.54 | 21.79 / 6.15 | 23.15 / 6.10 |

For the first four programs, geometric means of per-program medians fell from 82.61 to 39.39 ms fresh and 75.69 to 23.89 ms repeat. Both phases [won 32/32 pairs](../.cache/fold54b/summary.log). The two launches including process-tree completion improved 3.80×. The old helper and accumulator runs had about 192 and 198 ms of [extra drain](../.cache/fold54b/verify.log) after fresh launches, so the foreground improvement is smaller.

Bundled Python won fresh on both small inputs. The last four controls were essentially even through drain. The pinned decimal program took 1.36 ms longer fresh in this comparison. The [worker measurements](../.cache/fold54b/timing.log) used four workers per program and release with five requests each. All six newly supported inputs changed from child on every request to child, native, then three reused requests. For the original varying example, steady requests fell from 30.56 to 0.73 ms. Filtered terms remained child-only.

## Release and integration

[Archive](../.cache/fold54b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `98ff03727aa1c269a134e4a2611eef77b4f73f460371b3a857f88721731e5146`. [Build and smoke checks](../.cache/fold54b/build.log) completed on the PGO Windows runtime. The [source manifest](../.cache/fold54b/source-state.json) identifies 297 packaged sources and seven launcher inputs. The [archive check](../.cache/fold54b/verify.log) matched all 2,285 files. The [serial comparison](../.cache/fold54b/audit.log) against Decimal53 on parity-1215 matched 477 outputs, 168 function records and 114 checks. All [37 opcode cases](../.cache/fold54b/opcodes.json) retained reuse. The [worker routes](../.cache/fold54b/all_apps.json) were unchanged at 152 of 159 resident.

The [stage suite](../.cache/fold54b/stage.log) passed 1,043 selected tests. The [integrator](../.cache/fold54b/integrate.py) preserved [previous source files](../.cache/fold54b/previous.zip) and applied only the [checked patch](../.cache/fold54b/fold.patch) SHA-256 `ff634b2175a3446ee7aeba539bf18f49be96de67701ca3292211ed80a3e165e2`. [All 304 release inputs and the test](../.cache/fold54b/applied.log) matched the isolated stage. These source-only planning changes required no launcher runtime or shared adapter edits.

The [integrated checkout](../.cache/fold54b/shared.log) passed the same 1,043 tests. The [post-integration driver](../.cache/fold54b/post.py) checked source hashes, planning and CLI output before [320 more timed processes](../.cache/fold54b/post.log). The four larger examples won all 16 paired comparisons in each phase. Their geometric means improved 2.05× fresh and 3.20× repeat against Decimal53. The earlier varying-term control fell from 23.20 to 19.84 ms fresh and 20.52 to 5.73 ms repeat. Bundled Python still started faster on the two small inputs.

The pinned decimal example took 0.58 ms longer fresh on that recheck. A [separate comparison](../.cache/fold54b/unchanged.log) alternated the two releases for 24 additional pairs per control. Fresh time on the pinned program moved from 23.47 to 22.94 ms with 12/24 wins in foreground cycles. Repeat moved from 6.13 to 6.34 ms. The initial slowdown was inconclusive. Serialized payload hashes differ. The [row comparison](../.cache/fold54b/slots.log) found consistent slot renumbering and identical operations, branch destinations, constants and output formats on the pinned program and three other previously supported cases.

## Remaining work

The new cases use the native option and worker. The default CLI still uses the hosted path. Generator filters, observed contexts, nested counted bodies and larger budgets remain open. For the seven remaining child routes, the [width measurements](../.cache/after53/widths.json) indicate that the integer iterator program needs exact arithmetic far beyond signed words. Measure the cost of using the bundled arithmetic provider for exact integer operations with checked precision, signed floor division and integer output. Keep any candidate independent of a particular recurrence, module spelling or expected output.

# Private integer streams and bounded wide arithmetic

December 21, 2026 · Windows x64 · Wide55b from [Fold54b](NATIVE-DECIMAL-FOLDS-2026-12-21.md)

## Motivation and semantics

The [width probe](../.cache/after53/widths.json) measured 58,913-bit products on the pinned iterator program. All 82,675 multiplications had at least one operand that fit a signed word. All 12,950 floor quotients fit four bits, even though 12,906 used two large operands. The [earlier Python operator comparison](../.cache/after54/provider.log) showed substantial costs for using high-precision Decimal objects with exact results. Neither these operand sizes nor the particular recurrence appears in the compiler's admission policy.

The [compiler](../src/recompyler/_native_wide_streams.py) handles closed positional calls, integer expressions, immutable tuples, count cursors, map and private single-yield loops observed through a bounded islice. It shares the [existing frame emitter](../src/recompyler/_stencil_frames.py), launcher validation, per-request execution context, private list append and buffered output. Arguments are evaluated in order. The iterator advances over skipped and trailing elements up to the stop, including operations that may raise. After taking the final requested element, the loop exits before resuming the generator. An ordinary sum retains wide intermediate values. Captured numeric values are copied before a persistent local is overwritten. The compiler rejects user callbacks, escaping generators and unproven import and binding patterns.

[Native helpers](../tools/native_wide.h) store sign and magnitude with up to 2,048 64-bit words per value and one spare carry word. Slots are allocated lazily and released on every exit. The authenticated image contains offsets and helper IDs, with no saved numeric values or pointers. Addition and subtraction handle signed operands. Multiplication requires one magnitude of at most one word. Floor division estimates a one-word magnitude from the normalized leading words, checks the product against the original dividend and corrects the quotient. A nonzero remainder with opposite signs increases the magnitude by one. Zero divisors, oversized operands or results, unsupported products, excess work, allocation failure and output outside the guarded representation all return to Python before publication.

The [direct arithmetic checks](../.cache/wide55/arithmetic.py) used the same native header in the first isolated build and Wide55b. [15,876 boundary cases and 32,056 randomized or capacity cases](../.cache/wide55/arithmetic.log) compared against Python results or the expected decline. All 800 sampled operand pairs agreed. Median batched helper time was 336 ns for floor division and 389 ns for nonzero multiplication. These microbenchmarks reuse input and result storage. They exclude application dispatch, process startup and per-request allocation.

## Validation

[Wide55 captured a mutable step incorrectly](../.cache/wide55/capture.log). The first isolated build is retained only for comparison. [Wide55b copies both arguments](../.cache/wide55b/capture.log) to count. Reassigning the original local leaves the constructed cursor unchanged. The [new tests](../tests/test_native_wide_streams.py) include that case, signed floor remainders, private state across requests, bounded planning work, skipped-element errors, and replay after crossing the operation and magnitude limits. All [83 focused tests](../.cache/wide55b/bounds.log) passed. [120 independent variants](../.cache/wide55b/matrix.json) matched stock in a fresh cache and with a standalone copy of the launcher for repeat.

The [serial audit](../.cache/wide55b/audit.log) compared Fold54b and Wide55b on parity-1215. It matched all 477 outputs, 168 function records and 114 checks. [Worker residency](../.cache/wide55b/all_apps.json) increased from 152 to 153 of 159. Only pidigits changed. All [37 opcode cases](../.cache/wide55b/opcodes.json) retained reuse. The [pinned script trace](../.cache/wide55b/native.log) recorded 95 emitted instructions, fresh native execution and cached native execution.

## Whole processes

[Ten programs](../.cache/wide55b/benchmarks.py) in eight rotated and reversed orders compared stock and bundled Python with each portable release using `run --native`. The [640 timed launches](../.cache/wide55b/timing.json) used independent caches per fresh and repeat pair. The first controls driver mistakenly named its decimal file decimal.py. Stock failed on that import before a sample was recorded. The [first nine complete groups](../.cache/wide55b/partial.json) were preserved. The [last group](../.cache/wide55b/remaining.json) used the identical bytes under prior_decimal.py. Each entry below is the median foreground time in ms for fresh / repeat.

| Program | Stock | Bundled | Fold54b | Wide55b |
| --- | ---: | ---: | ---: | ---: |
| Pinned integer iterator | 92.17 / 93.65 | 93.72 / 90.37 | 79.37 / 76.26 | 45.31 / 29.79 |
| Signed quotients | 133.23 / 132.78 | 136.00 / 130.92 | 137.61 / 134.76 | 60.28 / 43.91 |
| Coupled updates | 124.57 / 122.42 | 121.68 / 123.65 | 134.93 / 130.53 | 61.19 / 47.16 |
| Successive ratios | 150.91 / 151.69 | 149.62 / 151.08 | 155.99 / 150.38 | 66.49 / 50.12 |
| Increasing factors | 58.39 / 58.75 | 57.40 / 57.88 | 62.87 / 65.07 | 24.37 / 10.35 |
| 140,000 small terms | 21.63 / 20.93 | 19.98 / 18.97 | 24.92 / 21.92 | 26.19 / 22.80 |
| Fifteen items | 14.66 / 14.92 | 12.47 / 13.53 | 18.47 / 16.70 | 18.37 / 4.55 |
| Filtered stream | 14.89 / 13.92 | 13.93 / 14.17 | 18.75 / 15.62 | 19.16 / 16.66 |
| Integer control | 19.38 / 18.21 | 17.35 / 16.82 | 19.96 / 4.54 | 20.67 / 4.54 |
| Decimal control | 21.23 / 20.90 | 17.64 / 17.83 | 20.91 / 5.69 | 20.68 / 5.72 |

The [paired results](../.cache/wide55b/verify.log) show eight wins in both phases for the pinned program. Across the four independent wide-integer inputs, the [geometric means of per-program medians](../.cache/wide55b/summary.log) fell from 116.16 to 49.44 ms fresh and 114.54 to 32.20 ms repeat. All 32 pairs favored Wide55b in each phase. Two launches including background drain fell from 460.06 to 82.60 ms. Fold54b spent an additional 54 to 341 ms draining work after one of the launches on each of these four inputs. On the pinned program that extra delay followed the repeat and measured 297 ms. Those delays are excluded from the foreground results.

The [worker timings](../.cache/wide55b/partial.json) used four workers per build and program with five requests each. The pinned program improved from 92.45 to 62.90 ms on the first request including worker startup. Loading its image took 30.13 ms on request two. The median of the remaining three requests per worker, then across workers, fell from 82.19 to 27.02 ms. The pinned program, four independent wide cases and the fifteen-item list all moved from child-only to child, native and three reused requests.

Four controls showed a small cost overall. Their paired sequences rose from 32.27 to 33.05 ms. Filtered streams still decline. The 140,000-term sum also declined. The initial analysis expected this sum to reside. Checking the limit showed that the same bound of 65,536 selected items applies to sums and lists. The timing data were preserved and the expected route was corrected in the [analysis](../.cache/wide55b/summary.py). The tiny list saved repeat time but lost fresh to both Python executables.

## Integration

[Portable ZIP](../.cache/wide55b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `ed21a0b00dbdbe47154a334915b04888e3a15ce3bf8cc68ea377c84f9af0b0be`. The [build](../.cache/wide55b/build.log) includes 298 packaged sources and eight launcher inputs in the [source manifest](../.cache/wide55b/source-state.json). The archive check matched 2,287 extracted files. The executable grew by 35,328 bytes. The earlier two-word [sum helper](../src/recompyler/_native_wide.py) stays in place. An initial filename collision was caught in the staging directory before building.

The [isolated suite](../.cache/wide55b/stage.log) passed 1,192 checks. The [integration script](../.cache/wide55b/integrate.py) checked the baseline and [saved previous files](../.cache/wide55b/previous.zip) before applying [the patch](../.cache/wide55b/wide.patch) SHA-256 `66cf3972812030e09fee472de81bc692d9ca968e65e449af3b098a18e684c56a`. [All 306 release inputs](../.cache/wide55b/applied.log) and the new test matched the stage.

The [shared suite](../.cache/wide55b/shared.log) passed all 1,192 selected tests. The [integrated check](../.cache/wide55b/post.py) validated the accepted hashes, planning decisions and fresh and populated cache outputs. It added [320 timed launches](../.cache/wide55b/post.json) in four orders. On the four substantial independent cases the geometric mean of foreground medians fell from 119.69 to 49.24 ms fresh and 113.53 to 32.59 ms repeat, winning all 16 pairs in both phases. The [pinned program](../.cache/wide55b/post.log) fell from 84.22 to 45.88 ms fresh and 77.70 to 32.03 ms repeat. The four controls again cost slightly more overall, 33.17 to 34.17 ms for both launches including drain. Their repeat foreground geometric mean changed little at 10.00 versus 9.96 ms.

## Next boundary

A [separate count sweep](../.cache/wide55b/limit.py) varied only the number of terms in the same small integer sum. All [96 launches](../.cache/wide55b/limit.json) matched stock. Wide55b took 20.22 ms fresh and 6.05 ms repeat at 65,536 terms, then 23.62 and 19.54 ms at 65,537. The [worker trace](../.cache/wide55b/limit.log) changed from 2.01 ms steady native reuse to 27.92 ms steady child requests. Test a separate work budget for sums that never allocate a list and compare checked scalar induction against the wide helpers. Preserve fallback on overflow, skipped-element errors and nontermination. The six child-only programs are barnes_hut, deltablue, meteor, richards, scimark_fft and widgets. Ordinary launches still depend on Python. These measurements cover explicit native launches and the worker only.

A [second probe](../.cache/after55/step.py) selected every sixteenth term, keeping all three sums below the item cap. Counting the wide helper calls in the emitted instructions predicted a second boundary. For plain count, a linear map and a map with floor division, the [last native stops](../.cache/after55/step.json) were 639,998, 390,242 and 326,528. Adding one source term crossed the 2,000,000-call request budget in each case. All six programs matched stock on both launches and five worker requests. All three over-budget plans were saved before guard failure, then replayed on the second launch. These are individual route checks. The next implementation should account for all visited elements and the selected updates before caching fixed-cost loops. Keep the runtime budget for data-dependent work.

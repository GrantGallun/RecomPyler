# Exact integer sums in guarded reference scans

December 20, 2026 · Windows x64 · CPython 3.14 PGO

The [limbpair release](../.cache/limbpair/final/recompyler-0.2.0-win-amd64.zip) increased standalone worker residency from **143 to 144 of 159**. The new route is ref_fallback. This is one of the 16 programs that still used Python children after [framestate](NATIVE-CALLBACK-FRAME-2026-12-20.md). It passes both a missing value and an integer larger than a signed word into a sum. Its setup also constructs private mixed collections. Per-program repeat time fell from 21.34 to 5.52 ms. First launch took 28.09 ms against 25.78 ms previously and 20.37 ms for stock Python.

## Shared representation and limits

[Private reference analysis](../src/recompyler/_native_references.py) can distinguish an integer from its identity tag even when its value lies outside the small numeric domain. Integer literals and bounded constant powers supply exact payloads. Negative exponents and unbounded powers decline. The scan must prove that every active lane of an update is an integer. `None`, booleans, mutable values and unknown objects cannot become numeric just because the implementation assigned them tags.

For a single guarded additive update with a direct result, the planner keeps the original identity column and adds aligned quotient and remainder columns. A second stream can supply the mask. Each active iteration runs checked integer additions. The [existing period analysis](../src/recompyler/_native_reference_shapes.py) handles aligned repeated inputs and stops at the shorter zip source. A repeated delta is scaled before adding the initial value once. Other loop shapes retain their prior handling or use Python.

[Tuple hash sums](../src/recompyler/_native_hashes.py) and these scans share [the decimal word operations](../src/recompyler/_native_wide.py). Each term splits into a signed quotient and nonnegative remainder in base 1,000,000,000. The high and low totals remain checked signed 64-bit values. The terminal carry normalizes the remainder. The supported range is finite and intermediate overflow can trigger replay even if the final answer would fit.

The [planner](../tools/_native_run.py) and [stencil compiler](../src/recompyler/_stencil_compile.py) preserve every output slot. Tag 165 in the [launcher](../tools/native_run.h) describes a list of copies of one terminal numeric field. The wide renderer writes the first element once. A checked prefix copy handles additional elements, including moves from the inline buffer to the heap. The launcher validates the count, descriptor, scalar slots and full output size before exposing a line. Failure replays the script with no partial output.

## Validation

- The first [planner regression](../.cache/limbscan/before.log) reproduced the decline. The intermediate [limbscan release](../.cache/limbscan/first.log) missed five simpler inputs because the early candidate check required unrelated syntax. Limbpair allows guarded additions on lists or tuples to reach the same proof. All [nine focused launcher tests](../.cache/limbpair/wide.log) passed. Use limbpair for comparisons.
- The [build and smoke tests](../.cache/limbpair/build.log) and [archive and source checks](../.cache/limbpair/verified.log) passed. ZIP SHA-256 `ca55761633cef524b2bd21aca1535d458c4a2d5eb5877acbb73935b0407f5f0d`.
- The [source-only comparison](../.cache/limbpair/plans.log) added one plan and retained all 139 previous plans byte for byte. Four more programs use dependency-aware planning. The [serial release audit](../.cache/limbpair/audit.log) matched 477 outputs. [Worker routes](../.cache/limbpair/all_apps.json) gained one resident with zero losses. On the new input the first request used a child to plan, followed by native and reused requests. All [168 function records](../.cache/limbpair/parity/work.json) and 114 checks matched.
- [709 tests](../.cache/limbpair/extended.log) passed across nine test files, including [reference proofs](../tests/test_native_references.py) and [launcher replay](../tests/test_native_run.py). The [12 worker tests](../.cache/limbpair/worker-tests.log) include [interleaved outputs across the buffer limit](../tests/test_native_engine.py).
- The [independent generator](../.cache/limbpair/variants.py) checked [57 sources](../.cache/limbpair/variants.log) against stock Python on both releases with fresh and populated caches. All 52 supported variants completed natively on first use and with only the copied launcher on repeat. The previous release used Python for all 52. Five overflow and output-limit variants correctly used Python. The [interleaved worker check](../.cache/limbpair/worker.log) matched stock for 24 requests including 65,522-byte native and 65,552-byte child responses.

## Process times

The [process driver](../.cache/limbpair/measure.py) used explicit `run --native`, rotating and reversing order over six rounds, with a fresh cache for each release and round. All [216 timed launches](../.cache/limbpair/measure.json) matched stock. The table shows [foreground medians](../.cache/limbpair/measure.log) in milliseconds. The final row exercises the previous wide tuple hash path.

| Input | Stock | Bundled | Framestate fresh | New fresh | Framestate repeat | New repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ref_fallback | 20.37 | 19.25 | 25.78 | 28.09 | 21.34 | 5.52 |
| Short | 19.41 | 17.77 | 26.74 | 28.26 | 21.95 | 5.64 |
| Negative | 19.76 | 16.88 | 31.31 | 27.04 | 22.51 | 5.73 |
| Masked | 22.40 | 20.96 | 34.95 | 27.41 | 26.34 | 5.62 |
| Large output | 19.96 | 17.45 | 32.06 | 25.20 | 22.33 | 5.33 |
| Hash control | 118.46 | 127.27 | 28.37 | 27.67 | 5.20 | 5.17 |

Across the five scan inputs, foreground geometric mean speedups were 1.10× fresh and 4.10× repeat against framestate, 0.75× and 3.66× against stock, and 0.68× and 3.31× against bundled Python. Both Python baselines won every fresh scan. Total waits after 30 fresh scan exits fell from 6.37 s to 0.50 ms. These measurements apply to the selected scans in explicit native mode. No broader default-mode gain is inferred.

## Next work

Fifteen programs still use a Python child on all requests. Check general private pair counting and byte representations. The [hosted pair planner](../src/recompyler/ir/_pair_count.h) checks constructor, lookup and method behavior with live Python objects. A standalone replacement must also guard module resolution and exact output, including escaped bytes and order. For ordinary launches, pursue the [17 emitted bodies with no observed completions](../.cache/heatmap/unused.log) by examining work before each exit and preserving promotion on changed inputs.

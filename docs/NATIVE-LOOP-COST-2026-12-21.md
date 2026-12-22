# Loop82 · Which trained loops can complete native iterations?

December 21, 2026. [Windows x64 portable ZIP](../.cache/loop82b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `b7d19bf6fc3c173816e7f74483b2c6c61c401d1372b75a37db7a870f9dd73a26`. Reference [Scope81](NATIVE-CALL-COST-2026-12-21.md). The earlier .cache/loop82 build was a diagnostic. Use .cache/loop82b.

## Why some apparently large loops are expensive to compile

In ordinary execution the compiler can install a function at its start and again at jumps back to hot loops. The old per-loop check looked for local work in a single loop body. A function start could bypass that decision. An outer loop could appear independently productive because an empty inner iterator left a route directly back to the outer header. The route was possible, but training had also seen the inner loop iterate. Some of the apparent work was unreachable once code generation had discovered additional exits.

[Scope81 traces](../.cache/scope81/times/meteor/scope81/trace) recorded 16 exits in 16 starts of the search routine and 40 exits in 64 attempts at the outer loop. In an [eight-order exclusion experiment](../.cache/loop82/subsets.log) removing all three loop functions changed median process cycles from 377.66 to 377.78 million. Wall time rose from 81.57 to 84.96 ms. DeltaBlue measured 109.11 → 105.64 million cycles and 25.12 → 25.05 ms. The cost of compiling these routines was large relative to the uncertain payoff on repeats.

## Shared cost decision

For an automatic cached start, the [typed compiler](../src/recompyler/ir/typed.py) records the last observed jump back to each hot header. For an entry at a backedge this additional screen only applies when another reachable hot header lies within that loop. Two consecutive loops alone cannot trigger it. The first prototype considered all hot headers in a function together. That version was rejected during review.

The existing region traversal can follow just the next-item path at observed iterators while estimating cost. It stops at generic operations or forced interpreter exits. A reachable local backedge, an adequately large prefix (48 operations), or supported unboxed integer or floating-point arithmetic in the region preserves eligibility. The arithmetic check is shared with the short-loop decision. With a short prefix and a boundary, the compiler skips the entry. This is an estimate. A different mix of empty iterators or a different path through a callback can change profitability.

Shared and individual object emission consult the same decision, cached per plan, entry, event and number of forced exits. A new forced exit during lowering changes the key before another emission attempt. The analysis does not remove program paths from generated code. Explicit compilation and unobserved loops keep the previous rules. The [new tests](../tests/test_ir_loop_cost.py) cover observed exhaustion, optional bypass, independent later loops, integer and float work after callbacks, the prefix length boundary and retries.

## Training and independent controls

The [original](../.cache/loop82/parent.log) and [revised](../.cache/loop82b/stage-probe.log) snapshot replays used the same bundled Python and nine saved jobs. DeltaBlue’s emission took 2,054 → 1,229 ms. Object size fell from 369,856 to 209,288 bytes. Meteor took 986 → 208 ms and fell from 148,248 to 24,520 bytes. Barnes–Hut and FFT retained all entries and the same object totals. Widgets still produced no published module. Its discarded emission attempts disappeared.

[Ten independent programs](../.cache/loop82b/families.log) ran in two opposite orders with fresh caches, repeated and changed inputs. Each sequence included eight launches. Total elapsed including drain across 20 sequences was 12.908 → 11.771 s for the compiler releases, 3.624 s on stock and 3.469 s on bundled Python. The nested descriptor loop fell from 692 to 443 ms per sequence and the comparison loop from 699 to 467 ms. The comparison loop’s changed-input repeat rose from 32.46 to 33.15 ms. The other eight retained their entry records, including optional callbacks, numeric reductions and a separate arithmetic loop following a descriptor loop.

[Eight single-loop cases](../.cache/loop82b/loops.log) retained their counters. [Six mixed callers and eleven lifetime cases](../.cache/loop82b/inspect_runs.log) preserved 24,000 completions per caller and the stock results for observer edits, errors and destruction order. [Mutation and late promotion](../.cache/loop82b/semantics.log) and [aliasing controls](../.cache/loop82b/variants.log) also passed.

## Ordinary launches

[Sixteen programs](../.cache/loop82b/times.json) ran from separate fresh caches followed by eight changed-argument repeats. The measurements below sum seconds. Timings exclude statistics collection. Drain measures the time waiting for compiler work after each foreground process exited.

| Implementation | First foreground | Repeat foreground | All drain | Combined |
| --- | ---: | ---: | ---: | ---: |
| Stock | 0.624 | 4.877 | 0.005 | 5.505 |
| Bundled | 0.585 | 4.668 | 0.005 | 5.258 |
| Scope81 | 0.655 | 4.469 | 10.119 | 15.243 |
| Loop82 | 0.646 | 4.436 | 8.371 | 13.453 |

The number of installed entries dropped from 79 to 69. Meteor lost four. DeltaBlue lost five starts and one outer loop. Three remaining DeltaBlue counters changed. In particular, the inner re-entry took 48 attempts with 11 exits, previously 25 with none. Compiled callers can bypass other entries. Success counts on their own cannot measure payoff. The [record comparison](../.cache/loop82b/report.log) checks these changes separately.

After integration, [44 paired sequences](../.cache/loop82b/post.json) used eleven programs and four alternating orders. Each private cache saw one fresh process and three repeats with changed arguments. Separate statistics probes verified entry selection and all outputs matched stock. Elapsed time fell 16.86%, from 42.086 to 34.991 s. Foreground changed from 1.838 to 1.799 s fresh and 4.878 to 4.850 s on repeats. The remaining 35.370 → 28.342 s was background drain across all launches.

| Median ms | First foreground | First drain | Repeat foreground | Four launches including drain |
| --- | ---: | ---: | ---: | ---: |
| DeltaBlue | 39.65 → 40.00 | 0.03 → 0.03 | 30.18 → 29.61 | 2,466 → 1,618 |
| Meteor | 97.58 → 92.64 | 1,232 → 450 | 84.57 → 84.27 | 1,589 → 794 |
| FFT | 41.05 → 39.62 | 874 → 868 | 29.41 → 29.70 | 1,005 → 998 |
| Late loop | 16.92 → 16.39 | 0.03 → 0.03 | 41.35 → 41.50 | 493 → 495 |

DeltaBlue’s compilation ran on a changed input. The [four pairs per program](../.cache/loop82b/paired.log) saved 846–880 ms each on DeltaBlue and 769–816 ms each on Meteor. Excluding those two, elapsed was 25.820 → 25.335 s. One simulation pair accounts for 346 ms of that difference. The other three pairs of that simulation ran about 16 ms longer in total. This does not establish a general runtime speedup outside the affected loops.

[Unchanged inputs](../.cache/loop82b/stable.log) kept the promotion schedule across four orders. Three programs trained on launch 18 and the independent scalar helper trained immediately. Across sixteen sequences, time through launch nine was 7.742 → 7.762 s. Through launch twenty it fell from 31.807 to 28.243 s, against stock’s 10.781 s and bundled Python’s 10.152 s. DeltaBlue’s median through launch twenty fell from 2,939 to 2,041 ms. Its repeat median after promotion remained 27.70 ms versus 22.91 ms on launches 2–4. The scalar control’s median total increased from 1,405 to 1,422 ms.

## Explicit native execution and verification

The [serial audit](../.cache/loop82b/audit.log) retained all 159 worker histories, 477 output matches, 168 previous function records and 114 checks. The first worker request still uses a child. [Explicit runs](../.cache/loop82b/routes.json) confirmed 159 fresh native completions with the full package and 159 cached completions with the executable alone. Fresh planning and ordinary execution still use Python. [All 37 opcode cases](../.cache/loop82b/opcodes.json) retained reuse and [plan decisions and hashes](../.cache/loop82b/payloads.json) matched Scope81. The [280 independent variants](../.cache/loop82b/positive.log), [six dependency checks](../.cache/loop82b/shadow.log) and [independent search results](../.cache/loop82b/oracle.log) passed.

An [initial four-order comparison](../.cache/loop82b/explicit.log) showed longer combined explicit timings on three of four programs. The [twelve-order follow-up](../.cache/loop82b/confirm.log) did not reproduce those large differences. DeltaBlue measured 52.70 → 52.46 ms fresh and 7.31 → 7.58 ms repeat. Its median foreground cycles were 226.07 → 226.43 and 26.83 → 27.16 million respectively. Simulation repeats were 7.04 → 7.33 ms. The tiny case and Meteor were slightly faster on repeats. DeltaBlue and the tiny case still lost to stock through two launches. The ordinary compiler change makes no claim of improving explicit execution.

In both source trees, 119 backend, 85 selected typed, 84 admission, 31 training and 1,372 launcher tests passed. The [historical rerun](../.cache/loop82b/historical.log) still had the same eleven failures, covering cold recovery, monitoring, mixed results, loop lifetime, literal layout and exception handling. The full repository is not green.

## Remaining opportunity

Barnes–Hut still spent about 2.12 s draining on the nine-launch sequence. Its [saved training replay](../.cache/loop82b/stage-probe/cost.json) includes two large emissions for initial construction and two for energy calculation. It ran in 33.54 ms on launches 2–4 and 38.71 ms on 19–20. The [earlier exclusion trial](../.cache/loop82/subsets.log) also favored the existing layout over installing all entries. Isolate how much compilation goes to code already covered by that layout. Compare the actual specialization and fallback paths, including independently useful helpers, before admitting or dropping a second implementation. Test later inputs that miss the first layout. Keep FFT, a local arithmetic peer and a long scalar loop as positive controls. Avoid extending the delay to hide the cost.

# Shared frame writes and reloads at Python callbacks

December 20, 2026 · Windows x64 · CPython 3.14 PGO

## Attribution

The [seqkeep audit](NATIVE-NUMERIC-ITERATION-2026-12-20.md) identified four external programs with long waits after foreground exit. The [spanmove panel](NATIVE-SLICE-EXCHANGE-2026-12-20.md) identified three costly Python fallbacks. The [capture](../.cache/heatmap/capture.py) runs all seven in ordinary mode, collects the private feedback before worker cleanup and records a separate repeat launch with entry statistics. Each output matched stock. The [comparison](../.cache/heatmap/report.py) keys a location by function, source line, event and jump or resume offset. Function starts can follow closure setup and use one logical entry per function.

| Input | Locations requested | Loaded entries | Entries with completions | Completions | Deoptimizations | Retired |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tree | 9 | 7 | 7 | 104,525 | 72 | 3 |
| psro | 4 | 2 | 2 | 37 | 3 | 0 |
| _cpp_embed_headers | 8 | 3 | 1 | 17 | 32 | 2 |
| yaml | 6 | 2 | 2 | 203 | 40 | 1 |
| deltablue | 75 | 34 | 22 | 17,613 | 515 | 27 |
| barnes_hut | 20 | 12 | 10 | 23,390 | 85 | 4 |
| meteor | 26 | 6 | 2 | 25 | 113 | 5 |

[All seven comparisons](../.cache/heatmap/report.log) matched across [seqkeep](../.cache/heatmap/capture.log) and [framestate](../.cache/heatmap/candidate.log). The 148 requested locations include ones filtered before emission. The 66 reported entries include 46 with at least one completion. A retirement can follow earlier completions. Counts are attempts minus deoptimizations for typed entries only. Separate layout completions and standalone worker residency are excluded.

## Implementation

The [typed emitter](../src/recompyler/ir/typed.py) uses the existing module-private helper builder for both directions of callback synchronization. Both helpers use the same ordering of the two masks and the flattened local values. Publication uses the normal materializer. Reload checks the complete live frame before ownership transfer. An unsuccessful check leaves the caller's dirty and ownership flags clear so that exiting to Python preserves the callback's edits. The operand stack, iterator positions, instruction pointer and observer checks stay at each site. The initial function entry and final fallback tail still use their original lowering.

Only the main frame with slots in the 64-bit masks and up to 64 flattened fields uses the private calling convention. This is a code generation bound. Wider frames retain inline checks. Single-use helpers allow LLVM inlining. No runtime ABI, training policy or specialization guard changed.

The [prototype replays](../.cache/heatmap/replay.py) compiled the same seven sets of observations. Cumulative time in the entry emitter fell from [19.27 s](../.cache/heatmap/before.log) to [15.90 s](../.cache/heatmap/packet.log) with shared reloads. Sharing individual [object writes](../.cache/heatmap/owned.log) as well measured 14.82 s. Sharing [the full publication operation](../.cache/heatmap/bulk.log) with reloads measured 13.84 s. These were exploratory single runs on a machine with variable background load. Release measurements follow separately.

## Release verification

The [portable archive](../.cache/framestate/final/recompyler-0.2.0-win-amd64.zip) passed the [build and isolated smoke checks](../.cache/framestate/build.log). [Source comparison and ZIP validation](../.cache/framestate/verified.log) gave SHA-256 `9c5fae6b483d73503586980a648734f93cc2297c2c2c6c563079713a3dc03339`. The [typed suite](../.cache/framestate/tier.log) passed all [115 collected tests](../.cache/framestate/cases.log) in five sequential groups. [Regression tests](../tests/test_typed_tier.py) inspect the two helper bodies and repeated calls, and check live object replacement, large integer and float changes in both narrow and wide frames.

The [integrated replay](../.cache/heatmap/integrated/cost.json) produced the same 63 successful lowerings in 65 trials as the [baseline](../.cache/heatmap/before/cost.json). Several backedges can use a common lowering. Thirty lowerings used at least one helper more than once. Before LLVM optimization there were 430 publication calls in 34 lowerings and 190 reload calls in 28. Across the replay the measured LLVM input shrank from 16,564,317 to 13,740,963 characters, emitted objects from 1,625,280 to 1,495,536 bytes and cumulative entry emission time from 19.27 to 13.90 s. Counts exclude backend work avoided by object reuse.

[Sixteen direct comparisons](../.cache/framestate/direct.log) against stock used both new helpers, including callback changes to local types, deleted values, large integers, bytes, Unicode and exceptions. [Sixteen fresh and prepared runs](../.cache/framestate/callbacks.log) matched stock with automatic selection. Automatic training selected the observer on those inputs. The [direct driver](../.cache/framestate/direct.py) separately required compilation of the caller.

## Whole-process measurements

The [driver](../.cache/framestate/matrix.py) used the ordinary launcher without statistics. Four rounds rotated and reversed the order, each with a new cache for each release and three repeat launches per cache. Stock and bundled Python ran three times per round. All [392 launches](../.cache/framestate/matrix.json) matched on output, exit status and file state. [Foreground medians](../.cache/framestate/summary.log) are in milliseconds. The final columns total seconds of post-exit waiting over four fresh launches. Jobs ran serially at below-normal priority with concurrent WSL use permitted.

| Input | Stock | Bundled | Seqkeep fresh | New fresh | Seqkeep repeat | New repeat | Old wait | New wait |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| tree | 123.08 | 114.22 | 136.18 | 128.77 | 125.36 | 133.98 | 8.84 | 7.47 |
| psro | 66.06 | 50.42 | 63.08 | 62.76 | 53.24 | 50.71 | 2.94 | 2.75 |
| _cpp_embed_headers | 48.07 | 41.37 | 55.56 | 52.76 | 45.87 | 44.58 | 5.27 | 4.38 |
| yaml | 46.95 | 34.55 | 45.30 | 45.32 | 37.03 | 34.81 | 4.17 | 3.28 |
| deltablue | 28.42 | 29.27 | 52.83 | 47.21 | 27.20 | 27.82 | 24.15 | 20.68 |
| barnes_hut | 37.81 | 36.13 | 48.34 | 48.86 | 38.26 | 38.54 | 21.11 | 16.17 |
| meteor | 84.20 | 84.19 | 100.45 | 99.41 | 92.20 | 88.04 | 10.09 | 8.46 |

Total post-exit waits declined from 76.56 to 63.19 s, down 17.5%. Foreground geometric mean speedups were 1.033× fresh and 1.013× repeat against seqkeep, 0.869× and 1.076× against stock, and 0.773× and 0.957× against bundled Python. These seven cases were selected for high compilation costs. The broader default-launch performance question remains open.

The [repeat control](../.cache/framestate/repeat.py) used the prepared diagnostic caches with statistics disabled and alternating order. All [96 pairs](../.cache/framestate/repeat.json) matched. [Median paired ratios](../.cache/framestate/repeat.log) on tree were 0.996× elapsed and 1.001× CPU cycles. The larger slowdown in the first table did not recur. Ratios in CPU cycles for barnes_hut, deltablue and meteor were 0.993×, 0.990× and 1.000×. These results leave room for a small regression in hot callbacks. The clearest gain is the reduction in background compilation.

## Audit and remaining work

The [serial release audit against seqkeep](../.cache/framestate/audit.log) matched 477 outputs and kept all [143 resident programs](../.cache/framestate/all_apps.json). All [168 function records](../.cache/framestate/parity/work.json) matched and 114 checks passed. [Forty-five additional tests](../.cache/framestate/cache.log) covered cache delivery, loop and start profitability, worker admission, numeric iteration and mixed training. No new standalone worker coverage is claimed.

The [attribution script](../.cache/heatmap/unused.py) joins each jump PC to its bytecode target so that multiple jumps sharing a body count once. The [17 bodies without completions](../.cache/heatmap/unused.log) accounted for 5.738 s of 13.904 s in the integrated replay. This is a diagnostic upper bound for that input. A partial native region can do useful work before handing control back. An untaken entry could be useful with different data. The snapshot contains local runtime information and should be read only with a matching interpreter from trusted local storage.

Trace repeated exits and the covered portion of the path before declining a body. A call-count cutoff would also discard Tree._build, which has four generic call sites and completed 15,950 times. Check whether late entry points that rejoin a previous loop can share code. For standalone coverage, inspect the remaining child programs for a common representation of private byte pairs and counts. Hosted pair accumulation already has constructor and method checks in [the pair planner](../src/recompyler/ir/_pair_count.h). Any standalone path needs its own evidence for bindings, iteration order, representation and exact result formatting.

# Source84 · Native planning before loading Python

December 21, 2026 · Windows x64 · reference [Route83](NATIVE-LOOP-ROUTES-2026-12-21.md)

## What changes on a cold request

Previously an explicit native request with no recipe always entered Py_Main to parse the script. The [launcher](../tools/native_run.h) now tries a [restricted source reader](../tools/native_source.h) on a miss. The full planner and ordinary execution remain available. With statistics enabled, `frontend=source` identifies a published source plan. Require `mode=native-cold` as well to count a successful native completion. A guard can still fail after publication. A warm hit reports `mode=native-run` regardless of which planner produced the recipe.

This path is opt-in through `run --native` or the existing native environment flag. It retains the launcher's CPU, option and environment gates. The engine’s first child still uses the prior planning path. No Python parser, DLL or site package is required for a supported fresh standalone request with a writable cache. A bare EXE cannot run an unsupported program or provide fallback after a failed guard.

## Semantic boundary

- The reader consumes the whole source. It accepts a restricted ASCII grammar with spaces and LF or CRLF, decimal integers, simple or augmented assignments, arithmetic expressions, one or two argument unit-step ranges, nested loops, private positional functions and an optional leading sys import for integer arguments. One final integer print is the only visible output. Comments, encoding declarations, continuations, tabs, non-ASCII text and unrecognized syntax return to the full planner.
- The [target build](../tools/freeze_launcher.py) derives spellings from its own Python operation numbers and [integer stencil mapping](../src/recompyler/_stencil_ops.py). Its keyword list, the builtins used here, sys and double-underscore names cannot be bound. The latter protects later function lookups after module assignments such as `__builtins__ = 0`.
- Calls evaluate arguments in order, copy them into fresh slots and validate the complete inlined body. Every declared function must be exercised by the compiler. Free data reads, recursive call graphs and unknown bindings decline. Both range bounds are evaluated before the target is assigned. Only bindings present before the loop remain definite after it. The reader caps expression and loop descent at 20. Python 3.14 accepts 21 nested blocks and rejects 22. [Both boundaries are tested](../tests/test_native_source.py).
- The reader produces data for the existing checked instruction decoder. The original range, arithmetic, input, overflow and result handling remain in force. A runtime failure can transfer to the packaged Python path with the original arguments before any output. It cannot turn a valid source plan into a permanent decline.

## Publication and verification

A failed lookup may overwrite the buffer. The launcher reads and hashes the source again before lowering. It publishes an authenticated instruction record via a new file and atomic replacement. The new [shared helper](../src/recompyler/ir/_typed_stencil_recipe.h) implements the same per-user protection for the adapter and launcher. After publication the launcher rereads the source and uses the normal authenticated lookup. Compiler inputs, target opcode metadata and the reader participate in the [recipe ABI](../tools/build_release.py). The new adapter header participates in the [compiler stamp](../src/recompyler/ir/_fork_entry_build.py).

## A pre-existing output error caught by the generated tests

[Generated case 1220](../.cache/source84b/fuzz.log) finished a range loop with an argument-free print. The source reader declined it. The prior planner returned a native result with the text None. [Route83 reproduced the same error](../.cache/source84c/blank.log). The old encoder treated the empty tuple of captured fields and the integer zero for an actual None result alike. The [planner](../tools/_native_run.py) now gives an empty capture a separate one-byte descriptor, 174. The launcher recognizes it only as a complete output descriptor. It supplies the empty string to the usual sink, which adds the single final newline.

[Release tests](../tests/test_native_source.py) compare blank lines, a separator option, a genuine None and adjacent outputs against stock on fresh and cached launches. [Worker checks](../.cache/source84c/lines.log) compare the exact binary replies. The changed ABI isolates plans produced by older encoders.

## Coverage

| Configuration | Pinned programs | What was checked |
| --- | ---: | --- |
| Empty cache, only the EXE | 1/159 | [Every source](../.cache/source84c/empty.log) ran in a separate empty cache. Only entry_range_plain completed. The other 158 required Python. |
| Fresh explicit native run, full package | 159/159 | [Recorded source and output hashes](../.cache/source84c/routes.json) matched. One used the source reader. |
| Populated cache, only the EXE | 159/159 | Each second process reported native-run and matched stock. |
| Worker, initially empty cache | 159/159 eventual reuse | [Worker histories](../.cache/source84c/all_apps.json) retained the initial child, native execution and reuse. |

The [independent bare-EXE series](../.cache/source84c/empty.py) covered 120 additional programs across ten integer operators on fresh launches and changed arguments. All 240 outputs matched. Both the explicit flag and native environment setting were exercised. A relocated executable reused an existing recipe. [Adapter interoperability](../.cache/source84c/cross.log) verified that the packaged adapter could read and republish the launcher’s recipe, both releases could coexist in the same directory, and a blocked cache preserved normal packaged execution. Nine simulated changes to compiler inputs produced different recipe identities.

The [generated comparison](../.cache/source84c/fuzz.json) matched all 1,416 cases on status, stdout digest and the final error class where present. Of these, 744 completed through the source reader and also matched on an isolated warm launch. Another 122 published a source plan, then needed Python after a failed guard. The prior planner handled the other 550, with 44 native completions and 506 Python executions. This comparison does not establish identical traceback formatting.

## Whole-process timings

[Before integration](../.cache/source84c/measure.log) and [after integration](../.cache/source84c/repeat.log), the same packaged EXE ran in rotating orders against stock Python, bundled Python and Route83. Each implementation had its own fresh cache for every pair. The second series reversed the order schedule. Eight independent programs exercised scalar expressions, changed arithmetic, range loops, nested loops, calls, command-line arguments, module loops and empty iterations. Each series used twelve pairs per program. Times in seconds below are sums across the 96 pairs in the second series. The last column includes background drain from both launches.

| Implementation | Fresh | Repeat | Total |
| --- | ---: | ---: | ---: |
| Stock | 1.613 | 1.586 | 3.204 |
| Bundled | 1.450 | 1.426 | 2.881 |
| Route83 | 2.016 | 0.440 | 2.460 |
| Source84 | 0.920 | 0.437 | 1.372 |

Once the plans were cached, foreground time was similar. Median fresh times ranged from 8.99 to 9.65 ms on Source84 and 19.10 to 22.07 ms on Route83. The initial paired series totaled 2.461 → 1.350 s including drain. These results describe the supported integer programs only.

Two controls tested unsupported syntax and overflowing arithmetic. Across 24 pairs, elapsed time including drain rose from 0.870 to 0.876 s on the second series. The guard failure cost 19.72 → 20.79 ms fresh. With unsupported syntax the medians were 20.52 → 19.19 ms. Stock Python took 0.733 s across both controls and bundled took 0.643 s. A runtime decline still pays planning and fallback costs.

The [initial four orders](../.cache/source84c/explicit.log) had a 4 ms longer median fresh launch for DeltaBlue. [Eight orders](../.cache/source84c/coldcheck.json) did not reproduce it. DeltaBlue medians including drain were 52.37 → 51.76 ms fresh and 61.10 → 59.25 ms through two launches. Stock took 26.82 and 55.66 ms. Processor load varied between studies. Compare timings within each paired run.

[One full-panel pair per implementation](../.cache/source84c/portfolio.json) matched 1,272 outputs. The two phases are explicit native execution with fresh and populated caches. Times are summed milliseconds. The last column adds measured drain.

| Implementation | Fresh | Repeat | Both with drain |
| --- | ---: | ---: | ---: |
| Stock | 12,873.9 | 12,561.9 | 25,445.7 |
| Bundled | 13,037.4 | 12,676.3 | 25,723.7 |
| Route83 | 4,719.6 | 1,373.9 | 6,102.5 |
| Source84 | 4,688.8 | 1,358.9 | 6,056.2 |

The [single timing pass](../.cache/source84c/portfolio.log) gave 2.746× fresh and 9.244× repeat relative to stock, with 153 and 159 wins respectively. Route83 had 152 fresh wins that pass. Both window-length cases won by less than 1 ms on Source84 and lost every fresh comparison in the separate eight-order check. Avoid attributing a change in win count to the compiler. For entry_range_plain, the one pinned program reaching the new reader, the fresh result changed from 22.41 to 10.10 ms. The repeat changed from 4.95 to 5.03 ms. Its stock fresh time was 32.39 ms. The small difference for the complete panel needs further measurements.

## Integration

The [portable ZIP](../.cache/source84c/final/recompyler-0.2.0-win-amd64.zip) SHA-256 is `61101106a9b5c02650324166b4280db3df40ed63c9906e5870504b7a3d211fdf`. The [patch](../.cache/source84c/source.patch) SHA-256 is `54c6032fea0fba0985656c508e63336a8979805b6fdb58472e58a23e6c4f03ba`. The two previous staging directories are diagnostics only. The first inherited eight extra extension binaries, and the second exposed the blank-line bug. [Member checks](../.cache/source84c/members.log) found only the expected additional header in the corrected archive. The [integrity check](../.cache/source84c/verify.log) verified 2,306 extracted files. The [three refreshed files](../.cache/source84c/refreshed.log) and the previous source versions have backups under previous-adapter.zip and previous.zip in .cache/source84c. Recheck integrate.py --check and identity.py --shared there.

The [worker audit](../.cache/source84c/audit.log) matched 477 outputs, 168 unchanged function records and all 114 checks. All [37 opcode cases](../.cache/source84c/opcodes.json), [280 variants](../.cache/source84c/positive.log), [search checks](../.cache/source84c/oracle.log) and [six dependency controls](../.cache/source84c/shadow.log) passed. Offline Python [payloads](../.cache/source84c/payloads.log) for all 159 pinned programs matched Route83. Both trees passed 1,409 selected launcher tests and 122 backend tests. The [historical comparison](../.cache/source84c/historical.log) retained the previous eleven failure IDs.

## Next opportunity

The [worker measurements](../.cache/source84c/worker.log) kept startup, second request and later requests distinct. For six supported integer programs, a new worker with an empty cache took 33.12–36.81 ms for its first request. With a standalone recipe already on disk, first requests took 3.78–4.26 ms. A failed runtime guard and an unsupported program still needed children. A worker that can plan immediately must preserve the last resident program on a failed lookup, revalidate changed source and avoid double execution on a guard failure. Its measured cost must include any new publication work.

A [separate worker experiment](../.cache/worker85/make.py) tried the standalone source reader after a worker cache miss. [Four orders](../.cache/worker85/worker.log) measured first requests of 34.26–36.41 ms on the release and 7.75–8.20 ms on the diagnostic for six independent integer programs. The runtime decline rose from 33.16 to 35.78 ms and the unsupported program rose from 32.05 to 33.55 ms. [Forty-five EXE-only requests](../.cache/worker85/standalone.log) covered source changes, inputs and eviction. Six packaged requests covered guard failure and fallback. This experiment is outside Source84. Verify all existing worker histories, guard failures, first-request route assertions and repeated timings before integrating it.

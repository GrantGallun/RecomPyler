# Cold fallback and partial native execution

December 19, 2026 · Windows x64 · CPython 3.14.4

The [entry release](../.cache/entry/final/recompyler-0.2.0-win-amd64.zip) is compared with the [precise release](NATIVE-PRECISION-2026-12-19.md). The new ZIP has SHA-256 `f82d12c1db0ef2b7e7c07b875629d42e2ad2052274351785a54a3c777f72d879`. The results distinguish a whole application staying inside the worker from individual functions compiled in a Python child.

## What changed

The [planner](../tools/_native_run.py) and [local linker](../src/recompyler/_native_link.py) now share the [import classification](../src/recompyler/_native_tree.py). An unsupported unconditional standard-library import rules out a closed entry. After that point only statement suites need scanning for additional local imports, including definitions, exceptional exits and match cases. These dependencies still prevent an unconditional source-only cache record. The planner still validates the original program for scope and syntax errors. A local application passes its parsed driver into the linker, which separately checks the encoding, compiles the unmodified driver and reads and validates its dependencies. Facts are discarded after linking. Empty and oversized files skip planner import in the launcher.

For eligible small Python scripts, the engine child can hand the code produced by validation to the [foreground runner](../src/_recompyler_run.py). The code is compiled from the original bytes under strict warnings. The runner consumes it once and rechecks the absolute filename, bytes, adapter configuration, integer string limit, tracing and profiling. Different contents, an explicit encoding, a warning, an audit hook or a changed configuration leave ordinary Python execution in charge. No rewritten program is handed to Python. The existing protected script cache handles files from 16 KiB up.

The [shared bytecode analysis](../src/recompyler/_stencil_analysis.py) identifies a fixed list or tuple used only for direct indexed reads. The [compiler](../src/recompyler/_stencil_compile.py) can preserve evaluated fields in scalar slots, normalize negative indices and use the existing bounded field selector. Index operands keep integer guards. An alias or an escaping list disqualifies the optimization. Positional extrema share the strict comparisons and type checks of iterable extrema. The closed path can also handle mixed numeric operands. These decisions use operations and observed types, with no program identity checks.

## Application coverage

The [external replay](../.cache/external-whole/entry.json) exercised nine previously selected, hash-checked third-party applications over six rotating rounds. All 270 requests per release passed the existing comparisons with stock CPython, including stderr, output bytes, input inventories and the strategy trainer's JSON file. All requests remained on the child route. The stock and worker launch mechanisms differ, so the timing comparison uses the two worker releases.

A separate [diagnostic run](../.cache/entry/diag.log) on the original scripts enabled runtime statistics. The trainer installed an additional numeric function and reported **2,400 completed native calls** where the baseline reported none. The runtime completion counter is aggregate. The diagnostic alone does not attribute every completion to a particular source line. The application still needs Python for the rest of its execution. Its first-response median moved from 101.78 to 103.11 ms. Across all nine applications the geometric mean baseline-to-candidate ratio was 0.9983× on first requests and 0.9969× on requests three through five, with five and three wins respectively. No broad end-to-end acceleration was observed.

## First-response costs

| Study | Pairs | Precise median ms | Entry median ms | Paired ms saved | Wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| 159 fixed applications, worker already created | 636 | 45.89 | 46.63 | −0.25 | 297 |
| Same applications including worker creation | 636 | 48.02 | 48.76 | −0.19 | 301 |
| 32 import applications including worker creation | 128 | 51.81 | 50.13 | 1.80 | 79 |

The [fixed panel](../.cache/entry/summary.log) used four pairs per program in alternating and reversed order, with empty caches. The program-level bootstrap interval for median relative savings after worker creation was −0.90% to +0.03%. The [import study](../.cache/entry/decline_pairs.py) generated combinations of standard imports, function or class declarations and four module sizes. Each run required the child route and exact output. It focuses on the affected path. The paired medians measure differences within pairs, so they need not equal the differences of pooled medians.

An [isolated cost study](../.cache/entry/import_cost.py) measured planning plus obtaining equivalent Python code for each external program. It used two passes per release with 21 samples per program, warm imports, a stub record publisher and no execution of the application. Seven programs reused validation code. The sum of the nine median times fell from 20.17 to 10.79 ms. Eight medians improved. In separate runs, the sum of the per-program median peak traced Python allocations fell from 4.91 to 4.52 MB. Only four individual peaks improved. This is neither process memory nor a simultaneous memory footprint.

The [single-source profile](../.cache/entry/profile.log) on the fixed panel recorded 155 AST compilations against 145 previously, with 106 lowering attempts in both releases. The extra validations preserve compiler diagnostics on early declines. This API has no subsequent script launch to consume the validation result. The sum of planning medians rose from 196.53 to 203.16 ms. Across the same 23 planner files the normalized line count grew from 16,311 to 16,450. These counts exclude runner, launcher and test changes.

## Validation and reproduction

The [serial release audit](../.cache/entry/audit.log) matched 477 outputs, all 168 native function records and all 114 checks. Whole-application reuse held at 98 of 159, with all 98 previously resident plans byte-identical. All 1,440 observations in the earlier precision study matched, with 160 of 180 programs reaching reuse. The [regressions](../tests/test_native_entry_tables.py) include changed source bytes, invalid scope, import dependencies in skipped code, list escape, invalid indices, numeric ties and an application using both Python and native calls.

Three sequential selections passed 137, 288 and 580 tests. Seven optional list write-watch tests skipped. The first development build failed an original-program syntax diagnostic check. The corrected release restored validation and passed the test. Use only `.cache/entry/final` as the candidate. The ZIP was checked against the modified Python sources and the generated launcher entry, including the ABI value. Study scripts, reference snapshots and machine-specific logs under `.cache` are local.

Run one job at a time from the checkout. Keep the reference and published logs intact and choose new replay labels and filenames.

```powershell
python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/precise --candidate .cache/entry
python -I -B tools/kernel_lab/profile_native_planning.py --baseline .cache/precise/final --candidate .cache/entry/final --require-retention --output .cache/entry/replay-profile.json
python -I -B .cache/precision-study/check.py --run-root .cache/entry --label replay-entry --compare precise
python -I -B .cache/external-whole/check_entry.py --candidate .cache/entry/final --out replay-entry.json
python -I -B .cache/entry/diagnose.py precise entry
```

The startup runs used `.cache/start-entry/compare.py entry 2` and the same command with `reverse`. The import-only measurements are in [import_cost.log](../.cache/entry/import_cost.log) and [decline_pairs.log](../.cache/entry/decline_pairs.log). For another measurement, change output names before running these scripts. The next useful comparison is between application initialization time, region installation time and completed native work on the same unchanged sources.

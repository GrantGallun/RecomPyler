# Row edits, runtime field types and first requests

December 18, 2026 · Windows x64 · bundled CPython 3.14

The portable release is in `.cache/dynamic/final`. The [rows build](NATIVE-ROWS-2026-12-18.md) in `.cache/rows/final` provides the comparison. The compiler makes its decisions using the program's types, operations, owners and effects. Application identifiers and measurements stay outside compilation.

## Following a row when its data moves

```python
rows = [[j for j in range(i)] for i in range(n)]
saved = rows[-1]
rows[0].insert(0, n)
saved.append(n)
print(rows[-1])
```

For positive `n`, inserting into the first row changes the end offsets of every row. For `n == 1`, the two writes target the same object. For `n == 0`, Python raises at the initial selection. The [planner](../src/recompyler/_stencil_compile.py) saves the checked ordinal, including when a helper returns a live row. It registers the consumers of the row's bounds. Once the compiler has seen all edits and backedges it inserts offset reloads for affected owners and remaps branch targets. This avoids adding reloads to read-only programs.

The [launcher](../tools/native_run.h) takes two owned buffers and a checked four-word request. It reserves space before growth, moves the affected suffix, adjusts end offsets and commits the logical length. A pop returns the removed word. The [dependency checks](../src/recompyler/_stencil_dependencies.py) keep both owners initialized and the request contiguous when packing slots. Copies keep their old contents. A resize on an active inner cursor, an immutable row or a mixed fixed-width row can require Python.

One append to the last row usually touches only that row. A front insertion can move all scalar data and update all offsets. Editing each of many short rows can therefore cost quadratic time. This is a limit of the current flat representation.

## Selecting a numeric field

```python
rows = [(i, i * 0.125, i % 3 == 0) for i in range(n)]
print(sum(row[column] for row in rows))
```

The selected value is a snapshot of one word and a runtime type tag. Integer, Boolean and binary64 values keep their original representations. The same selection logic handles a fixed product or a row with a shared schema. The [regression tests](../tests/test_native_nested_sequences.py) cover negative positions, signed zero, exact integers beyond 2⁵³, type-changing writes and recovery after exceptions.

Scalar operations dispatch on the tag and use the existing checked arithmetic and comparison rules. Helper calls forward the descriptor. A collected column stores interleaved tags and values in one owner. Output descriptor 160 validates each pair before printing. Sums start at integer zero, use checked integer addition for integers and Booleans, and use the compensated accumulator for a floating column. A change between integer and floating accumulation, an inexact comparison conversion or a store that changes the schema can replay the script in Python before output. Unsupported object layouts still decline.

## Shared compiler work

The [tree utilities](../src/recompyler/_native_tree.py) now combine identity-based replacement and copying. The driver, cleanup and generator passes share this traversal. Method rewriting checks for escaping uses as it walks. Against the prior passes, all 8,384 generated decisions agreed. The comparison covered 1,200 accepted trees including positions and argument order, plus 552 executed cases including 209 expected exceptions. See `.cache/unify-dynamic/diff.log` and [rewrite tests](../tests/test_native_tree_rewrites.py).

That refactor removed 16 lines in isolation. The broader planner grew by 339 lines and 17,147 normalized bytes across 23 Python files, to 14,784 lines and 697,506 bytes. C runtime and build changes are outside that count. All 65 common resident application payloads remained byte-identical. The external comparison matched 477 outputs, 168 function records and 114 checks. Native residency remained 65 of 159. On the second pass 93 of the other 94 applications reported some acceleration. The most frequent first barriers were observable driver statements (31) and lowering (30). The data show a local consolidation benefit and no increase in external residency.

## Planner startup

The [freezer](../tools/freeze_launcher.py) derives a private parser helper module from the runtime's own `ast.py`. Only the frozen planner uses it. Public imports and compatibility properties still come from the bundled public module. The build includes the source in the native plan cache identity. See [startup tests](../tests/test_native_planner_startup.py).

The isolated comparison used 159 instrumented pairs with output and source hashes checked. Median paired time from planner import through preparation fell by 0.412 ms, and through the shutdown hook by 0.465 ms. The public module loaded during none of the 159 preparations and later on one fallback. Cold native successes stayed at 65. The 39 diagnostic comparisons included custom paths, warnings, syntax errors and module provenance. These measurements isolate planner work and exclude process startup. See `.cache/cold-dynamic/README.md`.

## Differential checks

The new programs vary the operation, helper boundaries, layout, arguments and invalid inputs. A program counts as reusable when at least one input ran through resident reuse and passed an isolated native replay. A different input can still require Python. The baseline and candidate used identical generated input digests in every row.

| New suite | Programs | Rows reusable | Dynamic reusable | Calls | Expected errors |
| --- | ---: | ---: | ---: | ---: | ---: |
| Resize and aliasing | 136 | 2 | 117 | 1,484 | 397 |
| Insert and clamp | 48 | 0 | 48 | 528 | 136 |
| Growth and evaluation order | 132 | 0 | 106 | 1,440 | 419 |
| Field selection and stores | 162 | 2 | 128 | 1,830 | 514 |
| Numeric boundaries and helper calls | 122 | 0 | 68 | 1,464 | 340 |
| Compensated sums | 36 | 0 | 30 | 288 | 30 |
| **Total** | **636** | **4** | **497** | **7,034** | **1,836** |

No reusable program was lost in these suites. In the three previous row suites, reuse changed from 91 to 128 of 207, from 78 to 82 of 126 and stayed at 96 of 96, also with no losses. Across all 30 runs, 48,200 worker calls matched CPython, including 41,166 calls from earlier studies. Counts include exceptions and overlapping cases. These generated checks target semantic boundaries and should not be extrapolated to application coverage.

## Release checks

The broad portable native suite passed 2,424 tests with four expected failures. The [nested regression suite](../tests/test_native_nested_sequences.py) passed all 152 after four additional cases were added. Other overlapping groups passed 445 stencil and view tests, 181 client and guard tests, 138 session tests, 49 startup tests and 18 CLI tests with 14 subtests. Seven write-watch cases and one optional ahead-of-time CLI case were skipped. The two session filesystem skips were covered by a separate ten-test run on the system volume.

Developer-only groups covered 97 host cases, two ahead-of-time builds and two native initializer checks in a separate build tree. Under concurrent load a package build exceeded its timeout and a warm-cache assertion saw a cold run. Both groups passed in isolation. Two incremental build tests had set a changed input's time earlier than or within the same second as the binary after slow builds. The [fixture](../tests/test_native_build_stamp.py) now derives its timestamp from actual build products and all three stamp tests passed with the original assertions. The portable archive uses the Python initializer.

The archive check covered 1,797 files, including 399 checked-hash bytecode files. Packaged planner source and the engine guide matched the checkout. Publication races, changed dependencies, isolated execution and binary stream cleanup passed. The linked worker retained 71 handles after 3,000 reused requests.

| File | SHA-256 |
| --- | --- |
| `recompyler-0.2.0-win-amd64.zip` | `0281d71fcfa00c056522c24f6e810c650bfad08c3e7f42270a4429da8c550633` |
| `recompyler.exe` | `1576350948bfaca7adb89b0470c96ee8bd9047a060a6a5ba29f4669ec77b0cef` |

## Timed examples

Five additional programs exercised a different field index, comparison or mutation pattern with 2,400 rows. Each ran in 12 fresh workers per release with five requests per worker. Every result was checked against CPython. The first request includes worker creation. The last columns give median times over requests three to five. All times are milliseconds.

| Operation | First, rows | First, dynamic | Later, rows | Later, dynamic |
| --- | ---: | ---: | ---: | ---: |
| Sum a selected column | 46.78 | 48.46 | 32.25 | 0.205 |
| Compare two selected fields | 45.87 | 46.00 | 31.24 | 0.211 |
| Append to a saved tail row | 45.18 | 44.74 | 31.74 | 0.227 |
| Insert into every row | 45.39 | 47.77 | 34.71 | 1.619 |
| Pop across rows with a retained reference | 46.80 | 49.31 | 31.33 | 1.241 |

All five moved from a child process on every request to native reuse after loading. The large later differences include avoiding process launches. Four of the five had a higher median first-request time. The examples illustrate what becomes reusable and how moving suffixes costs more than growing the tail.

## Application latency

Each first request used a fresh worker and empty caches. Each application ran twice per starting order. Source hashes and output were checked. The first-request timer starts after worker creation returns. Combined times include the creation call. Positive numbers mean less time for the candidate. Percentages are medians of paired ratios. The 95% percentile intervals use 2,000 bootstrap resamples of whole applications.

| Sample | Pairs | Median paired savings | Median percent saved | 95% interval |
| --- | ---: | ---: | ---: | ---: |
| First request, all 159 | 636 | 0.447 ms | 0.825% | −0.023% to 1.683% |
| Including creation, all 159 | 636 | 0.332 ms | 0.675% | −0.191% to 1.439% |
| First request, 65 with native reuse | 260 | 0.668 ms | 1.409% | 0.290% to 2.648% |
| First request, 94 using a child | 376 | 0.188 ms | 0.352% | −0.416% to 1.097% |

The two starting orders saved 1.095% and 0.582% on the first request. The full interval includes zero. Evidence is strongest in the subgroup with native reuse. In a separate instrumented comparison the public parser loaded on 159 baseline and one candidate invocation. Planner module import saved 0.409 ms at the paired median. Preparation after import cost 0.070 ms more. The median elapsed time before the Python entry hook was 31.74 ms on the candidate. These overlapping measurements cannot be added.

For steady requests on the 65 common applications, geometric mean baseline-to-candidate ratios were 1.0117× and 1.0157× in the two orders, with 403 and 428 candidate wins in 780 pairs each. Identical native payloads limit attribution of small differences to code generation. All 47 semantic forms including the control retained full residency and matching Python results. The separate five-program check gave 1.49% median first-request savings with a 2.78% slower second request. Across the 24 shared small examples, the median second request cost 0.020 ms more and its interval included zero.

## Reproduction and evidence

Run from the project root. The directories contain local evidence and comparison inputs. Use a new output directory for a new build to keep the previous release unchanged.

```powershell
python -I -B tools/kernel_lab/verify_native_release.py --baseline .cache/rows --candidate .cache/dynamic
python -I -B .cache/dynamic-study/resize.py --run-root .cache/dynamic
python -I -B .cache/dynamic-study/fields.py --run-root .cache/dynamic
python -I -B .cache/dynamic/reuse.py
python -I -B .cache/dynamic/summary.py
```

The generated programs in `.cache/dynamic-study` use the same interface for `insert.py`, `stress.py`, `numeric.py` and `sums.py`. The prior row suites are under `.cache/rows-study`. The release directory contains the corresponding logs, `audit.log`, `payloads.log`, `signatures.log`, `engine.log`, `fields.log`, `stamp.log`, `startup_retry.log` and `pkg_retry.log`. Six existing weak-reference deprecation warnings appeared during the build.

For fresh-worker timing, `.cache/start-dynamic/compare.py dynamic 2` and the same command with `reverse` produced the two uninstrumented datasets. Use `dynamic 1 trace` to instrument disposable copies. The additional five-program comparison is in `.cache/dynamic/first.py` with arguments `dynamic 20`. The small programs in `.cache/dynamic/timings.py` use the candidate's bundled interpreter. For steady requests use [compare_native_latency.py](../tools/kernel_lab/compare_native_latency.py) with the same baseline and candidate, `--pairs 6 --repeat 2`, separate output paths and both orders. The result files are `paired.json` and `reverse.json`.

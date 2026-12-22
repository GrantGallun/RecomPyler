# Nested sequences, shared scopes and first requests

December 17, 2026 · Windows x64 · CPython 3.14 PGO

The [previous release](NATIVE-APPLICATION-2026-12-17.md) is in `.cache/admission/final`. The new portable build is in `.cache/nested/final`. Both ran the same pinned work. Resident coverage increased from 64 to 65 of 159 applications. The clearest gains came from replacing repeated child launches with reuse. The cold timing comparison was inconclusive.

## What changed

The [compiler](../src/recompyler/_stencil_compile.py) represents homogeneous numeric rows with two invocation-owned sequences. Exclusive end offsets describe boundaries in one typed data array. Repeated offsets represent empty rows. This layout supports integer, Boolean and floating-point data while preserving both outer and inner list or tuple formatting. A private mutable row needs a fresh owner. An immutable row can be copied. A fixed collection of compatible references can instead bind the selected owner so that repeated references see the same mutations.

A row read produces an ordinary bounded slice. Indexing checks negative indices against the row length. Unpacking checks the number of items. Capturing a row saves its bounds. Direct scans, callbacks, comprehensions and explicit iteration can consume the same window. A comprehension immediately appended to its enclosing collection writes straight into the data array after restoring the comprehension scope. Intervening operations prevent this shortcut. A regression test checks that only two sequence descriptors are needed.

The [planner](../tools/_native_run.py) and [launcher](../tools/native_run.h) use output tags 156 and 157 for outer collections and 158 for a selected window. The following descriptors expose the referenced slots to allocation. The launcher validates ownership, offsets and final extent, formats through the existing sequence machinery and buffers output until success. Failed checks can restart in Python without printing partial results.

The [shared syntax pass](../src/recompyler/_native_tree.py) propagates original bindings through calls for both module setup and nested functions. An interleaved call is legal only once its transitive dependencies exist. The same terminal guard handling applies at application entry. The [cold path](../tests/test_native_cold_path.py) uses lightweight opcode definitions for input validation and imports the compiler only at lowering. Source, dependency, cache and fallback checks stay in force.

The five affected syntax passes shrank by 11 lines together. Across 23 packaged planner files, normalized Python source grew from 14,109 lines and 663,467 bytes to 14,299 lines and 673,723 bytes. Seven files changed. The C formatter also grew. This cycle expanded coverage without meeting the separate goal of shrinking the compiler overall.

## Where reuse changed

The independent generator used the same seed and input digest on both releases. Each program ran ten requests including errors and recovery. A program counts as reusable if it reached reuse at least once, all requests agreed with Python and a separate launcher could execute a successful request using the native plan.

| Generated group | Programs | Previous reuse | Current reuse |
| --- | ---: | ---: | ---: |
| Controls | 6 | 6 | 6 |
| Literals | 21 | 15 | 15 |
| Indexed rows | 21 | 0 | 6 |
| Comprehensions | 30 | 0 | 30 |
| Loops | 30 | 0 | 24 |
| Aliasing and snapshots | 30 | 6 | 15 |
| Helpers | 12 | 0 | 9 |
| Total | 150 | 27 | 105 |

Module statements, isolated functions and guarded entry points all reused the same 35 of 50 computations. No previous case lost reuse. The 1,500 requests included 288 expected exceptions. Separate stress suites checked 1,240 requests over 124 programs and 430 requests over 43 programs, including retained aliases, mutations and invalid selections.

A further experiment crossed three scalar kinds with ragged, tuple and filtered construction and eleven consumers. Correct reuse rose from 0 to 90 of 99 programs. All 990 requests matched, including 54 indexing failures. All 33 integer and 33 Boolean combinations and 24 floating-point combinations reached reuse. Nine floating-point combinations stayed on the child route. They used explicit accumulation from integer zero or grouped reductions over rows that could be empty. Python's empty sum returns integer zero by default. Writes through flattened windows, unproven mutable sharing, deeper nesting and changing element layouts also remain limited. Unsupported cases must retain Python behavior.

The separate scope comparison evaluated 5,760 declaration orders at module level and 5,760 in nested functions. The module pass accepted 1,360 instead of 480 and the nested pass accepted 2,640 instead of 2,304. All accepted transformations matched output and exception class, including 1,040 exceptions. These are syntax transformations. They still need to pass lowering and execution checks.

## Fixed applications

All 477 output comparisons, 168 function records and 114 focused checks matched. The additional resident application was `nbody_pairs`. Among the previous 64 resident plans, 61 were byte-identical, two changed without growing and one grew from 217 to 224 instructions and 88 to 95 slots. Of 94 child applications, 93 still recorded some acceleration. The first barriers were 33 observable driver statements, 28 lowering failures, 17 name or definition checks, seven array freshness checks, six imports, two terminal output checks and one record layout. Fixture names, hashes and timings play no role in compiler decisions.

## First requests

The two release comparisons covered 159 programs with two passes in each order, fresh workers and empty caches. Source and output hashes were checked. The first run measured a median paired slowdown of 0.28% and the reverse run a 0.45% improvement. Combined, 327 of 636 pairs improved. The median paired saving was 0.106 ms or 0.24%. The 95% percentile interval from 2,000 bootstrap resamples of whole programs was −0.30% to +1.12%. Including worker creation gave 0.22% savings. Separate five-program and fourteen-program studies gave a 1.33% slowdown over 100 first requests and a 0.06% improvement over 168 pairs including worker creation.

A separate instrumented comparison isolated the import change on the previous release. Across 159 pairs, 40 of 95 declines avoided loading the compiler during planning. Median paired import and preparation time fell by 1.352 ms on those 40. Fallback subsequently loaded the compiler for 24. The other 16 avoided it throughout. On the 64 native cases preparation took 0.027 ms longer. In the full uninstrumented comparison, the same 16 programs won 42 of 64 first requests with a median paired saving of 2.09 ms. That small subset cannot establish a general cold speedup.

Tracing temporary copies of the complete packages confirmed 159 versus 143 compiler imports. Median elapsed time before Python entry was 29.66 ms in the candidate. That includes worker readiness, transport and process startup. Python entry saved a paired 0.157 ms. The import now occurs inside preparation when needed, so the measured preparation interval grew by 1.122 ms. The intervals overlap. Measure pre-entry work separately in future experiments.

## Repeat requests

Two [paired comparisons](../tools/kernel_lab/compare_native_latency.py) reversed the starting order. Geometric mean speedups were 1.0039× and 1.0048× on the 64 common applications, with 768 pairs per run. The added application measured 2.3025× and 2.1172× across 12 pairs per run. Across all 65 the ratios were 1.0168× and 1.0163×. All 46 [semantic variants](../tools/kernel_lab/semantic_routes.py) and the identity control retained reuse at both sizes. All four square-sum spellings also retained reuse.

Five additional programs with argument 2,400 moved from child execution to reuse. Values are elapsed milliseconds over 12 paired trials. The first call includes worker creation. Repeat columns use the median of requests three through five. Replacing a child launch accounts for much of the difference. Four of five first calls took longer.

| Program | Earlier first | Current first | Earlier repeat | Current repeat |
| --- | ---: | ---: | ---: | ---: |
| Ragged integer sums | 49.050 | 45.633 | 33.959 | 0.290 |
| Unpacked tuple products | 43.448 | 44.510 | 29.797 | 0.185 |
| Boolean sums through map | 43.897 | 44.016 | 30.315 | 0.303 |
| Interleaved setup and definitions | 43.595 | 44.760 | 31.406 | 0.114 |
| Selected mutable row | 43.860 | 44.082 | 28.770 | 0.122 |

A separate control compared the intermediate `.cache/nested-dev` build, which materialized temporary rows, with direct construction in this release. Both workers had to reuse their plans and return the Python result. The original grouped-sum comparison stopped when ragged floating-point rows with empty rows returned correct output through a child. That observation remains in `row_cost.log`.

Two follow-ups kept both sides resident. One consumed only row lengths, including empty rows. The other summed nonempty rows. Each used uniform and variable widths, all three numeric kinds and 30 alternating pairs per condition after three warm-ups. At 4,096 rows the six median paired ratios ranged from 1.054× to 1.206× for lengths and 1.049× to 1.262× for sums. At 32 rows the ratios spanned 0.900× to 1.038×. These comparisons measure the two development builds under repeated use and include request transport.

## Validation and reproduction

The portable release passed 1,767 native tests, 127 CLI tests with 14 subtests, 214 session tests, 585 debug stencil and view tests and 38 startup, import and cache tests. These groups overlap. One optional ahead-of-time test and seven write-watch cases were skipped. Two drive-dependent session skips were covered by running all ten journal guard tests on the system drive. Across 21 differential runs, 36,321 worker calls matched Python, including the 32,161 calls from the previous cycle. The counts include overlapping programs and expected exceptions.

Verification covered all 1,797 archive entries and 399 checked-hash bytecode files. The linked worker retained 71 handles after 3,000 reuses. Isolation, same-stamp dependency changes, binary output, process cleanup and publication checks passed. The build emitted six existing weak-reference deprecation warnings.

Use the [nested tests](../tests/test_native_nested_sequences.py), [scope tests](../tests/test_native_shared_scopes.py) and [fresh interpreter test](../tests/test_native_cold_path.py) for regression coverage. Local studies live under `.cache`. Run from the project root with the previously generated fixtures and releases available. Use fresh destinations for timing reports when preserving earlier samples.

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/admission --candidate .cache/nested
python -I -B -u .cache/nested-study/check.py --run-root .cache/nested
python -I -B -u .cache/nested-study/compose.py --run-root .cache/nested
python -I -B -u .cache/start-nested/compare.py nested 2
python -I -B -u .cache/start-nested/compare.py nested 2 reverse
python -I -B -u tools/kernel_lab/compare_native_latency.py --baseline .cache/admission --candidate .cache/nested --pairs 6 --repeat 2 --output .cache/nested/recheck.json
```

The independent input digests are `728df368916087124c4a26a3684b8a09f6401532ecc5b3717bea3ce425796e03` and `69f84ea1cfc22c8f2f3b4df5519f914367fa4e9d324715875aa4834fbd434758`. See `.cache/unify-nested/controls.log` and `.cache/cold-nested/applications.log` for the separate scope and import studies. The release directory's parent holds `audit.log`, `signatures.log`, `summary.log`, `trace.log`, `paired.json`, `reverse.json`, `timings.json`, `length.json` and `nonempty.json`. Cold samples are in `.cache/start-nested/nested-actual*.json`.

Archive SHA-256 is `5198d2af44c34ce4d3167355cc08c347a2cab795da51b4aae69f40fd2890cec2`. Launcher SHA-256 is `c7c14a79d70580b672dcdc20b9738b72ac052b22f85f16c2014a3b9e0d1e7739`.

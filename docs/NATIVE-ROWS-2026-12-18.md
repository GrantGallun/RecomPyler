# Mutable rows, heterogeneous fields and first requests

December 18, 2026 · Windows x64 · CPython 3.14 PGO

The [previous release](NATIVE-NESTED-2026-12-17.md) is in `.cache/nested/final`. The current portable release is in `.cache/rows/final`. This change extends the same representation used by comprehensions, explicit loops, materialization and inlined helpers. No optimization consults application names, sample inputs or expected results.

## Semantics

A selected mutable row refers to a live owner. The [compiler](../src/recompyler/_stencil_compile.py) saves the selected row ordinal alongside its bounds. Distinct empty lists can have the same start and end, so comparing those offsets cannot establish identity. A reference retained through assignment or a helper return sees subsequent element replacements. A fresh outer append can grow the backing data without changing the earlier row's identity. An ordinary borrowed slice retains its existing stability requirements.

Reads and writes share logical bounds checks. A checked store requires a mutable row and a matching element type. List and tuple constructors and supported list copies snapshot their input at construction. Unpacking and copying a mixed row share one field extraction path. In this example the write reaches the original row, while the tuple retains its first value.

```python
def pick(rows, index):
    return rows[index]

rows = [[i, i * 0.25, i % 2 == 0] for i in range(4)]
last = pick(rows, -1)
saved = tuple(last)
last[1] += 0.5
```

Ragged rows continue to use one shared scalar kind. Fixed-width rows can use a different numeric kind at each position. Each field occupies one word. No common float conversion is needed. Constant selection and unpacking recover the correct integer, float or Boolean type. A mixed row's [encoded output](../tools/_native_run.py) uses tag 159 inside an existing collection or selected-row descriptor. The [launcher](../tools/native_run.h) checks width, consistent list or tuple tags, bounds and owner slots before publishing any output.

The representation still requires proof that copied mutable rows are private. Resizing a selected row, arbitrarily replacing a row, changing a field type, selecting a mixed field of unknown type and unproven escaping aliases can require Python. Preexisting fixed collections of references continue to preserve shared owners. Bounds errors, overflows and excessive output can restart in a child before a partial result is visible.

## Independent coverage

Each generated program ran repeatedly against CPython, with output, status and exception checks. A reusable program must reach reuse at least once and pass an isolated native launch. Some other inputs can require a child. Request counts include errors and overlap across suites.

| Experiment | Programs | Previous reuse | Current reuse | Calls | Expected errors |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mutation, alias, shape and error cases | 207 | 2 | 91 | 2,277 | 605 |
| Interacting writes, snapshots and helpers | 126 | 0 | 78 | 1,512 | 375 |
| Field permutations and identity | 96 | 0 | 96 | 1,056 | 204 |

The first experiment retained both original controls. Reuse included 14 of 32 regular write programs, five of 16 ragged updates, 14 of 40 alias cases, 18 of 36 tuple programs, 16 of 36 list programs, eight of 20 type cases, ten of 14 helpers and four of 11 error probes. On the separate stress suite, 26 of 28 helper programs reached reuse. The field experiment permuted a large integer beyond binary64's exact integer range, signed zero and a Boolean. It included reads through aliases, updates during iteration, copies and exceptional paths.

The earlier nested study held at 105 of 150. Its adversarial set improved from 76 to 82 of 124, the selection set held at eight of 43 and the producer and consumer combinations held at 90 of 99. Across 24 differential runs the release matched CPython on 41,166 calls.

## Parallel consolidation

The [lexical scope walk](../src/recompyler/_native_tree.py) distinguishes lambda arguments and comprehension targets from outer reads. [Argument binding](../src/recompyler/_native_bindings.py) and [linking](../src/recompyler/_native_link.py) use the same callback and scope checks. Closed calls can use default and keyword-only parameters in more stream expressions without moving observable operations. Across 4,520 generated programs, accepted rewrites rose from 584 to 2,808. Every earlier positive remained accepted. All accepted transformations matched Python output and exception class, including 1,070 exceptions. A separate 11,520-case declaration-order check retained all 4,000 previous acceptances. These experiments measure source transformations. Native execution still requires independent lowering and validation.

The eight affected syntax passes gained eight normalized lines and shrank by 234 characters in the consolidation study. Across 23 packaged Python planner files, ten changed. The total grew from 14,299 lines and 673,723 bytes to 14,445 lines and 680,359 bytes. The C formatter also grew.

## First requests

A clean bundled CPython 3.14 interpreter can treat parser warnings as errors with a temporary warning context. The [planner](../tools/_native_run.py) checks runtime version, warning options, context mode, current imports and the context variable before using the private runtime facility. Other configurations use the public warnings API. The temporary override is restored on every exit. This avoids importing the Python warning modules for ordinary planning. Worker creation flags and console handling stayed unchanged.

An isolated comparison on the previous release varied only the warning scope. All 318 output hashes matched and the same 65 applications achieved cold native preparation. The new path avoided the Python warnings module during all 159 preparations, and 158 still avoided it at shutdown. Median paired savings were 0.645 ms through import and preparation and 0.842 ms through the exit hook. Another 28 comparisons checked diagnostics across two context modes, including syntax errors and repeated calls.

The full release comparison used fresh workers, empty caches and checked source and output hashes for each of 159 applications. Two passes per starting order gave 636 pairs. Timing started after the worker creation call. The median paired savings were 1.61% and 1.94% in the two orders. The intervals below use 2,000 percentile bootstrap resamples of complete programs.

| Group | Pairs won | Median paired savings | Paired percentage | 95% interval |
| --- | ---: | ---: | ---: | ---: |
| All applications | 372/636 | 0.943 ms | 1.85% | 1.00% to 2.59% |
| Including worker creation | 370/636 | 0.964 ms | 1.72% | 0.87% to 2.60% |
| Resident programs | 149/260 | 0.775 ms | 1.71% | 0.29% to 2.56% |
| Programs using children | 223/376 | 1.096 ms | 1.90% | 0.97% to 3.06% |

Separate pooled first-request medians were 52.359 and 51.533 ms. A five-program comparison gave 2.23% savings over 100 pairs. A different set of 19 previously resident programs was nearly flat at 0.04% including worker creation, winning 114 of 228 pairs. These are local Windows measurements. They do not predict the outcome of every first request.

A trace on temporary copies of the complete releases recorded 159 versus one import of the warnings module. Total import time saved a paired 0.673 ms and Python entry saved 0.447 ms. Preparation took 0.146 ms longer. These intervals overlap. The median time before Python entry was 32.26 ms in the candidate, which includes process launch, initialization and transport.

## External applications and repeat requests

All 477 output comparisons, 168 function records and 114 focused checks matched. Resident coverage stayed at 65 of 159. Of the 94 other programs, 93 still recorded some acceleration. The first barriers included 33 observable driver statements, 28 lowering failures, 17 name or definition checks, seven array freshness checks, six imports, two terminal output checks and one record layout.

Of 65 resident plans, 64 were byte-identical. One grew by two instructions and two slots. The two [paired comparisons](../tools/kernel_lab/compare_native_latency.py) measured geometric mean speedups of 1.0029× and 1.0117× across 780 pairs each. The candidate won 29 and 43 of 65 application medians respectively. All 46 [generated forms](../tools/kernel_lab/semantic_routes.py) and the identity control retained reuse at both sizes. All four square-sum forms retained reuse.

Five additional programs moved from repeated child execution to native reuse. The table uses milliseconds with argument 2,400 over 12 paired trials per program. First requests include worker creation. Repeat values are the medians of requests three through five. They include the cost of starting a child in the previous release.

| Program | Previous first | Current first | Previous repeat | Current repeat |
| --- | ---: | ---: | ---: | ---: |
| Update a row returned by a helper | 47.837 | 48.091 | 35.153 | 0.236 |
| Unpack and filter mixed tuples | 48.074 | 45.400 | 30.808 | 0.208 |
| Modify a floating-point field in a mixed list | 52.639 | 52.447 | 35.061 | 0.212 |
| Snapshot rows before mutation | 50.895 | 51.106 | 36.762 | 0.312 |
| Call a helper with a keyword-only default inside a generator | 43.813 | 48.266 | 31.481 | 0.115 |

Three of five first requests were slower. The large savings in the last two columns depend on reusing a plan.

## Validation

The broad native suite collected 2,483 cases before the last five helper tests were added. The portable interpreter passed 2,445 and had four expected failures for escaping set elements, set write-back and string ownership. Eight failures and 26 setup errors required development tooling, source-relative fixtures or a native package initializer. The affected tests passed on the development interpreter, including two package checks against an isolated build of the native initializer. The portable archive itself uses the Python initializer. The expanded [nested regression suite](../tests/test_native_nested_sequences.py) separately passed all 117 cases.

Additional groups passed 18 CLI tests and 14 subtests, 445 stencil and indexed view tests, 181 client, guard and view tests, 138 session tests, 49 cache and startup tests and 242 focused checks. These groups overlap. One optional ahead-of-time CLI test and seven write-watch cases were skipped. Two session skips tied to filesystem capabilities were covered by running all ten source guard tests on the system volume.

The builder reported six existing weak-reference warnings. Archive checks covered 1,797 entries, including 399 checked-hash bytecode files. Packaged planner files and the engine guide agreed with the checkout. The linked worker retained 71 handles after 3,000 reused requests. Publication races, same-stamp dependency changes, isolated launcher replay, binary streams and descendant cleanup passed.

## Reproduction

Run from `codex-poker`. The generated studies and raw logs are local workspace artifacts. Preserve the baseline and use fresh result paths where earlier samples are needed.

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/nested --candidate .cache/rows
python -I -B -u .cache/rows-study/check.py --run-root .cache/rows
python -I -B -u .cache/rows-study/stress.py --run-root .cache/rows
python -I -B -u .cache/rows-study/cross.py --run-root .cache/rows
python -I -B -u .cache/start-rows/compare.py rows 2
python -I -B -u .cache/start-rows/compare.py rows 2 reverse
python -I -B -u tools/kernel_lab/compare_native_latency.py --baseline .cache/nested --candidate .cache/rows --pairs 6 --repeat 2 --output .cache/rows/recheck.json
```

The [binding tests](../tests/test_native_stream_bindings.py) and [warning tests](../tests/test_native_cold_path.py) cover runtime recovery and fallback. The independent studies are under `.cache/rows-study`, `.cache/cold-rows` and `.cache/unify-rows`. Cold samples are in `.cache/start-rows/rows-actual*.json`. The `.cache/rows` directory holds `summary.log`, `trace.log`, `timings.json`, `audit.log`, `paired.json`, `reverse.json`, `signatures.log`, `payloads.log`, `engine.log`, `host.log`, `hostbuild.log`, `package.log` and `fields.log`.

Archive SHA-256 is `a4d587ea22be831a33fd52028378ba1a0e1c946840402495aa25d0ebf885f710`. Launcher SHA-256 is `774fc82d7603074e15b74f6e7a0ef2147f3727aef52fd3088fcff136cf039996`.

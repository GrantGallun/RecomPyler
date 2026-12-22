# Native coverage loop and private generator functions

The worker now reuses native code on 90 of 90 generated stream cases, up from 26. The independent application panel remains at 145 of 159. These counts measure different things. The stream cases vary the spelling and use of one computation. They do not measure the fraction of Python that compiles.

## Reproduce the comparison

Use stock CPython 3.14.4 on Windows x64, two trusted portable releases, and the checked application fixtures. Each release directory contains one `final/*/recompyler.exe`. Use distinct directories. Panel verification also needs the baseline's `all_apps.json` and `parity/work.json` and refreshes those files in the candidate after validation.

```powershell
py -3.14 -I -B -u tools/kernel_lab/native_coverage_loop.py `
  --baseline .cache/slotguard --candidate .cache/streamloop `
  --contexts --rounds 4 --steady 3 --size 100003 `
  --corpus .cache/parity-1215/fixtures --verify-panel `
  --extra tools/kernel_lab/coverage_examples/square_total.py `
  --extra .cache/parity-1215/fixtures/nqueens.py `
  --extra .cache/parity-1215/fixtures/tree.py `
  --output .cache/streamloop/coverage.json
```

For a quick pass omit `--verify-panel` and the three `--extra` options. The default matrix has 56 cases. `--contexts` adds 34 more. The driver executes each extra script with normal user permissions and no arguments. Use trusted, deterministic, self-contained scripts with nonempty stdout and no stderr. The corpus scan only reads syntax unless panel verification is requested.

## How to use the loop

1. Use the same release on both sides for an initial scan without panel verification. Read `remaining_ms`, the sum of case medians per family. External files rank individually. This is time exposed to fallback, not an estimate of savings. Use the same set and frequency of cases for comparisons.
2. Inspect the candidate plan, invoked operations, source digest and actual worker routes in each row. Look up examples by syntax or call spelling in `examples`. With a verified panel, `panel_features` ranks features present in at least two fallback programs and overrepresented relative to the panel. The score is fallback count times fallback fraction among programs with that feature. Dead code and harness functions count. A feature like `perf_counter()` appearing in a benchmark definition does not mean that call ran.
3. Reduce a suspect case, add positive and negative tests, and implement the shared compiler rule. The loop automates discovery, comparison and ranking. A developer still reviews and changes the compiler. Add new forms to `programs()` with an equivalent inline control, or pass independent programs using `--extra`.
4. Build the candidate separately and rerun the same comparison. The command fails on a CPython mismatch, differing generated controls, a lost native route or a failed panel audit. Read cold and warm medians, the number of warm wins and individual trials. Timing noise alone does not fail a run. Recheck a second input size before using a candidate as a baseline.

## What changed

The [standalone planner](../tools/_native_run.py) calls a [private stream pass](../src/recompyler/_native_named_streams.py). It constructs an equivalent generator expression only when it can account for the producer's uses. The existing backend still checks operand types, sequence lifetimes, arithmetic and consumers. The original program remains available on a miss.

The pass supports simple numeric yields over ranges and sequence parameters, nested numeric filters, returned generator expressions, direct delegation and one forwarding layer. A single-use local can feed the next return or loop. Fixed positional and ordered keyword arguments must be integer literals or stable bindings. Fresh iteration names prevent capture. Shadowing, unsupported calls, escaping generators, repeated reads, skipped consumers and unproven binding order remain guarded. General suspended frames, recursive trees, arbitrary generator mutation, and iterator protocols such as `send` and `throw` remain outside this rule.

## Results

The [final report](../.cache/streamloop/coverage.json) covers 93 programs and 3,720 checked requests. Four rounds alternated build order with new workers and caches. Cold includes worker startup and the first request. The second request allows installation. The next three include transport and execution. Each program uses the median across rounds of the within-round medians. The table reports medians across newly admitted programs in each row, in milliseconds. Runs shared this Windows host with other work. The large warm changes include avoiding child-process startup. They do not measure isolated loop speed or ordinary CLI performance.

| New cases | Count | Slotguard cold | Streamloop cold | Slotguard warm | Streamloop warm |
|---|---:|---:|---:|---:|---:|
| Named yield | 8 | 45.39 | 40.68 | 35.859 | 0.484 |
| Returned expression | 8 | 46.54 | 41.37 | 36.271 | 0.499 |
| Delegated expression | 8 | 43.52 | 39.50 | 35.633 | 0.477 |
| Forwarded producer | 8 | 45.10 | 40.04 | 36.014 | 0.474 |
| Single-use local | 8 | 50.93 | 45.60 | 36.594 | 0.475 |
| Main guard | 5 | 45.17 | 41.07 | 35.474 | 0.451 |
| Module setup | 5 | 46.07 | 40.79 | 35.529 | 0.467 |
| List input | 5 | 47.03 | 42.98 | 37.269 | 0.497 |
| Tuple input | 5 | 46.12 | 41.56 | 37.519 | 0.484 |
| Stored reduction | 4 | 42.79 | 41.63 | 33.166 | 0.466 |
| [Sum of squares](../tools/kernel_lab/coverage_examples/square_total.py) | 1 | 39.54 | 40.35 | 30.502 | 0.326 |

The square example adapts the iterator exercise from [Python Preliminaries](https://ggbaker.ca/732/content/python.html) and prints the stored answer. It is separate from the generated matrix. N-Queens and tree used children on every request in both releases. The application [audit](../.cache/streamloop/audit.log) matched 477 outputs, retained 168 function records and passed 114 checks.

All 64 new generated cases improved on repeat. The median went from 35.882 to 0.475 ms. Nine got slower on the first request. The 26 native controls moved from 0.482 to 0.478 ms on repeat with only 15 wins. At [size 19](../.cache/streamloop/size19.json), one exploratory round retained all 90 routes. Cold median among the new cases increased from 38.32 to 39.46 ms.

Intermediate comparisons isolated [six direct reductions](../.cache/streamloop/round1.json), [24 more reductions](../.cache/streamloop/g2perf.json) and [ten explicit loops including early exit](../.cache/streamloop/g3perf.json). Their new cases went from 34.54 to 0.50, 36.35 to 0.50 and 34.39 to 0.42 ms on repeat respectively. The [next build](../.cache/streamloop/overall.json) gained 60 generated cases cumulatively before the stored-result work.

## Verification and open work

The [focused suite](../.cache/streamloop/target.log) passed 218 tests. It includes changed arguments and recovery after a late division by zero. Broader checks exposed three failures also reproduced before this change. The [route expectations](../.cache/streamloop/baseverify.log) require a declined copy before mutation and child fallback for a 500-element mixed result. The [JSON journal test](../.cache/streamloop/json-baseline.log) expects 32 native entries and observed zero. Keep these separate from the pinned worker audit.

Next isolate recursive delegation in tree and multi-yield producer state in N-Queens. Both require more than the immediate consumption rule. Tree's first rejected stage is module admission and N-Queens first declines at the driver. Recheck the next rejection after each fix. Keep a separate count of native work completed inside a child.


## Follow-up on the 14 application misses

The [opcode and application comparison](NATIVE-OPCODE-COVERAGE.md) adds six worker routes including both N-Queens programs and tree. Use `--verify-panel --fallback-panel` to benchmark the baseline misses automatically. The earlier 145 count above describes the generator build.

The [cross-corpus operation matrix](NATIVE-OPERATION-MATRIX-2026-12-22.md) adds operand observations, immediate EXE-only starts, worker histories and changing-input comparisons. The earlier stream cases do not exercise every combination of helper call, declaration order and consumer. Keep the original cases as controls.

[Streams89](NATIVE-STREAM-CALLS-2026-12-22.md) adds a [bounded generator grid](../tools/kernel_lab/native_stream_grid.py) over seven producer and declaration arrangements, two range directions, three expressions, three predicates and eight consumers. Use the same four argv values for every program. Report accepted recipes, actual worker reuse, EXE-only startup and whole-process measurements separately.

[Helpers91](NATIVE-STREAM-HELPERS-2026-12-22.md) added a [separate sweep](../.cache/helpers91b/checks.py) of six local helper families, three generator forms, two call positions and four consumers. Keep module input before and after declarations as separate tests. Include partial consumption and late failures followed by recovery. For CLI diagnostics compare against a stock subprocess because a caught exception can omit interpreter suggestions. Keep that comparison distinct from exact traceback equivalence.

[Rows92](NATIVE-SOURCE-ROWS-2026-12-22.md) combines [168 independent row programs](../.cache/rows92b/variants.py) with 196 requests on boundaries and state changes. Keep observations of executable-only launches with an empty cache separate from worker reuse. Test both sides of the repetition limit, impossible allocation, late failure and successful recovery. Compare the actual worker routes against separate launches. The [reader trace](../.cache/rows92b/stops.py) separates lexical refusals from parser stops.

[Strides93](NATIVE-SOURCE-STRIDES-2026-12-22.md) adds a [signed slice sweep](../.cache/strides93/stridechecks.py) over four parents, six slice forms and six consumers with 64 inputs each. Separate [binding checks](../.cache/strides93/bindings.py) validate failed reads before import, delayed calls, shadowing and recovery. Compare original source identities even when an offline test has predicted a route improvement using modified input.

[Collections94](NATIVE-SOURCE-COLLECTIONS-2026-12-22.md) checks [72 collection programs](../.cache/collections94/collectionchecks.py) with 48 inputs per program. Include supported boolean elements, empty views, repeated keys, nesting and reuse beyond four allocation sites. Exercise [late failures](../.cache/collections94/late.py) before a subsequent successful cached request. Compare packaged diagnostics and require no partial output in isolation. For small repeat changes compare alternating process pairs with [resident requests](../.cache/collections94/bytecost.py).

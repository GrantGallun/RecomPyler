# Python operation coverage after Views87

December 22, 2026 · [Verified release](NATIVE-SOURCE-VIEWS-2026-12-21.md) · SHA-256 0bb46a784c4ee1df935f8e040e4a2674d7e7df0af43edc0d7945e6f2ff493b1f

## Decision

Keep the 159 applications as a regression set. Expand the discovery set in two directions. Find complete upstream programs that exercise gaps and systematically vary the contexts of each operation. The first compiler priority is shared reasoning about when a private call is safe inside an iteration. The evidence below shows why an operation-by-operation count alone would miss it.

## Execution evidence

The [matrix](../tools/kernel_lab/native_operation_matrix.py) combines the existing [stock instruction recorder](../tools/kernel_lab/native_opcode_panel.py), [worker history check](../tools/kernel_lab/native_coverage_loop.py), [Whole51 manifests](whole51.md) and [Whole46 plan inspection](whole46.md). The [integration record](NATIVE-SHIFT-AND-INTEGRATION-2026-12-21.md) describes the reviewed changes already included in this release. No historical patch was reapplied.

The 51 targets are the [historical bytecode investigation](native-bytecode-evidence.json). Stock Python records executed instruction sites, including nested code objects. A program counts once per operation. The matrix also indexes operand spellings when available. Observing a site in Python does not establish which instructions the compiler emitted. A native program can specialize or eliminate that site. Reuse requires a successful first or second native request followed by continued reuse. A bare start requires an isolated executable, empty cache, correct output and a successful source plan.

| Corpus | Programs | Worker reuse | EXE alone on empty cache | Historical targets observed |
|---|---:|---:|---:|---:|
| Pinned applications | 159 | 159 | 20 | 14 |
| Complete upstream scripts | 32 | 32 | 0 | 30 |
| Union of these sets | 191 | 191 | 20 | 31 |

[Two runs](../.cache/rows88/expanded_summary.log) matched on source and output digests, sites, worker routes, EXE-only outcomes and available plan details for all 191 programs. The union observed 93 distinct stock opcode names overall. LOAD_FROM_DICT_OR_GLOBALS in widgets contributes the one additional historical target outside the upstream set. The earlier list of 21 still describes gaps in that upstream set. Of the 24 Whole46 plans, 11 emitted integer binary arithmetic and six had fully fixed output. Neither number proves support for new inputs. No throughput claim follows from this diagnostic.

## Generated combinations

Eight functions, four drivers and two input modes give 64 cases. The literal binding is seven. The variable binding reads the same initial value from sys.argv and then changes to 11, 4 and 13 in the same worker. All 256 requests matched stock stdout, exit success and empty stderr. All variable cases produced multiple distinct answers. Sites in this group describe the initial input only. [Full data](../.cache/rows88/expanded.json) and [tests](../tests/test_native_operation_matrix.py) are available.

Each cell gives worker reuse with the fixed binding and with changed inputs, in that order. The generated cases below are discovery tests. They never count as upstream evidence.

| Function body | Call | Explicit loop | Inline generator | Named generator |
|---|---|---|---|---|
| Arithmetic | Both | Both | Both | Neither |
| Delete a local | Both | Both | Both | Neither |
| Bitwise invert | Both | Both | Both | Neither |
| Match a mapping | Neither | Neither | Neither | Neither |
| Construct rows and take length | Both | Both | Both | Neither |
| Match a sequence | Fixed only | Fixed only | Neither | Neither |
| Slice and sum | Both | Both | Both | Neither |
| Extended unpacking | Both | Both | Both | Neither |

Fixed inputs reached reuse on 20 of 32, variable inputs on 18 of 32. Four fixed cases and zero variable cases started with a bare EXE. The variable driver places the sys import after the function declaration, which the source reader currently declines. This does not establish that argument-dependent code in general needs the runtime. Six more historical targets were observed only in generated examples here, including MATCH_MAPPING and MATCH_KEYS, whose programs required a child every time.

## Isolating two independent gates

A [follow-up experiment](../.cache/rows88/ablation.py) varied arithmetic versus inversion, direct expressions versus private calls, argument binding, the order of declarations and setup, and an optional wrapper. [All 160 requests](../.cache/rows88/ablation.log) from 40 distinct scripts returned the expected values.

* With all declarations first, eight of eight named cases yielding an arithmetic expression reused, including the wrapper cases. Replacing the expression with a call to a private function dropped reuse to zero of eight.
* Moving the input assignment above the generator declaration stopped all 16 named cases, including those with the expression written directly.
* Eight inline controls reused. These controls include both expressions and private calls.

The [named stream planner](../src/recompyler/_native_named_streams.py) requires the yielded expression to pass [numeric_expression](../src/recompyler/_native_tree.py). Arbitrary calls can raise StopIteration and observe evaluation order. Prove a closed private arithmetic body, exact bindings and evaluation count before normalizing it. Keep general calls and generator exception behavior guarded. Analyze declaration order separately. Only allow setup whose effects and binding dependencies are proven safe at its original position.

## Expansion and acceptance

1. Use the same binding, ownership, iteration and fallback rules across frontends. Start with the pure helper case above. Preserve exception identity, order, generator laziness and any visible state. Continue to check mapping and sequence patterns separately.
2. Enumerate each bounded matrix exhaustively. Vary type, producer, consumer, binding, scope, aliasing, empty inputs and failure timing. Keep a set of independently selected upstream programs outside discovery. Preserve failures as regressions after fixing them.
3. Require changed-input evidence for general execution. Record fixed output, specialization, actual runtime work and interpreter-free startup separately. Measure stock, bundled Python and prior releases for cold, repeat, worker and process-tree time. Retain gains only after checking the independent programs and existing semantics.
4. Continue the [nested sequence investigation](../.cache/rows88/base.log) with the shared iteration work. Of 31 inputs selected by syntax, 16 stopped at an inner closing parenthesis, ten at a for token and five failed lexing. These are first observations only. The next barrier may be elsewhere.

## Reproduction

Use stock CPython 3.14 with the existing trusted, hash-pinned sources and matching release. Choose a new output path each run. The matrix does not download code.

```powershell
python -I -B tools/kernel_lab/native_operation_matrix.py --release .cache/views87b --fixtures .cache/parity-1215/fixtures --whole51 .cache/join51/programs --whole46 ../whole46-lab/.cache/programs --output .cache/rows88/replay.json
```

The [16 focused tests](../.cache/rows88/tests.log) cover the matrix and coverage loop. The first invocation could not access the default pytest temporary directory, so the final run used a fresh private directory. The release remains Views87. This checkpoint changes only development tools, tests and notes.

## Follow-up

[Streams89](NATIVE-STREAM-CALLS-2026-12-22.md) moved arithmetic and inversion under both named drivers to reuse, for 42 of 64 combinations. The 191 original observations held. A [separate bounded grid](../tools/kernel_lab/native_stream_grid.py) covers 1,008 numeric stream contexts. The earlier tables remain the Views87 baseline.

[Returns90](NATIVE-OPTIONAL-RETURNS-2026-12-22.md) reached 26 fixed and 26 changing-input cases. All 12 remaining misses are named generators. Half stop at the arithmetic helper proof alone in an offline diagnostic. Deletion and match also trigger a separate scope exclusion. No hypothetical plans were executed.

[Helpers91](NATIVE-STREAM-HELPERS-2026-12-22.md) reached 32 fixed and 32 variable scripts with reuse. The six additional cases in each group combine named generators with unpacking, deletion, sequence or mapping patterns, slicing and nested construction. All 256 answers matched stock. Four fixed and zero variable scripts ran with the executable alone on first use. The 191 original histories held. [Full matrix](../.cache/helpers91b/expanded.json) SHA-256 `e80347f8b46c8c6217e52235c2e9b2e78296e17153ca05946a5b6c6b5c135e9d`.

[Rows92](NATIVE-SOURCE-ROWS-2026-12-22.md) raised fixed executable-only starts from four to nine through inline arithmetic and slicing plus three nested row contexts. Variable and upstream starts remained zero. Eleven pinned cases newly started without Python. All 256 mixed answers matched stock. [Matrix](../.cache/rows92b/expanded.json) SHA-256 `bc081c101c30323c35b6588b7130d619c94716ee51e39f10b88905cdef42f2a9`. A separate [import placement experiment](../.cache/rows92b/order.log) enabled the corresponding nine variable programs with a leading sys import.

[Strides93](NATIVE-SOURCE-STRIDES-2026-12-22.md) enabled the nine original changing-input scripts predicted by the import placement experiment. The reader now handles the module import at its actual position. Five pinned starts also changed. All 255 source hashes, inputs, answers and operation observations were checked against Rows92. [Full matrix](../.cache/strides93/expanded.json) SHA-256 `472805140828c5c7c3a3decdf5446e817ed95e5544d7e00b71a213ddfeced4db`.

[Collections94](NATIVE-SOURCE-COLLECTIONS-2026-12-22.md) moved seven pinned programs to native first request with an empty cache, taking the total to 43. All 255 sources, observed operations, inputs and answers matched Strides93. No other histories changed. [Full matrix](../.cache/collections94/expanded.json) SHA-256 `19a08dabec6824ba6a5fda6be2233083cc17762b37695493c3b73ab97f8ce085`. Private set construction through a builtin provides no evidence for arbitrary set literals or user hash callbacks.

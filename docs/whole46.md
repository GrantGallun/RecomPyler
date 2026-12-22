# Whole programs exercising the remaining 46 bytecodes

The Join51 control ran all 24 scripts in Python on every request. The candidate reached native reuse for every script. Stock 3.14 instruction monitoring and the candidate's packaged compiler both saw 25 of the 46 targets. Including the earlier five, this leaves 21 without a complete-program witness in these two batches.

The suite includes the binary-tree merge and knapsack implementations from The Algorithms, 21 standalone educational programs from Real Python and one generator example from Fluent Python. Each benchmark runs the entire published file with its original inputs, guard and output. No driver is appended. The links below identify exact commits. [Source hashes](../tools/kernel_lab/whole46.json) and [raw measurements](whole46-evidence.json) are included.

## Computation and output

All times in this table are microseconds per execution. Python runs a precompiled module with fresh globals and prints into memory. Native entry excludes formatting. Native with output includes the same entry plus in-memory rendering. The ratio divides Python by native with output. Neither side includes launcher startup, parsing, planning, worker transport or terminal I/O.

The arithmetic column counts emitted integer operations in the recipe. The fields column counts scalar fields rendered at runtime. Eleven programs emit integer arithmetic. The other thirteen resolve their work during planning. Six use fully fixed output, including the indenter whose integer operations feed a statically known string. Even with arithmetic, branches and container layouts can be specialized to the fixed inputs. These ratios describe resident execution of short, closed programs. They cannot predict speedups for arbitrary inputs.

| Complete source | Arithmetic | Fields | Python | Native entry | Native with output | Ratio |
|---|---:|---:|---:|---:|---:|---:|
| [Knapsack and reconstruction](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/dynamic_programming/knapsack.py) | 36 | 5 | 12.100 | 0.0179 | 0.2004 | 60.37x |
| [Merge two binary trees](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/data_structures/binary_tree/merge_two_binary_trees.py) | 3 | 12 | 9.500 | 0.0033 | 0.4516 | 21.04x |
| [Conditional powers](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-set-comprehension/complex_expression.py) | 60 | 12 | 2.600 | 0.0137 | 0.5548 | 4.69x |
| [Unique squares in a matrix](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-set-comprehension/matrix.py) | 32 | 9 | 1.200 | 0.0076 | 0.3408 | 3.52x |
| [Square and cube dimensions](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-super/single_inheritance.py) | 4 | 3 | 10.650 | 0.0032 | 0.0999 | 106.60x |
| [Sum variadic arguments](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-kwargs-and-args/sum_integers_args_3.py) | 9 | 1 | 0.900 | 0.0042 | 0.0372 | 24.19x |
| [Delegate successive yields](https://github.com/fluentpython/example-code-2e/blob/cf3161ca006b106bfc0ba698e9135e9cdfb51e55/17-it-generator/yield_delegate_fix.py) | 3 | 3 | 1.250 | 0.0031 | 0.1140 | 10.96x |
| [Nested markup indentation](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-with-statement/indenter.py) | 6 | 0 | 4.950 | 0.0033 | 0.0340 | 145.45x |
| [Callable power object](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-313/repl/power_factory.py) | 3 | 1 | 3.450 | 0.0036 | 0.0388 | 88.88x |
| [Count grouped exceptions](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-multiple-exceptions/catch_all.py) | 1 | 3 | 3.100 | 0.0033 | 0.1492 | 20.78x |
| [Count the first exception](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-multiple-exceptions/catch_first_only.py) | 1 | 3 | 1.200 | 0.0029 | 0.1377 | 8.71x |
| [Produce prices](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/iterate-through-dictionary-python/iterate-unpacking.py) | 0 | 0 | 2.100 | 0.0027 | 0.0733 | 28.65x |
| [Animal inventory](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/iterate-through-dictionary-python/iterate-upacking-duplicate.py) | 0 | 4 | 1.750 | 0.0027 | 0.1786 | 9.80x |
| [Pop dictionary items](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/iterate-through-dictionary-python/remove-popitem.py) | 0 | 4 | 2.700 | 0.0037 | 0.2700 | 10.00x |
| [Validate a rectangle](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-class-constructor/rectangle.py) | 0 | 3 | 4.400 | 0.0028 | 0.1080 | 40.76x |
| [Unpack named arguments](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-function/unpacking.py) | 0 | 3 | 2.250 | 0.0029 | 0.1904 | 11.82x |
| [Extract a list body](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-kwargs-and-args/extract_list_body.py) | 0 | 6 | 0.900 | 0.0029 | 0.2017 | 4.46x |
| [Forward editor settings](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-kwargs-and-args/forward_kwargs.py) | 0 | 1 | 1.200 | 0.0027 | 0.0647 | 18.53x |
| [Merge dictionaries](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-kwargs-and-args/merging_dicts.py) | 0 | 4 | 0.800 | 0.0029 | 0.1649 | 4.85x |
| [Delete fruit by index](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-lists-tuples/remove_items.py) | 0 | 0 | 0.900 | 0.0027 | 0.0279 | 32.28x |
| [Container truth values](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-operators-expressions/boolean_context.py) | 0 | 0 | 2.500 | 0.0027 | 0.1097 | 22.80x |
| [Split exception groups](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-raise-exception/group.py) | 0 | 0 | 3.450 | 0.0027 | 0.0321 | 107.38x |
| [Lazy global binding](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-scope-legb-rule/lazy_global.py) | 0 | 1 | 0.500 | 0.0027 | 0.0344 | 14.52x |
| [Handle a context error](https://github.com/realpython/materials/blob/1746e07c71947fa83656a0929bbf3d60cc4a1151/python-with-statement/exc_handling.py) | 0 | 0 | 4.200 | 0.0027 | 0.0683 | 61.48x |

The bundled control interpreter runs with `-I -B -S`. Each round discards a warm-up and checks 101 timed executions against stock output. The probe rebuilds a disposable ABI-checked launcher. QueryPerformanceCounter times batches of 512 invocations and 512 invocations with rendering on the same prepared image and scalar frame. The probe returns the last rendered result for comparison. Timers exclude the child and first worker invocation. Native code uses already initialized storage, while Python builds globals and classes as directed by the program. The sink adds the final newline outside the native timer. No timer cost is subtracted. Four rounds alternate sides, with four timed probe batches per round. Medians use each round's median.

## Uninstrumented request latency

Milliseconds per worker request. Cold starts a fresh worker with an empty application cache. It includes planning and execution. Repeat measures the complete warm request including any fallback child startup. No cold and warm subtraction is used.

| Program | Cold control | Cold candidate | Repeat control | Repeat candidate |
|---|---:|---:|---:|---:|
| Knapsack and reconstruction | 46.716 | 51.077 | 37.010 | 0.292 |
| Merge two binary trees | 40.530 | 42.053 | 30.487 | 0.419 |
| Conditional powers | 42.538 | 42.974 | 29.016 | 0.287 |
| Unique squares in a matrix | 40.597 | 39.326 | 28.254 | 0.283 |
| Square and cube dimensions | 39.721 | 42.505 | 29.406 | 0.304 |
| Sum variadic arguments | 42.681 | 41.503 | 30.879 | 0.293 |
| Delegate successive yields | 41.026 | 38.627 | 27.719 | 0.288 |
| Nested markup indentation | 40.081 | 37.837 | 30.474 | 0.274 |
| Callable power object | 36.324 | 41.466 | 28.821 | 0.290 |
| Count grouped exceptions | 46.988 | 41.852 | 29.665 | 0.292 |
| Count the first exception | 44.636 | 45.511 | 32.149 | 0.307 |
| Produce prices | 37.209 | 38.908 | 26.745 | 0.281 |
| Animal inventory | 40.978 | 46.477 | 29.785 | 0.316 |
| Pop dictionary items | 40.862 | 62.168 | 34.163 | 0.332 |
| Validate a rectangle | 38.051 | 39.981 | 27.724 | 0.284 |
| Unpack named arguments | 39.439 | 41.847 | 30.855 | 0.285 |
| Extract a list body | 43.404 | 40.029 | 28.681 | 0.290 |
| Forward editor settings | 40.343 | 41.804 | 29.302 | 0.288 |
| Merge dictionaries | 40.645 | 42.566 | 28.291 | 0.299 |
| Delete fruit by index | 38.350 | 45.811 | 29.898 | 0.287 |
| Container truth values | 37.795 | 41.208 | 29.392 | 0.279 |
| Split exception groups | 49.752 | 43.554 | 28.728 | 0.286 |
| Lazy global binding | 46.662 | 57.356 | 29.750 | 0.288 |
| Handle a context error | 39.284 | 40.481 | 27.528 | 0.289 |

The median of script medians moved from 40.621 to 41.850 ms cold and 29.399 to 0.289 ms on repeats. Only 7 cold medians improved, with 32 of 96 paired cold wins. Repeat medians improved on 24 programs with 96 of 96 paired wins. Process avoidance dominates these short repeat timings. The extra planning work can make a first run slower.

All 1,152 ordinary responses matched stock. Each round used a fresh cache. The control produced six child responses. The candidate produced a child response, a native response and four reused responses. The disposable probe also checked 576 responses. This is a focused opt-in native experiment. Ordinary training and default launch policy are unchanged.

## Executed target instructions

Each target below was reached by stock CPython and dispatched during lowering of the packaged program. The harness also compares the resulting recipe with the one produced by the standalone planner. A bytecode may be incidental to the original decline.

| Complete program | Matched targets |
|---|---|
| Knapsack and reconstruction | `BUILD_SET`, `STORE_GLOBAL` |
| Merge two binary trees | `LOAD_BUILD_CLASS` |
| Conditional powers | `BUILD_SET`, `SET_ADD` |
| Unique squares in a matrix | `BUILD_SET`, `SET_ADD` |
| Square and cube dimensions | `LOAD_BUILD_CLASS`, `LOAD_LOCALS`, `LOAD_SUPER_ATTR` |
| Sum variadic arguments | `CALL_FUNCTION_EX`, `CALL_INTRINSIC_1` |
| Delegate successive yields | `END_SEND`, `GET_YIELD_FROM_ITER`, `SEND` |
| Nested markup indentation | `LOAD_BUILD_CLASS`, `LOAD_LOCALS`, `LOAD_SPECIAL` |
| Callable power object | `LOAD_BUILD_CLASS`, `LOAD_LOCALS` |
| Count grouped exceptions | `CALL_INTRINSIC_2`, `CHECK_EG_MATCH`, `POP_EXCEPT`, `PUSH_EXC_INFO`, `RAISE_VARARGS` |
| Count the first exception | `CHECK_EXC_MATCH`, `POP_EXCEPT`, `PUSH_EXC_INFO`, `RAISE_VARARGS` |
| Produce prices | `DICT_UPDATE` |
| Animal inventory | `DICT_UPDATE` |
| Pop dictionary items | `CHECK_EXC_MATCH`, `POP_EXCEPT`, `PUSH_EXC_INFO` |
| Validate a rectangle | `CHECK_EXC_MATCH`, `DELETE_NAME`, `LOAD_BUILD_CLASS`, `LOAD_LOCALS`, `POP_EXCEPT`, `PUSH_EXC_INFO`, `RAISE_VARARGS` |
| Unpack named arguments | `CALL_FUNCTION_EX`, `DICT_MERGE` |
| Extract a list body | `UNPACK_EX` |
| Forward editor settings | `CALL_FUNCTION_EX`, `DICT_MERGE` |
| Merge dictionaries | `DICT_UPDATE` |
| Delete fruit by index | `DELETE_SUBSCR` |
| Container truth values | `BUILD_SET`, `SET_UPDATE` |
| Split exception groups | `CALL_INTRINSIC_2`, `CHECK_EG_MATCH`, `CHECK_EXC_MATCH`, `POP_EXCEPT`, `PUSH_EXC_INFO`, `RAISE_VARARGS` |
| Lazy global binding | `STORE_GLOBAL` |
| Handle a context error | `LOAD_BUILD_CLASS`, `LOAD_LOCALS`, `LOAD_SPECIAL`, `POP_EXCEPT`, `PUSH_EXC_INFO`, `WITH_EXCEPT_START` |

### Remaining complete-program witnesses

`BUILD_INTERPOLATION`, `BUILD_TEMPLATE`, `CLEANUP_THROW`, `DELETE_ATTR`, `DELETE_DEREF`, `DELETE_FAST`, `DELETE_GLOBAL`, `END_ASYNC_FOR`, `GET_AITER`, `GET_ANEXT`, `GET_AWAITABLE`, `GET_LEN`, `LOAD_FROM_DICT_OR_DEREF`, `LOAD_FROM_DICT_OR_GLOBALS`, `MATCH_CLASS`, `MATCH_KEYS`, `MATCH_MAPPING`, `MATCH_SEQUENCE`, `RERAISE`, `SETUP_ANNOTATIONS`, `UNARY_INVERT`.

The earlier closed-frame and opcode controls remain separate. The counts here are program evidence for particular paths. They do not establish that every use of an instruction is supported.

## Implementation and limits

The new path runs after existing planning declines. It follows bounded bytecode in closed, multi-statement scripts, with one immutable word per computed integer and checked fallback before any output is published. It handles inherited methods, recursive calls, argument unpacking, exact containers, small iteration spaces, synchronous generator delegation, selected exception paths and context managers. Integer sets retain the producing slot for each distinct value. Multiple print sites preserve source order in a bounded output record. The launcher also accepts a nonempty validated literal-only record.

Unresolved inputs, arbitrary imports, unsupported object hooks, unsound generator cleanup, traceback observation, excessive work and unrepresentable output retain fallback. The future-annotations tree program additionally requires validation of its standard-library provider. Neither benchmark names nor expected answers are used by the compiler.

## Checks

The packaged candidate passed 1,048 targeted tests. Separate CLI checks confirmed `native-cold` followed by two `native-run` results for each script, with all 72 outputs matching stock. Eighty prior workloads retained native reuse across 240 responses. They include 37 instruction controls, 19 earlier real cases, 16 closed-frame drivers and the eight programs from Whole 51. None is counted toward this batch.

## Reproduction

Use Windows, stock CPython 3.14.4, the PGO fork, MSVC and a matching candidate checkout. The benchmark downloads missing Git blobs only with `--fetch` and checks hashes before running them. Both builds need their original ZIP and unpacked directory in `final`.

```powershell
py -3.14 -I -B tools/kernel_lab/whole46.py --programs .cache/programs --fetch --baseline .cache/before --candidate .cache/candidate --rounds 4 --steady 4 --output .cache/whole46.json
```

* Historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602` with uncommitted work. The private snapshot matched all 292 packaged Join51 sources.
* Verified Join51 control ZIP `d3622a214bba69bf23353f15788003ca924073f3e392eb4a4c83f91799fff758`.
* Private candidate ZIP `60d927f45682b144cfd834af681e2da6c4b03e21bb210fdd810dbb97fa418dcc`.

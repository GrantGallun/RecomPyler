# Standalone bytecode implementation log

The [direct stencil follow-up](DIRECT-STENCILS.md) adds original-bytecode handlers for the other 32 instructions. This report preserves the first pass and its original fallback baseline.

All 51 originally missing CPython 3.14.4 standalone instructions now have at least one measured native path. The compiler handles **19 directly in the stencil compiler**, translates **7** name and closure operations into checked local operations, and resolves **25** by analyzing a restricted source pattern before emitting native code. A successful case establishes support for that subset. Dynamic operations outside the proofs still need Python.

The [execution probe](../tools/kernel_lab/native_opcode_references.py) ran installed CPython code and observed each target instruction in the named function with instruction monitoring. This included the exception-group, yield-from and async-generator test programs. The probe runs separately from the compiler and timings. It selects the Python implementation of the LRU cache and exercises error branches deliberately. The [evidence file](native-bytecode-evidence.json) records the executed offsets, source locations, lowering method, workload and output hashes, and timing medians.

The [case runner](../tools/kernel_lab/native_opcode_cases.py) disassembles the corresponding source files and confirms each opcode also executes in a [reduced workload](../tools/kernel_lab/opcode_examples) on stock CPython. It times the same script on two RecomPyler builds and checks output against stock Python. Several instructions occur together in the same operation. Each of those groups has one timing.

## Results

All 37 workloads moved from a child process to native reuse. Across the staged comparisons, the median of the 37 repeat times fell from **47.894 ms to 0.501 ms**. The median per-workload speedup was **84.8×**. This includes avoiding child process startup. These numbers measure end-to-end worker requests for reduced programs. They do not estimate the cost of one instruction or the speed of an entire standard library module.

Median first-request time fell from 60.924 ms to 47.778 ms. Three first requests slowed down. Set expansion went from 69.259 to 78.271 ms, module name cleanup from 44.582 to 46.675 ms, and exception re-raising from 50.468 to 53.003 ms. Treat small cold differences cautiously given concurrent system load.

A separate [final comparison](../.cache/bytecodes01/opcodes51/all_cases.json) rechecked all 37 routes against the original baseline. The [application audit](../.cache/bytecodes01/opcodes51/audit.log) matched 477 outputs and retained 151 of 159 resident applications. All 168 ordinary native function records were unchanged and 114 additional checks passed. The [selected suite](../.cache/bytecodes01/verifiedsuite.log) passed all 1,725 tests. A [focused run](../.cache/bytecodes01/sharedsmoke.log) from the shared checkout passed 97 tests. The builds came from a private snapshot to isolate ongoing development in the shared checkout.

## Reproduce

Use a stock 3.14.4 installation with CPython's tests, IDLE and Tk support on Windows. The execution probe runs in a fresh isolated child and never installs packages. The case runner reads the CPython reference tree as data. Build releases into separate directories with `py -3.14 -B tools/build_release.py --out-dir <directory>/final`. The cache links are local build artifacts. The evidence JSON stays with this report.

```powershell
py -3.14 -I -B tools/kernel_lab/native_opcode_references.py --output .cache/bytecodes01/observed.json
py -3.14 -I -B tools/kernel_lab/native_opcode_cases.py --lib ../cpython-rp-pgo/Lib `
  --baseline .cache/bytecodes01/setbase --candidate .cache/bytecodes01/opcodes51 `
  --output .cache/bytecodes01/recheck.json
```

## Collection and call instructions

First eight instructions plus two dependencies. `DICT_MERGE` feeds `CALL_FUNCTION_EX`, and `MATCH_SEQUENCE` precedes `GET_LEN`. Each benchmark used four alternating rounds with a fresh cache and worker per side and three steady requests after the first two. All nine workloads switched from child to native reuse. Values are median milliseconds. The first request includes startup. Concurrent development and system load can affect elapsed time.

| Opcode | CPython witness | First before → after | Repeat before → after |
| --- | --- | ---: | ---: |
| [BUILD_SET](../tools/kernel_lab/opcode_examples/build_set.py) | [traceback.py](https://github.com/python/cpython/blob/v3.14.4/Lib/traceback.py#L603) | 74.215 → 59.280 | 56.158 → 1.837 |
| [SET_ADD](../tools/kernel_lab/opcode_examples/set_add.py) | [idlelib/multicall.py](https://github.com/python/cpython/blob/v3.14.4/Lib/idlelib/multicall.py#L137) | 76.877 → 56.578 | 63.470 → 2.977 |
| [SET_UPDATE](../tools/kernel_lab/opcode_examples/set_update.py) | [_pyio.py](https://github.com/python/cpython/blob/v3.14.4/Lib/_pyio.py#L21) | 69.259 → 78.271 | 55.829 → 3.152 |
| [DICT_MERGE](../tools/kernel_lab/opcode_examples/dict_merge.py) | [functools.py](https://github.com/python/cpython/blob/v3.14.4/Lib/functools.py#L621) | 70.900 → 55.362 | 56.339 → 4.370 |
| [DICT_UPDATE](../tools/kernel_lab/opcode_examples/dict_update.py) | [logging/__init__.py](https://github.com/python/cpython/blob/v3.14.4/Lib/logging/__init__.py#L1890) | 66.612 → 48.317 | 48.001 → 3.421 |
| [UNPACK_EX](../tools/kernel_lab/opcode_examples/unpack_ex.py) | [email/utils.py](https://github.com/python/cpython/blob/v3.14.4/Lib/email/utils.py#L319) | 64.761 → 55.218 | 52.151 → 5.403 |
| [GET_LEN, MATCH_SEQUENCE](../tools/kernel_lab/opcode_examples/get_len.py) | [_pyrepl/utils.py](https://github.com/python/cpython/blob/v3.14.4/Lib/_pyrepl/utils.py#L241) | 56.932 → 47.778 | 43.891 → 0.717 |
| [DELETE_SUBSCR](../tools/kernel_lab/opcode_examples/delete_subscr.py) | [argparse.py](https://github.com/python/cpython/blob/v3.14.4/Lib/argparse.py#L2427) | 65.567 → 48.857 | 52.055 → 2.280 |
| [CALL_FUNCTION_EX](../tools/kernel_lab/opcode_examples/call_function_ex.py) | [functools.py](https://github.com/python/cpython/blob/v3.14.4/Lib/functools.py#L621) | 66.190 → 48.577 | 55.690 → 0.501 |

The implementation in [the standalone lowerer](../src/recompyler/_stencil_compile.py) uses private integer sets with boolean equivalence. Set iteration order stays in Python. The dictionary path preserves insertion order and overwrites earlier values for displays. Calls reject duplicate, extra or missing keywords. Numeric values must have a consistent type. Positional expansion requires an exact numeric tuple and a closed helper. Sequence matches accept known sequence layouts. Starred unpacking checks bounds, snapshots values before stores and produces a fresh list. Deletion uses a checked indexed pop on a private numeric list.

The [comparison](../.cache/bytecodes01/seqops/cases.json) uses the same source snapshot for baseline and candidate except for the lowering changes. The [application audit](../.cache/bytecodes01/seqops/audit.log) retained 151 of 159 resident routes, matched 477 outputs and 168 ordinary function records and passed 114 checks. The [selected suite](../.cache/bytecodes01/wider.log) passed 1,460 tests with one skip. No application-specific rules were added.

## Names and closure cells

Only private script names can become checked locals. The module path retains namespace bytecodes through decoding and handles a final observation after cleanup. Global promotion requires a single invocation with no observer or recursive call. Deletion invalidates the binding. A missing read or second deletion restarts in Python. Closure cells may be rebound or cleared after immediate generator reductions. Stored generators keep the original semantics through fallback.

[Name comparisons](../.cache/bytecodes01/names/cases.json) use the collection release as baseline. [Cell comparisons](../.cache/bytecodes01/cells/cases.json) use the name release. The [combined audit](../.cache/bytecodes01/cells/audit.log) retained 151 native routes. All times are milliseconds from the isolated kernels. The name cleanup probe had a slower first request.

| Opcode | CPython witness | First before → after | Repeat before → after |
| --- | --- | ---: | ---: |
| [LOAD_NAME, STORE_NAME, DELETE_NAME](../tools/kernel_lab/opcode_examples/module_names.py) | [json/encoder.py](https://github.com/python/cpython/blob/v3.14.4/Lib/json/encoder.py#L7) | 44.582 → 46.675 | 33.438 → 0.803 |
| [STORE_GLOBAL, DELETE_GLOBAL](../tools/kernel_lab/opcode_examples/private_globals.py) | [tkinter/__init__.py](https://github.com/python/cpython/blob/v3.14.4/Lib/tkinter/__init__.py#L312) | 51.707 → 44.755 | 42.646 → 0.424 |
| [DELETE_FAST](../tools/kernel_lab/opcode_examples/delete_fast.py) | [concurrent/futures/_base.py](https://github.com/python/cpython/blob/v3.14.4/Lib/concurrent/futures/_base.py#L188) | 46.300 → 44.469 | 39.528 → 0.378 |
| [STORE_DEREF](../tools/kernel_lab/opcode_examples/store_deref.py) | [statistics.py](https://github.com/python/cpython/blob/v3.14.4/Lib/statistics.py#L1532) | 56.696 → 50.208 | 44.821 → 0.455 |
| [DELETE_DEREF](../tools/kernel_lab/opcode_examples/delete_deref.py) | [asyncio/staggered.py](https://github.com/python/cpython/blob/v3.14.4/Lib/asyncio/staggered.py#L179) | 50.112 → 43.331 | 38.472 → 0.438 |

## Class scope and annotations

The [class pass](../src/recompyler/_native_class_scope.py) handles five instructions by eliminating the unobservable class before stencil emission. These are source-level subsets. A general class object, metaclass or annotation evaluator would still need runtime support. The pass preserves evaluation order for numeric fields referencing enclosing parameters and earlier attributes. It proves the observed metadata size or builtin type identity without executing user annotations. Future imports require the existing provider checks. The ctypes case isolates the field assignments and excludes actual foreign calls. The benchmarks measure repeated creation and observation, so removing the class entirely can dominate the timings.

[Four comparisons](../.cache/bytecodes01/scopeops/cases.json) against the cell release. [Application checks](../.cache/bytecodes01/scopeops/audit.log) retained 151 resident programs and all 168 function records.

| Opcode | CPython witness | First before → after | Repeat before → after |
| --- | --- | ---: | ---: |
| [LOAD_LOCALS, LOAD_FROM_DICT_OR_DEREF](../tools/kernel_lab/opcode_examples/class_scope.py) | [ctypes/__init__.py](https://github.com/python/cpython/blob/v3.14.4/Lib/ctypes/__init__.py#L106) | 76.142 → 43.924 | 56.114 → 0.301 |
| [LOAD_FROM_DICT_OR_GLOBALS](../tools/kernel_lab/opcode_examples/annotation_scope.py) | [_colorize.py](https://github.com/python/cpython/blob/v3.14.4/Lib/_colorize.py#L217) | 64.151 → 41.017 | 56.259 → 0.323 |
| [SETUP_ANNOTATIONS](../tools/kernel_lab/opcode_examples/setup_annotations.py) | [_pyrepl/utils.py](https://github.com/python/cpython/blob/v3.14.4/Lib/_pyrepl/utils.py#L57) | 65.586 → 45.722 | 53.921 → 0.733 |
| [LOAD_BUILD_CLASS](../tools/kernel_lab/opcode_examples/load_build_class.py) | [ctypes/__init__.py](https://github.com/python/cpython/blob/v3.14.4/Lib/ctypes/__init__.py#L105) | 73.945 → 52.783 | 58.933 → 0.306 |

## Private classes and context protocols

The [protocol pass](../src/recompyler/_native_protocols.py) removes private list subclass delegation and context managers whose exit does no work. The stencil compiler tracks attribute presence on scalar records, including aliases, deletes and restores. A missing field takes the checked fallback. Arbitrary descriptors, MRO lookup and user cleanup remain in Python.

[Measurements](../.cache/bytecodes01/protocols/cases.json) against `scopeops`. [Application checks](../.cache/bytecodes01/protocols/audit.log).

| Opcode | CPython witness | First before → after | Repeat before → after |
| --- | --- | ---: | ---: |
| [LOAD_SUPER_ATTR](../tools/kernel_lab/opcode_examples/load_super_attr.py) | [email/header.py](https://github.com/python/cpython/blob/v3.14.4/Lib/email/header.py#L582) | 46.901 → 37.891 | 38.902 → 1.022 |
| [LOAD_SPECIAL](../tools/kernel_lab/opcode_examples/load_special.py) | [ensurepip/__init__.py](https://github.com/python/cpython/blob/v3.14.4/Lib/ensurepip/__init__.py#L55) | 56.085 → 39.690 | 39.147 → 0.327 |
| [DELETE_ATTR](../tools/kernel_lab/opcode_examples/delete_attr.py) | [optparse.py](https://github.com/python/cpython/blob/v3.14.4/Lib/optparse.py#L951) | 47.967 → 37.572 | 38.611 → 0.455 |

## Explicit exception paths

The [exception pass](../src/recompyler/_native_exceptions.py) converts locally caught, explicit builtin exceptions to control flow. It handles ordered matching, flat literal groups, inner and outer cleanup and propagation through a private transparent context. The exception group also exercises the PREP_RERAISE_STAR variant of CALL_INTRINSIC_2. Dynamic handlers, observable exceptions and escaping raises fall back. CPython’s exception-group test supplies the group witness. Missing source positions on synthetic cleanup instructions use the start of the function. RERAISE took longer on the first request.

[Measurements](../.cache/bytecodes01/caught/cases.json) against `protocols`. [Application checks](../.cache/bytecodes01/caught/audit.log).

| Opcode | CPython witness | First before → after | Repeat before → after |
| --- | --- | ---: | ---: |
| [CHECK_EG_MATCH, CALL_INTRINSIC_2](../tools/kernel_lab/opcode_examples/exception_group.py) | [test/test_except_star.py](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_except_star.py#L443) | 52.013 → 39.998 | 41.349 → 0.337 |
| [CHECK_EXC_MATCH, POP_EXCEPT, PUSH_EXC_INFO](../tools/kernel_lab/opcode_examples/mapping_get.py) | [_collections_abc.py](https://github.com/python/cpython/blob/v3.14.4/Lib/_collections_abc.py#L796) | 46.836 → 41.885 | 40.773 → 0.619 |
| [RAISE_VARARGS](../tools/kernel_lab/opcode_examples/raise_varargs.py) | [_collections_abc.py](https://github.com/python/cpython/blob/v3.14.4/Lib/_collections_abc.py#L790) | 51.447 → 45.992 | 41.430 → 0.459 |
| [RERAISE](../tools/kernel_lab/opcode_examples/reraise.py) | [fileinput.py](https://github.com/python/cpython/blob/v3.14.4/Lib/fileinput.py#L234) | 50.468 → 53.003 | 38.771 → 0.421 |
| [WITH_EXCEPT_START](../tools/kernel_lab/opcode_examples/with_except_start.py) | [contextlib.py](https://github.com/python/cpython/blob/v3.14.4/Lib/contextlib.py#L84) | 54.959 → 42.458 | 44.616 → 0.401 |

## Delegation and immediate async execution

The [stream pass](../src/recompyler/_native_immediate.py) handles the first element and early close of a proven nonempty range, full delegation of a sequence, and a private coroutine driven to completion with one send. The native loop consumes the underlying data directly. CPython’s yield-from and asynchronous generator test programs supply the rare close and async iteration witnesses. No general suspended-frame, cancellation, arbitrary throw or event loop support is implied.

[Measurements](../.cache/bytecodes01/immediate/cases.json) against `caught`. [Application checks](../.cache/bytecodes01/immediate/audit.log).

| Opcode | CPython witness | First before → after | Repeat before → after |
| --- | --- | ---: | ---: |
| [CLEANUP_THROW](../tools/kernel_lab/opcode_examples/cleanup_throw.py) | [test/test_yield_from.py](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_yield_from.py#L468) | 55.401 → 40.930 | 46.449 → 0.378 |
| [GET_YIELD_FROM_ITER, SEND, END_SEND](../tools/kernel_lab/opcode_examples/delegate.py) | [xml/etree/ElementPath.py](https://github.com/python/cpython/blob/v3.14.4/Lib/xml/etree/ElementPath.py#L180) | 47.960 → 42.744 | 38.068 → 0.605 |
| [GET_AITER, GET_ANEXT, END_ASYNC_FOR](../tools/kernel_lab/opcode_examples/async_for.py) | [test/test_asyncgen.py](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_asyncgen.py#L47) | 50.332 → 44.644 | 39.331 → 0.429 |
| [GET_AWAITABLE](../tools/kernel_lab/opcode_examples/await_value.py) | [asyncio/runners.py](https://github.com/python/cpython/blob/v3.14.4/Lib/asyncio/runners.py#L99) | 41.532 → 40.282 | 34.527 → 0.402 |

## Patterns, numeric operations, imports and templates

The [stencil compiler](../src/recompyler/_stencil_compile.py) recognizes scalar builtin class patterns and dictionary patterns with known key domains. Missing keys branch to the next case. Unary plus accepts exact numeric scalars and inversion accepts signed integers. Boolean inversion stays in Python to preserve its warning. Templates keep numeric interpolation values and literal metadata until an immediate projection. The [driver](../tools/_native_run.py) resolves aliased calls to approved functions in the built-in math provider. It rejects unused, shadowed and escaping aliases.

[Measurements](../.cache/bytecodes01/opcodes51/cases.json) against `immediate`. [Application checks](../.cache/bytecodes01/opcodes51/audit.log).

| Opcode | CPython witness | First before → after | Repeat before → after |
| --- | --- | ---: | ---: |
| [MATCH_CLASS](../tools/kernel_lab/opcode_examples/match_class.py) | [pdb.py](https://github.com/python/cpython/blob/v3.14.4/Lib/pdb.py#L3089) | 119.216 → 73.752 | 73.556 → 0.932 |
| [MATCH_KEYS, MATCH_MAPPING](../tools/kernel_lab/opcode_examples/match_keys.py) | [pdb.py](https://github.com/python/cpython/blob/v3.14.4/Lib/pdb.py#L3089) | 78.753 → 72.580 | 67.882 → 1.620 |
| [CALL_INTRINSIC_1](../tools/kernel_lab/opcode_examples/positive.py) | [numbers.py](https://github.com/python/cpython/blob/v3.14.4/Lib/numbers.py#L278) | 60.924 → 58.274 | 50.548 → 0.848 |
| [IMPORT_NAME](../tools/kernel_lab/opcode_examples/import_name.py) | [turtle.py](https://github.com/python/cpython/blob/v3.14.4/Lib/turtle.py#L101) | 75.469 → 67.248 | 47.894 → 1.374 |
| [IMPORT_FROM](../tools/kernel_lab/opcode_examples/import_from.py) | [random.py](https://github.com/python/cpython/blob/v3.14.4/Lib/random.py#L53) | 71.802 → 66.543 | 48.657 → 0.900 |
| [BUILD_INTERPOLATION, BUILD_TEMPLATE](../tools/kernel_lab/opcode_examples/template.py) | [string/templatelib.py](https://github.com/python/cpython/blob/v3.14.4/Lib/string/templatelib.py#L3) | 76.903 → 69.219 | 64.545 → 0.425 |
| [UNARY_INVERT](../tools/kernel_lab/opcode_examples/invert.py) | [multiprocessing/heap.py](https://github.com/python/cpython/blob/v3.14.4/Lib/multiprocessing/heap.py#L156) | 77.066 → 56.639 | 57.887 → 0.445 |

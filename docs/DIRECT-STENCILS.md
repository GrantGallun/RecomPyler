# Direct standalone stencil coverage for CPython 3.14.4

The [first pass](NATIVE-BYTECODE-IMPLEMENTATION.md) covered 19 instructions directly and handled 32 others through translation or source specialization. The 32 now have direct bytecode paths too. This report measures the same 21 workloads for those 32 instructions against the **already native** implementation. Some instructions occur together in one operation. Every time below belongs to the whole workload.

## What changed

* The [main stencil compiler](../src/recompyler/_stencil_compile.py) dispatches the original name, global and cell store/delete instructions. Its [flow analysis](../src/recompyler/_stencil_liveness.py) tracks binding presence on each edge. Inlined loops retain the correct function’s cell scope. The slots are private to a closed invocation.
* The [frame compiler](../src/recompyler/_stencil_frames.py) consumes original CPython code objects and emits scalar stencil rows, conditional branches, loop backedges, guards and returns. Private class dictionaries, known methods, exception state and suspension points are represented during compilation. No bytecode interpreter runs inside the emitted loop.
* Class construction supports closed numeric fields and restricted annotations. The class and protocol checks establish scope and escape conditions before code generation. A list subclass observed only through append and length can use an integer count. A context must have proven entry and exit behavior.
* Explicit builtin exceptions use the code object’s exception table. Ordered handlers, tuple matches, flat exception groups, cleanup and re-raising are supported for closed paths. Implicit faults restart in Python. The exception-group benchmark covers the `PREP_RERAISE_STAR` form of `CALL_INTRINSIC_2`.
* The generator and coroutine paths specialize a private range delegate, early close, single-pass async iteration or an immediate await. A loop over a range can consume its producer directly. No general scheduler, externally resumed coroutine, arbitrary throw or cancellation is supported.
* Import instructions resolve approved built-in math aliases in the module prologue. This produces binding information for the native call emitter. Future annotation imports retain the worker’s standard-library provider checks. Arbitrary module execution stays in Python.

These paths keep the previous source specializations available on decline. Ordinary Python handles anything that fails the remaining checks. The [dispatch audit](../tools/kernel_lab/direct_stencil_audit.py) loads each packaged planner in isolation and records handler visits, emitted recipe hashes, slot counts, row counts and native worker timings. The [evidence](direct-stencil-evidence.json) preserves all samples. The [original CPython witnesses](native-bytecode-evidence.json) identify each library or test function and its executed offsets.

## Benchmark method

Two portable builds came from the same private checkout snapshot, with the new compiler changes applied only to the candidate. Each side ran eight fresh workers per workload with alternating order and isolated caches. Every request matched stock output. The first request includes startup and preparation. The second is the first native request. The repeat result is the median of nine subsequent requests, then the median across eight rounds. A win means the candidate's repeat median was lower in that pair. System load varied during concurrent development. Small differences can reflect measurement noise.

## Results

The median first request across workloads moved from 52.54 to 51.13 ms. Median repeat time across workloads moved from 0.497 to 0.504 ms. Thirteen repeat medians fell and eight rose. Taking the median of the paired workload speed ratios yields 1.01×. The two summaries weight the timings differently and both point to little overall change.

Two repeat improvements held across all eight pairs. The private list length case ran 3.21× faster by avoiding allocation and appends. The mapping lookup ran 1.28× faster with direct comparisons against the small closed key set. The biggest repeat regression with changed native code was re-raising after cleanup, up 6.6% from 0.527 to 0.562 ms. Routine binding and import cases with identical recipe hashes measure the same emitted program. Differences in their repeat times do not establish a compiler gain.

Values are milliseconds. The final column shows how many paired repeat measurements improved. An equals sign in the recipe column means byte-identical output. Otherwise the two numbers are the native instruction counts before and after.

| Workload and target bytecodes | First request | First native request | Repeat | Recipe | Wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| [LOAD_NAME, STORE_NAME, DELETE_NAME](../tools/kernel_lab/opcode_examples/module_names.py) | 52.621 → 53.476 | 3.214 → 3.285 | 1.031 → 1.033 | = | 4/8 |
| [STORE_GLOBAL, DELETE_GLOBAL](../tools/kernel_lab/opcode_examples/private_globals.py) | 51.322 → 55.422 | 2.928 → 2.735 | 0.546 → 0.531 | = | 5/8 |
| [STORE_DEREF](../tools/kernel_lab/opcode_examples/store_deref.py) | 52.749 → 51.874 | 2.880 → 2.382 | 0.458 → 0.467 | = | 4/8 |
| [DELETE_DEREF](../tools/kernel_lab/opcode_examples/delete_deref.py) | 50.181 → 49.083 | 2.645 → 2.442 | 0.488 → 0.432 | = | 4/8 |
| [LOAD_LOCALS, LOAD_FROM_DICT_OR_DEREF](../tools/kernel_lab/opcode_examples/class_scope.py) | 51.246 → 49.431 | 2.468 → 2.519 | 0.351 → 0.343 | 18 → 15 | 4/8 |
| [LOAD_FROM_DICT_OR_GLOBALS](../tools/kernel_lab/opcode_examples/annotation_scope.py) | 50.160 → 48.944 | 2.349 → 2.328 | 0.334 → 0.336 | 13 → 13 | 3/8 |
| [SETUP_ANNOTATIONS](../tools/kernel_lab/opcode_examples/setup_annotations.py) | 54.095 → 51.335 | 4.012 → 4.055 | 0.790 → 0.789 | 13 → 13 | 4/8 |
| [LOAD_BUILD_CLASS](../tools/kernel_lab/opcode_examples/load_build_class.py) | 51.486 → 50.463 | 2.323 → 2.495 | 0.339 → 0.333 | 18 → 15 | 3/8 |
| [LOAD_SUPER_ATTR](../tools/kernel_lab/opcode_examples/load_super_attr.py) | 51.920 → 49.374 | 3.498 → 2.545 | 1.341 → 0.417 | 14 → 16 | 8/8 |
| [LOAD_SPECIAL](../tools/kernel_lab/opcode_examples/load_special.py) | 50.176 → 50.383 | 2.495 → 2.554 | 0.389 → 0.379 | 12 → 13 | 4/8 |
| [CHECK_EG_MATCH, CALL_INTRINSIC_2](../tools/kernel_lab/opcode_examples/exception_group.py) | 48.988 → 48.086 | 2.358 → 2.308 | 0.380 → 0.401 | 30 → 31 | 4/8 |
| [CHECK_EXC_MATCH, POP_EXCEPT, PUSH_EXC_INFO](../tools/kernel_lab/opcode_examples/mapping_get.py) | 52.682 → 50.130 | 3.007 → 2.857 | 0.869 → 0.680 | 31 → 46 | 8/8 |
| [RAISE_VARARGS](../tools/kernel_lab/opcode_examples/raise_varargs.py) | 52.543 → 48.783 | 2.484 → 2.683 | 0.439 → 0.434 | 18 → 18 | 3/8 |
| [RERAISE](../tools/kernel_lab/opcode_examples/reraise.py) | 53.212 → 49.702 | 2.732 → 2.655 | 0.527 → 0.562 | 24 → 25 | 2/8 |
| [WITH_EXCEPT_START](../tools/kernel_lab/opcode_examples/with_except_start.py) | 55.927 → 54.798 | 2.772 → 2.821 | 0.497 → 0.526 | 20 → 21 | 3/8 |
| [CLEANUP_THROW](../tools/kernel_lab/opcode_examples/cleanup_throw.py) | 54.235 → 57.323 | 2.455 → 2.693 | 0.436 → 0.451 | 22 → 20 | 3/8 |
| [GET_YIELD_FROM_ITER, SEND, END_SEND](../tools/kernel_lab/opcode_examples/delegate.py) | 55.157 → 53.841 | 2.904 → 3.132 | 0.825 → 0.820 | 13 → 14 | 4/8 |
| [GET_AITER, GET_ANEXT, END_ASYNC_FOR](../tools/kernel_lab/opcode_examples/async_for.py) | 52.258 → 51.682 | 2.534 → 2.679 | 0.560 → 0.510 | 17 → 15 | 5/8 |
| [GET_AWAITABLE](../tools/kernel_lab/opcode_examples/await_value.py) | 53.948 → 51.131 | 2.739 → 2.634 | 0.493 → 0.504 | 15 → 14 | 5/8 |
| [IMPORT_NAME](../tools/kernel_lab/opcode_examples/import_name.py) | 54.285 → 52.815 | 3.275 → 3.380 | 1.205 → 1.097 | = | 4/8 |
| [IMPORT_FROM](../tools/kernel_lab/opcode_examples/import_from.py) | 50.886 → 52.170 | 2.781 → 2.805 | 0.812 → 0.663 | = | 6/8 |

## Verification

The [direct tests](../tests/test_native_direct_stencils.py) assert dispatch, exercise direct compilation with source fallback disabled, compare exception tables against CPython, and cover missing keys, empty loops, negative dividends, tuple handlers, checked overflow and unsupported operations. The [portable recheck](../.cache/direct-stencils/direct32/all_cases.json) ran all 37 workloads spanning the original 51 instructions. The [application audit](../.cache/direct-stencils/direct32/audit.log) compared 159 applications with the baseline and checked ordinary compiler records.

All 477 application outputs matched and 151 of 159 resident routes were retained. The 168 ordinary native function records were unchanged. All 114 extra checks passed. The [selected regression suite](../.cache/direct-stencils/isolated-suite.log) passed 1,784 tests, and the [shared checkout run](../.cache/direct-stencils/shared.log) passed 247 focused tests. An earlier overlapping run timed out on one launcher invocation. The affected test group and the full suite passed on isolated reruns.

## Reproduction

Use stock CPython 3.14.4 and the same standard library reference sources as the first pass. The local cache contains both portable builds. The before and after directories each have a final directory created by `tools/build_release.py`. Run the measurements before the audit. The latter fails on source changes, missing target instruction visits or lost native reuse.

```powershell
$root = ".cache/direct-stencils"
$common = @("--baseline", "$root/before", "--candidate", "$root/direct32")
$cases = @(
    "module_names", "private_globals", "store_deref", "delete_deref"
    "class_scope", "annotation_scope", "setup_annotations", "load_build_class"
    "load_super_attr", "load_special", "exception_group", "mapping_get"
    "raise_varargs", "reraise", "with_except_start", "cleanup_throw"
    "delegate", "async_for", "await_value", "import_name"
    "import_from"
)
$selected = foreach ($case in $cases) { "--case"; $case }
py -3.14 -I -B tools/kernel_lab/native_opcode_cases.py @common @selected `
    --lib ../cpython-rp-pgo/Lib --rounds 8 --steady 9 --output "$root/recheck.json"
py -3.14 -I -B tools/kernel_lab/direct_stencil_audit.py @common `
    --measurements "$root/recheck.json" --output "$root/dispatch.json"
```

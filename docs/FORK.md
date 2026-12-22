# CPython fork boundary

The separate workspace `cpython-rp` repository owns the CPython fork and its build. This product checkout is also usable as a stock-CPython extension. Do not copy fork sources or build outputs into the product, and do not assume private fork entry points exist on stock Python.

The shared boundaries are the [entry facade](../src/recompyler/ir/entry.py), its [native implementation](../src/recompyler/ir/_entry_native.c), the [LLVM lowerer](../src/recompyler/ir/lower_llvm.py), and [runtime symbols](../src/recompyler/ir/symbols.py). The [fork adapter](../src/recompyler/ir/_fork_entry_native.c) resolves optional APIs against the currently loaded Python DLL. It must decline cleanly when a provider is absent.

Stock Python cannot cheaply intercept every generator resume through an extension. An interpreter-wide PEP 523 hook also changes specialization for unrelated Python calls. The stock policy therefore uses real generators/coroutines with an exact native-prefix handoff. The fork work targets per-code entry and resume hooks inside the interpreter, where it can preserve the canonical call and suspension machinery without that global hook.

Fork-only speed claims require the fork's own CPython regression slice and the shared program benchmarks. Product fast tests alone cannot validate a modified interpreter. Keep stock and fork results separate, rebuild native providers with the interpreter actually being tested, and leave any slower candidate out of default installation.


## List generations

The Windows x64 GIL build in the sibling `cpython-rp-pgo` checkout implements `PyUnstable_RPListEnableEpochs()` and `PyUnstable_RPListEpoch(PyObject *)` in `Objects/rp_list_epochs.h` through `Objects/listobject.c`. Newer builds also export `PyUnstable_RPListDirtyPages(PyObject *, uint64_t since, uint32_t *mask)`. With the owning GIL held, pass a valid mask pointer and the generation previously associated with the snapshot. The function returns the current generation. A zero result or an all-ones mask requires a full comparison. The adapter enables the process-wide pool only on request. Use a fresh process to change modes. A zero generation always requires a structural check. The [architecture notes](ARCHITECTURE.md#optional-list-storage-generations) cover allocation, invalidation and fallback behavior.

To test a build that provides both exports, set `RECOMPYLER_LIST_EPOCHS=1` before loading the matching adapter. The adapter automatically uses dirty pages when available. Set `RECOMPYLER_LIST_DIRTY_PAGES=0` to compare generations alone. Run `tests/test_list_epochs.py`, `tests/test_view_consumers.py` and `tests/test_stencil_packing.py`. For CPython regression tests, enable the feature in each test process, since an unmodified CPython test invocation does not import the adapter.

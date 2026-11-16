# CPython fork boundary

The separate workspace `cpython-rp` repository owns the CPython fork and its build. This product checkout is also usable as a stock-CPython extension. Do not copy fork sources or build outputs into the product, and do not assume private fork entry points exist on stock Python.

The shared boundaries are the [entry facade](../src/recompyler/ir/entry.py), its [native implementation](../src/recompyler/ir/_entry_native.c), the [LLVM lowerer](../src/recompyler/ir/lower_llvm.py), and [runtime symbols](../src/recompyler/ir/symbols.py). This checkout does not yet contain the later fork-specific entry facade. A proposed integration must feature-detect its C API and decline cleanly when absent.

Stock Python cannot cheaply intercept every generator resume through an extension. An interpreter-wide PEP 523 hook also changes specialization for unrelated Python calls. The stock policy therefore uses real generators/coroutines with an exact native-prefix handoff. The fork work targets per-code entry and resume hooks inside the interpreter, where it can preserve the canonical call and suspension machinery without that global hook.

Fork-only speed claims require the fork's own CPython regression slice and the shared program benchmarks. Product fast tests alone cannot validate a modified interpreter. Keep stock and fork results separate, rebuild native providers with the interpreter actually being tested, and leave any slower candidate out of default installation.

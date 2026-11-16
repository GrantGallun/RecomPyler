# IR

The [graph vocabulary](../src/recompyler/ir/ops.py) represents values, operations, blocks, exception regions and deoptimization state. Values have semantic [types and ownership](../src/recompyler/ir/types.py). VM NULL is distinct from Python None. Edges carry values into block parameters, so joins and loops describe where each value comes from explicitly.

The [builder](../src/recompyler/ir/builder.py) maps bytecode and exception tables to that vocabulary. Original byte offsets connect native operations to Python exceptions and continuation state. Preserve those offsets when simplifying control flow. The [verifier](../src/recompyler/ir/verifier.py) rejects malformed graphs rather than asking the emitter to guess.

[PassManager](../src/recompyler/ir/passes.py) verifies before the first pass and after every transform. Existing passes include [inlining](../src/recompyler/ir/inlining.py), [simplification](../src/recompyler/ir/simplify.py), [preloading](../src/recompyler/ir/preload.py) and [reference ownership analysis](../src/recompyler/ir/refcount.py). Consult [the public compiler](../src/recompyler/ir/compiler.py) for the enabled path. Optional passes and experimental proof work do not imply a default optimization.

The [lowerer](../src/recompyler/ir/lower_llvm.py) owns physical representation and LLVM emission. Python integers are unbounded; an IR machine integer is not interchangeable with every Python int. Callbacks, finalizers, suspension and exceptions constrain movement of work. A rewrite must preserve both values and observable lifetime. See [PROOFS](PROOFS.md) for the acceptance contract.

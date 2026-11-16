# Architecture

RecomPyler prepares native bodies for Python functions and keeps deployment separate from compilation. Python remains the semantic oracle. [compile_function](../src/recompyler/ir/compiler.py) returns the original function, records its prepared native body, and leaves unmeasured code running in Python. [compilation_info](../src/recompyler/ir/compiler.py) distinguishes compiled and installed code.

The IR pipeline starts at CPython bytecode. The [builder](../src/recompyler/ir/builder.py) constructs a control-flow graph with explicit values, ownership and original byte offsets. The [verifier](../src/recompyler/ir/verifier.py) checks it; the [pass manager](../src/recompyler/ir/passes.py) verifies both sides of each selected transform. The public compiler chooses its own current pipeline; defining a pass does not enable it.

The [LLVM lowerer](../src/recompyler/ir/lower_llvm.py) emits native code and calls Python runtime helpers for operations that still need Python semantics. [Structure lowerings](../src/recompyler/ir/structure_lowerings.py) provide guarded fast paths. [Entry](../src/recompyler/ir/entry.py) controls installation and retains the native owner. The [certified frameless compiler](../src/recompyler/ir/frameless.py) handles the narrow callback-free deployment path. A guard miss or observed frame must preserve the exact operation and Python state; see [ENTRY](ENTRY.md).

The older [lift](../src/recompyler/lift.py) and [heap](../src/recompyler/heap.py) front ends still serve the [runner](../src/recompyler/runner.py), tests and compiler bootstrap. IR construct coverage alone does not prove they can be removed. Their retirement requires execution coverage, reference checks and the gates in [CONTRIBUTING](CONTRIBUTING.md).

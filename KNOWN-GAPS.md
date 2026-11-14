# Known gaps

- S56 flat prototype is private JIT only; default Region routing, saved AOT and deployment selection remain unchanged.
- Cold empty lists decline until a nonempty numeric shape is prepared; warmed empty lists run with exact checks.
- One container occurrence only: aliasing/multiple roots, record fields, result containers, list stores, resize and Python callbacks inside native code decline; array members/SOR/LU and broader flat writes remain to build.
- Raw array undo copies the complete buffer; sparse first-store journaling remains unimplemented and its cost is retained.
- The private native-call adapter preserves raw backend error status, marks failure and rolls back before original-Python replay; dynamic native exception allocation is declined by no-NRT and the helper allow-list. It is not a general resumable deoptimisation mechanism.
- Native wrapper cleanup is tied to installed Numba/Python ABI; only this installed exact Python build is enabled by the audited guard header.
- Existing deployed-graph evidence proves native reachability and inline-always requests, not actual LLVM inlining or outer resolver probe counts.

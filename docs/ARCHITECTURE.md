# Architecture

RecomPyler prepares native bodies for Python functions and keeps deployment separate from compilation. Python remains the semantic oracle. [compile_function](../src/recompyler/ir/compiler.py) returns the original function, records its prepared native body, and leaves unmeasured code running in Python. [compilation_info](../src/recompyler/ir/compiler.py) distinguishes compiled and installed code.

The IR pipeline starts at CPython bytecode. The [builder](../src/recompyler/ir/builder.py) constructs a control-flow graph with explicit values, ownership and original byte offsets. The [verifier](../src/recompyler/ir/verifier.py) checks it; the [pass manager](../src/recompyler/ir/passes.py) verifies both sides of each selected transform. The public compiler chooses its own current pipeline; defining a pass does not enable it.

The [LLVM lowerer](../src/recompyler/ir/lower_llvm.py) emits native code and calls Python runtime helpers for operations that still need Python semantics. [Structure lowerings](../src/recompyler/ir/structure_lowerings.py) provide guarded fast paths. [Entry](../src/recompyler/ir/entry.py) controls installation and retains the native owner. The [certified frameless compiler](../src/recompyler/ir/frameless.py) handles the narrow callback-free deployment path. A guard miss or observed frame must preserve the exact operation and Python state; see [ENTRY](ENTRY.md).

The older [lift](../src/recompyler/lift.py) and [heap](../src/recompyler/heap.py) front ends still serve the [runner](../src/recompyler/runner.py), tests and compiler bootstrap. IR construct coverage alone does not prove they can be removed. Their retirement requires execution coverage, reference checks and the gates in [CONTRIBUTING](CONTRIBUTING.md).

## Native regions on the frame fork

The [runner](../src/_recompyler_run.py) and native sessions share [code discovery](../src/recompyler/_native_discovery.py). Admission only authorizes an attempt. The planner must prove which bytecode it can replace, where execution resumes, and what the original frame must contain at that point.

| Responsibility | Shared implementation |
| --- | --- |
| Select a callback and its frame events, install it once, and account for completed work | [Indexed regions](../src/recompyler/ir/_indexed_reduction.h) |
| Decode loop operands, checked arithmetic, backedges, and comprehension cleanup | [ViewFlow](../src/recompyler/ir/_view_flow.h) |
| Prove the source, accumulator and return of direct sequence loops | [Sequence planner](../src/recompyler/ir/_sequence_entry.h) |
| Validate live object layouts, unshadowed methods and global bindings | [Record access](../src/recompyler/ir/_record_access.h) |
| Decode a code object once, check call dependencies, and find eligible range bodies | [Stencil operations and plans](../src/recompyler/_stencil_ops.py) |
| Allocate typed slots, emit arithmetic, join definitions and relocate branches for numeric leaves and stateful loops | [ScalarBuilder](../src/recompyler/_scalar_region.py) |

[NativeSession](../src/recompyler/_session_native.py) keeps one analysis per inspected code identity. Discovery takes one opcode snapshot per inspected code object for discovery, wrapper checks and entry selection. Only candidates that need further analysis create a [stencil plan](../src/recompyler/_stencil_ops.py). Regional paths can use this plan without importing the whole-function compiler. The [range emitter](../src/recompyler/_stencil_ranges.py) consumes proven loop bodies. When a polynomial reduction accounts for the entire computation, the session can install the exact integer result path directly. If the proof leaves an uncovered backedge, the plan still tries whole-function lowering.

### Direct library compilation

Native sessions build a [dependency plan](../src/recompyler/_library_plan.py) from the script's top-level imports, aliases and referenced attribute paths. The plan also identifies simple application functions using those imports. The script executes its own imports and definitions in order. Local instruction events on the script bind live objects after a successful import or definition, before the first use. Unrelated offsets disable themselves. The instruction hook is removed after the last pending binding. A skipped or failing import never causes the compiler to import the target. The plan does not modify installed packages, replace import hooks or run arbitrary attribute lookups.

The planner follows referenced module globals, re-exports, dotted names and matching plain class methods. A method name is a candidate hint. The installed entry still belongs to the actual function. A visited set terminates cycles, and each function must belong to the live module dictionary. Automatic planning can cross into another package. Repeated `--library-package` flags restrict library entry selection to the named modules and descendants and can also enable dynamic packages unseen in the static plan. This filter controls entry discovery. It does not disable the compiler's ordinary helper inlining.

Direct preparation and fallback use the same indexed, numeric and regional planners. Direct preparation has no argument sample. After a miss, a real CALL event can retry with a live argument and follow wrapper calls. Application discovery has 64 probes plus a small late-loop allowance. Calls inside libraries have a separate 32 probes. Direct planning can enroll up to 24 library code identities from a total of 32 per job. The bounds limit setup costs and can miss dynamic targets. Library analysis and handles expire at job end. Admission feedback uses weak code identity so a reload cannot inherit stale decisions.

The [stencil compiler](../src/recompyler/_stencil_compile.py) can inline an imported numeric helper into a caller, including a module-qualified call. It resolves supported global reads on a private copy of the helper's instructions. Exact integer and float bindings use guarded constant slots. Nested functions and modules carry identity guards on their defining namespace. Unresolved builtins, nested code objects and incompatible writable plans decline this path. The installer verifies the original code and defaults before attaching the body. The runtime checks them again along with monitoring and binding identities, keeping the GIL during linked execution. These plans share the existing arithmetic and fusion passes. The portable session still uses CPython for imports, unsupported operations and fallback.

The planner also checks nested code for dependencies used only inside a generator expression. Small, read-only numeric entries with linked helpers may install separate integer and float layouts. Each variant has its own dependency guards. Widening and boxed arithmetic would require an additional proof covering the helper.

`direct_hits` counts completed native calls prepared before invocation. `library_direct_hits` counts the imported subset, and `library_whole_hits` also includes imported completions found by CALL discovery. An inlined helper contributes to the caller's execution without receiving a separate native completion.

### Persistent compilation across applications

The [fork adapter](../src/recompyler/ir/_typed_warm_bindings.h) fingerprints original instructions, argument and frame layout, private slot kinds, flags, exception offsets, names and tagged constants, recursively including nested code. File names, line numbers and line tables stay with the live frame. Constant validation runs before serialization, so a custom buffer cannot execute a callback during hashing.

Both foreground stencils and offline training use `lowering_digest` for root lookup. This omits an ordinary root label when it is independent of the operands. It keeps names starting with `__` or `<`, names that occur in the root's operands and all nested names. The live loader and helper guards use `executable_digest`, which always retains the name. The explicit trusted LLVM object cache also checks module, qualified name, compiler, CPU and options. Module images retain their own source selectors and packaging.

The [stencil cache](../src/recompyler/_stencil_cache.py) is shared by `run` and `session --native`. Its root uses the supplied run cache directory or `RECOMPYLER_LIBRARY_CACHE`, otherwise the usual per-user typed-run directory. Set `RECOMPYLER_STENCIL_CACHE=0` to disable stencil persistence. The common key adds the compiler stamp, fork ABI, runtime build, interpreter tag and SIMD setting. Indexed handlers remain first in dispatch. A hit skips stencil lowering and installs the saved instructions against live bindings. Installation still creates process-local native code and checks every layout. The session reports `cache_reused` for installations, `cache_hits` for native completions on those installations and `cache_saved` for newly published bodies.

A dependency record describes only the globals and module attributes used by the generated code. Linked helpers are checked against the defining module, executable digest and immutable defaults. Numeric constants retain their exact binary representation. The compiler snapshots these facts at installation and publishes only after native execution. Missing bindings, changed helper code, unsupported operands, incompatible layouts and unreadable files can fall back to normal compilation or Python. Runtime guards still handle rebinding after installation. Up to four dependency versions per body support switching between applications. Only encoded data persists between jobs.

New or changed entries share Windows user protection in groups of up to 16, normally under 512 KiB. Each function has an independent, atomically replaced path. Hard links share the sealed payload when supported. The reader verifies a protected group before decoding and selects only the exact executable key within it. Updating one function leaves the other paths intact. Concurrent writers can lose a cache version, causing a later miss. The existing per-script layout and training files remain separate.

The [background trainer](../src/recompyler/ir/typed_cache.py) also reuses protected LLVM objects across script generations. The key includes the native compilation identity, selected entry offsets and a graph of executable digests and per-instruction feedback. Each node follows global loads and observed method and call targets. Traversal numbers preserve shared targets and cycles without storing process addresses. A helper's own type feedback participates even if only its caller is hot. Each root gets its own graph. An unrelated function or an attribute that happens to share a global name has no effect.

The worker preserves ordinary opaque globals as shadowing markers. Compiled code reads their values from the live frame. Changing such a value does not require recompilation when the observed operations stay the same. In contrast, stencil constants embedded during lowering contribute their exact values to the dependency check. Unsupported targets, missing feedback and unresolved relocations leave the original compilation or runtime fallback available.

The trainer and stencil cache group writes using the same protected record store, with separate keys. Reads use 32 KiB chunks up to the native decoder's 1 MiB limit. Each path still resolves independently, so replacing one member of a hard-linked group cannot authorize the old member through another path. Numeric stencil layouts with identical guard records share validation within one installation. The next installation resolves its own bindings. The same opt-out disables the shared trained and LLVM stores. The explicit typed object cache continues to require a trusted directory.

### Reusing LLVM objects across packages

The worker first checks the trained profile. A hit skips Python lowering entirely. On a miss, lowering reconstructs the module with fresh relocation descriptors. The [offline backend](../src/recompyler/ir/lower_llvm.py) checks the exact serialized LLVM input including its data layout, compiler and runtime build, CPU, feature flags and optimization level. A match can reuse a previously verified object without running LLVM optimization and emission again.

The trainer verifies that the registered module owns the function's global namespace before sharing a profile. A local relocation stores a relative owner in both its LLVM label and the profile metadata. This applies recursively to constants, names and inlined function code. A reader supplies its own module identity and checks the resulting symbols, binding aliases, static addresses and code digests. External names stay absolute. Unsupported dependencies decline profile sharing. Entries with uncacheable relocations bypass object reuse.

The two lookup paths share a content-addressed object store. All three record types use separate authenticated keys.

| Record | Lookup identity | Contents |
|---|---|---|
| `trained-objects-v2/*.rpo` | Observed entry graph and compilation settings | Entry metadata, relative bindings and ordered object digests |
| `llvm-objects-v2/*.rpk` | Exact LLVM input and target settings | One object digest |
| `llvm-objects-v2/*.rpi` | SHA-256 of the emitted bytes | The relocatable object |

Writers stage objects before the referencing indexes. The same worker can read its staged records. On disk, a read verifies the protected record, key and object digest before the common entry validator checks lengths, offsets and symbols. An absent or damaged profile still allows an LLVM lookup. Missing object bytes trigger fresh emission. The trainer retains up to 64 recent LLVM results locally. `typed_cache.CACHE_STATS` distinguishes `trained_hit`, `llvm_local_hit`, `llvm_shared_hit`, `llvm_emitted`, `llvm_written` and `llvm_indexed`. Old v1 directories remain untouched.

During publication the image builder memoizes ELF preparation for up to 32 object and symbol-set pairs. Equal serialized payloads share one location across the whole module. Each live entry resolves its own bindings and owns its own execution state. Each application pack remains self-contained so a warm launch needs no access to the shared compiler cache. When an existing generation fails input validation, the runner collects fresh observations from its previously trained modules. This prevents a working foreground stencil from suppressing repair of a missing or damaged pack.

### Warm publication and startup

Within one module publication the [training cache](../src/recompyler/ir/typed_cache.py) shares a profile snapshot by exact token and verified object bytes by SHA-256. Each function independently checks entry offsets, observed events, descriptors and live bindings. Rejections never populate the profile table. Both tables clear at the module boundary, so the next publication can discover and repair damaged records. The separate bounded LLVM input cache still handles repeated lowering requests.

The [background worker](../src/recompyler/_run_cache_worker.py) reads the staged manifest back with a one-byte overrun check and compares it to the original serialization. It rechecks input stamps before atomically replacing `ready`. This moves the first read of a new file off the foreground path. Readers still verify the generation and input stamps on each launch.

The [runner](../src/_recompyler_run.py) checks the manifest and selects a launch route before importing [monitoring and training](../src/recompyler/_run_training.py). A functions-only warm pack skips that module, discovery and recipe setup. Layout restoration groups targets by caller and loads its own helpers. A miss or a Tier 0 job that needs monitoring resolves the training helpers before application code runs. The portable launcher embeds the training module alongside the stencil cache and library planner.

The [warm binder](../src/recompyler/ir/_typed_warm_bindings.h) resolves each private descriptor table in place after checking aliases. It checks for duplicate addresses with a small stack array or a set and allocates dependency storage only when needed. CPU checksum capability is process-wide. Bindings and address ownership remain local to the image. Setting `RECOMPYLER_ENTRY_STATS=1` adds cumulative delivery and lazy-load timings to warm entry diagnostics. See [standalone measurements](STANDALONE-WARM-2026-12-17.md).

The [warm loader](../src/recompyler/ir/_typed_warm.h) retains the validated `__main__` index and backing mapping for definitions created later in the session. A different module name requires another lookup. Every new definition still passes the normal code and payload checks. The pinned fork guarantees exact string keys in Unicode dictionary tables. The loader checks that property at each lookup and scans general tables for unsafe keys before a comparison can call user code.

### Windows cache and session boundaries

The [native image normalizer](../src/recompyler/ir/_typed_image.py) stores separate text and data byte strings. Their relocations retain the full virtual offsets. The [native mapper](../src/recompyler/ir/_fork_entry_native.c) relies on zero-filled pages for the alignment gap and rejects fixups into it. Packs are mapped read-only. Each linked image still has its own relocated executable bytes and writable runtime state.

[Live source guards](../src/recompyler/_source_guard.py) subscribe before reading automatic session scripts and helpers on supported local NTFS paths. Unbroken read and handle caching oplocks allow reuse. A break forces fresh content validation. The [session policy](../src/recompyler/_session_policy.py) independently rechecks local import resolution when directory entries change. Offline calibration also guards the absolute sources in the selected manifest. It discards a trial when an active notification breaks. Unsupported inputs use a stable per-file update sequence number when available or compare bytes. Local helpers use a private bytecode cache and changed sources get a fresh child cache prefix. Standalone launches retain content checks. See the [invalidation measurements](EVENT-INVALIDATION-2026-12-17.md) and [earlier Windows audit](WINDOWS-REUSE-2026-12-17.md).

### Local import code and native dependency reuse

The automatic [session importer](../src/recompyler/_session_imports.py) uses the already analyzed bytes of eligible project helpers on the first actual import. It reuses compiled code while the file and directory guards and compiler settings agree. Import machinery still creates and executes a fresh module per job. The normal loader remains responsible for custom imports, observation, diagnostics and missing notifications. The [native library plan](../src/recompyler/_library_plan.py) reuses only symbolic references within a session. Each binding resolves live objects and each job releases its native handles. See [local import results](SESSION-IMPORTS-2026-12-17.md) for the guard conditions and measured work.

### Script compilation across launches

The [script cache](../src/recompyler/_script_cache.py) shares CPython module code between `run` and `session`. Both continue to execute the module, resolve imports and bind native functions in the current process. The cache stores no globals. The launcher tests the regular file's size first, and the session reuses the source bytes it already read. Small scripts avoid loading this cache. Ordinary warm function packs can also load without the stencil recipe helpers.

For eligible scripts the key covers the source bytes, interpreter image, bytecode version, optimization level, position tables and integer conversion limit. The Windows adapter authenticates the compressed record against that key before bounded decompression and unmarshalling. A hit repairs the filename throughout the code tree. The command-line adapter evaluates it in the real main module. Source execution handles unsupported configurations, including audit hooks, explicit encodings and compile-time diagnostics. See [standalone startup measurements](STANDALONE-STARTUP-2026-12-17.md) for limits and tradeoffs.

### Per-job and per-call overhead

The [session runner](../src/recompyler/_session.py) takes a fresh snapshot of the environment for each in-process job. CPython's standard environment mapping owns a dictionary of encoded keys and values. Comparing that dictionary with a shallow copy avoids decoding unchanged values. Restoration uses the public mapping so children see the restored process environment. Replacement mappings retain their ordinary copy and update operations. Sessions continue to use a new main module, context and argument list per job.

On a foreground launch, a manifest read precedes the main source stamp. That fresh stamp can validate a second reference to the identical absolute source path. Worker, tuner and array setup paths retain their independent checks. Compiler directory scans group expected file names by length and compare full names before taking stamps. Frame helper resolution is lazy and scoped to the qualified helper namespace.

During ordinary borrowed dispatch, the executing frame holds its function and code under the GIL. The [entry guard](../src/recompyler/ir/_fork_entry_native.c) compares weak referent pointers to those live objects, then verifies the function still refers to that code. Generator anchors may name a different function and keep their independent globals and builtins checks. See [the measurements](BENCHMARK-2026-12-17.md) for per-job, native-call and process timings.

### Cold compilation and executable pages

The background trainer requests object files for its observed entries, including nested code. On a miss, the [LLVM backend](../src/recompyler/ir/lower_llvm.py) verifies and optimizes the module as usual, then emits the object directly. The worker skips local MCJIT startup, linking and executable mappings. The receiving process still checks relocations and binds its own symbols. Live compilation continues to build an execution engine. Both paths emit list adoption and restoration helpers only when lowering first needs them.

The [Windows stencil runtime](../src/recompyler/ir/_typed_stencil_rt.h) keeps up to 64 released executable pages under the GIL. Eligible whole functions, numeric leaves and loop regions use the same allocator. Images over 4,096 bytes, borrowed observation addresses and free-threaded builds bypass this pool. Idle mappings use at most 256 KiB of committed code on 4 KiB pages, excluding virtual address reservations. Each page can also carry up to 4 KiB of non-executable operands and fusion metadata.

Each installation rebuilds the Python bindings and guards and validates the current inputs. Matching parsed operands and the effective fusion setting allow a compatible released page to skip layout and patching. Otherwise the stitcher can still match the fully patched bytes or allocate a new image. Pages stay read-execute during reuse and live owners never lend them. The adapter's `stencil_page_stats()` reports mapping, reuse, stitching, plan hits, eviction and pool size. Eviction and shutdown release both the mapping and its plan. See [startup and lowering](STARTUP-LOWERING-2026-12-17.md) for the in-process caches and their limits. Cross-application storage of relocatable objects and layouts remains independent of this pool.

### Analysis and lifetime

The [function analysis](../src/recompyler/_stencil_analysis.py) records operations, argument uses, potential writes, numeric hints, nested generator and lambda bodies, and interpreter resume positions. Numeric variants share these facts. A rewritten body gets fresh facts. A retry checks its own eligibility rules, including whether a loop is required and which comprehension handlers are legal.

Code-only facts, a numeric leaf schedule and bytecode-only range schedules may survive a job. Constructors, globals, receiver layouts, alias checks and native handles must be checked or bound again. Stateful method lowering shares the caller's decoded instructions and reads the current method body. A wrapper that needs Python still exposes its callees to discovery. Its own eligible range regions take priority over skipping compilation.

[Body analysis](../src/recompyler/_stencil_analysis.py) records local uses lazily. It identifies private mappings, iteration, row projections and key writes once per decoded body. A copied list can reuse its allocation only if every use passes the lifetime check. Changing an argument representation reuses these code facts and reruns the caller-write checks. Two Python arguments can alias, including through a nested row. A visible write cannot share a partial-resume path with deferred shadow writes.

[Lowering](../src/recompyler/_stencil_compile.py) checks borrowed items against the actual emitted slots. A direct read needs contiguous storage. Access through the owner alone can allow a dictionary guard. A slot that may hold an owned temporary retains its reference holds. Only a complete, successful check can change guards or remove holds.

Repeated read-only numeric arguments can share a converted array within one invocation. The first argument owns the allocation. Later arguments borrow it only when Python object identity and the numeric conversion contract both match. Strict float and writable layouts have different checks. Argument identity is checked again on the next call.

The [runtime](../src/recompyler/ir/_typed_stencil_rt.h) pins references before allocating a result list. At a terminal reference return, a private, exactly sized heap buffer can move into the list on GIL builds. Both sides use the same allocator. The builder relinquishes the allocation so teardown cannot free it twice. Inline scratch, excess capacity and free-threaded layouts keep the copy path.

The [view arithmetic](../src/recompyler/ir/_view_flow.h) checks additions and subtractions for indexed folds, paired views, zipped products and optional sums. Overflow leaves the destination unchanged. The caller decides whether to restart the operation or resume with the last committed prefix.

Once lowering selects a representation, the [slot optimizer](../src/recompyler/_stencil_graph.py) collects range headers, jump targets, masks and potential stores in one walk. It refreshes targets after code motion or compaction. These facts belong to a particular instruction layout. Only whole-function restart programs enter this optimization sequence.

A single short sequence may install directly from its code object. This path requires neither a sample argument nor a monitoring callback. The entry checks live bindings such as `zip`. If installation fails, normal discovery takes over. The [coverage auditor](../tools/kernel_lab/bench_native_coverage.py) reads both paths' live owners before teardown.

Extend the existing source or operation when the frame contract is unchanged. A new operation can have its own inner loop without creating another frame entry. For example, a zipped reduction can resume Python with two live iterators at the first unsupported pair. A [method fold](../src/recompyler/ir/_method_fold.h) must instead validate the entire batch before changing its receiver. Both use the same sequence planner.

Keep the inner operation separate from the outer update. In a nested reduction the signs can differ. Test both signs, a late guard miss and an argument that aliases a live local. Check [native work and performance](COVERAGE-SEARCH.md) separately. A region can commit a prefix and return control to Python without completing the function.

### Effects and generator boundaries

The [indexed effect helpers](../src/recompyler/ir/_indexed_effects.h) separate three points at which a plan can hand execution back to the interpreter.

1. **Before publication**, field and slice plans may discard all pending writes. The batch stores addresses only while guarded storage is stable. Every displaced reference must be an exact integer, an exact float or `None`. The batch indexes destinations by address and resolves each source at the time of its assignment. With `b = a` followed by `a = c`, a later read of `b` must still see the earlier value of `a`. No borrowed address may cross a Python callback.
2. **After an iterator advances**, a decline cannot replay `next`. A pending value goes on the interpreter stack at the loop store. A value already bound to the local resumes after that store. Exhaustion goes to iterator cleanup. An exception remains at the advancing instruction.
3. **At suspension**, the interpreter owns the generator frame. A direct yield gives the caller one owned value, leaves the iterator on the original stack and saves the real `RESUME` location. A scan may fuse the next resume only when the popped objects are `None` and an exact range iterator, the backedge matches, and there is no pending event. On a failed scan entry it restores both references. Inspection, nontrivial sends and injected exceptions retain normal interpreter handling.

[Field transfers](../src/recompyler/ir/_field_transfer.h) recognize up to four action types over at most 256 rows. Every invocation rechecks live method bodies, receiver storage, direction tests and possible instance shadows. Exact arithmetic uses the Python numeric slots. A failed operation discards the pending batch and lets the interpreter produce the original exception after the correct prefix. Longer or unsupported chains can still use the original backedge.

[Window observations](../src/recompyler/ir/_window_tail.h) use the same move batch. The plan validates all slice bounds and retains at most 16 scalar operations in the tail. Each observed cell belongs to a particular output position and normalized column. This preserves earlier list snapshots even when the source or a different copy changes. Returning a snapshot itself still requires materialization.

### Generator entry and pair accumulation

[Generator setup](../src/recompyler/ir/_indexed_init.h) gives a value number to each argument and each supported operation. Packed local loads and separate loads refer to the same values. The decoder follows a default assignment only if both branches rejoin at the verified successor. Runtime evaluation checks live builtins and exact input types before publishing any locals. Initial projection, repeated projections and exhaustion share the original frame. An ordinary first resume has no loop iterator to pop.

[Indexed filters](../src/recompyler/ir/_indexed_filter.h) validate both branches of a single or chained comparison. The second reduction runs only after the first comparison succeeds. Iteration can execute Python, so the caller checks bindings and observers again after each advance. A failed row guard transfers that exact row to the interpreter at the store. Both the filter and producer report their own work.

[Private pair counting](../src/recompyler/ir/_pair_count.h) shares pair hashing and equality with updates to a visible mapping. The private case proves that an empty constructor and literal missing-key method have no other effects. It checks method bindings on each call. The table keeps the first key objects in insertion order and supports up to 64 distinct pairs of exact integers, strings or bytes with consistent column types. The result can expose a list or a sorted list of items. A failed guard discards private changes before ordinary execution. Visible maps still require all destination keys to exist before a row can commit.

### Calls across a native loop boundary

A completed caller can have ordinary Python callees. Report those separately. In a [linked-record walk](../src/recompyler/ir/_predicate_walk.h), the entry plan verifies the initial head load, both backedges, any disabled tracing branches and the final return. Each receiver type guards the predicate and action bindings. The predicate reads only the boolean fields reached by short circuiting. The action is a real method call with the caller at its call instruction. After an action the plan checks the tracing flag, observer state and the next receiver. A bailout continues from the next unexecuted instruction.

For a [stateful reduction](../src/recompyler/_stateful.py), the lowering pass records which locals are read before assignment on any incoming path. A literal constructor argument, a known initial accumulator, a direct counted range and a numeric result allow entry when every other value is defined inside the iteration. The [runtime](../src/recompyler/ir/_stateful_region.h) calls the constructor once and guards the live result. If the call exposed the frame it resumes at the receiver store. A failed loop guard hands off the unadvanced range iterator. A failed result calculation resumes after iterator cleanup with the final accumulator and updated receiver. Other shapes retain the backedge plan.

### Reuse within a native invocation

[View reductions](../src/recompyler/ir/_view_reuse.h) share normalization and scalar reads with the object-returning path. A fully consumed integer result stays unboxed until the final return. If a caller can observe a winning object, the ordinary evaluator keeps its identity and resolves ties in input order. Compensated float sums keep their existing implementation.

Repeated, sufficiently costly windows over a fixed sequence can build an integer prefix table for contiguous sums in either direction. The length and compact-integer bounds keep the prefix exact. Other reductions can cache the final scalar by source identity, normalized offset, count and stride. A collision is a miss. Increasing offsets on a fixed input delay cache allocation. Only callback-free reads are admitted. The arguments or outer sequence own the borrowed objects for the call. The scratch space is released on success, failure and interruption.

[Bounded numeric reductions](../src/recompyler/_stencil_graph.py) track the magnitude bits required for every potentially integral intermediate of a straight-line zipped expression. Addition and subtraction require one carry bit beyond the larger input. Multiplication adds the input widths. If every result fits 53 bits, an existing double body may replace the boxed fallback when all first-row operands are floats. Subsequent inputs must be finite exact floats or integers with magnitude below 65,536. Only ordered addition or subtraction into a zero-seeded accumulator qualifies. A failed conversion falls back before running the loop. A remembered column and position let the next invocation check the last failure before copying. No data value or input reference is cached and a successful probe still requires a complete validation.

### Demand across a return

The [return consumer](../src/recompyler/ir/_return_demand.h) inspects the suspended CPython 3.14 caller of a one-argument [pair producer](../src/recompyler/ir/_pair_stream.h). Its plan borrows the frame only for the duration of this call. Code with a visible caller frame, an unsupported continuation or applicable monitoring keeps the ordinary return.

For an immediate builtin length call, check the actual callable and null stack slot. For integer literal indexing, record the item and optional pair field. Visit every row even when the requested value is found early. Negative indices visit rows in reverse order. A missing index takes the ordinary path so the original instruction raises. On success, acquire the result reference before consuming any caller operands and changing the return offset. No deferred object enters Python.

For a named local, require a scalar reduction that only observes the list through builtin length and constant field reads. An exact private list can serve as the next result if every pair is privately owned and each component is the identical object from the new source. Never call equality. On the first difference, copy the verified prefix into a fresh list and materialize the suffix. This preserves the previous list if a later guard fails. Reusing a list still requires a linear scan of its pairs. A caller that retains or mutates its result receives a fresh list.

### Dependencies of computed values

The [native dependency checks](../src/recompyler/ir/_data_dependencies.h) describe a scalar, a flat sequence, ordered numeric rows, or immutable output pairs. Each saved dependency holds strong references to exact compact integers, exact floats or verified exact pairs. This prevents a freed object's address from matching a different object. It can temporarily increase reference counts and keep those leaves alive until eviction or owner destruction. The dependency never retains a mutable input list, its storage address, a frame, a user object or an arbitrary-size integer.

Under the GIL, a new invocation checks the current length and normally compares pointer arrays directly. Nested input checks include every row length, even when the concatenated leaves have the same order. A list and a tuple with identical leaves can share a result only when the consumer ignores container identity and type. No equality or hashing callback runs. A matching input after a write followed by restoration is valid. A numerically equal replacement may trigger recomputation.

Each dependency has a budget of 16,384 slots including row boundaries. Numeric stencils retain up to two buffers per layout. Indexed operations track at most four arguments. Scalar reductions first compare the outer slot bytes across two completed evaluations. This cheap comparison only determines whether to build a snapshot. The trial bytes may be stale and are never dereferenced. Even an address collision only permits a fresh dependency capture from the current evaluation. Pair producers already require a successful private-list check. A failed scalar trial or first reuse delays new captures for 64 calls. After a useful hit the next mismatch permits a much quicker retry. These decisions affect performance only. Every reuse still needs an exact check.

- The [stencil runtime](../src/recompyler/ir/_typed_stencil_rt.h) reuses packed read-only integer, float, mixed and nested integer inputs per argument. The layout and widening mode must match. It captures dependencies before releasing the GIL and moves the buffer into the active invocation until a successful return. A failed entry discards borrowed storage. Writable, object and disjoint batch plans retain their existing guards. The original immutable integer tuple path remains separate.
- [Indexed reductions](../src/recompyler/ir/_indexed_reduction.h) may reuse an unboxed integer after checking the source, index sequence, bounds and all other arguments. [Zipped products](../src/recompyler/ir/_sequence_entry.h) also support completed mixed numeric results under the default x64 floating-point controls. A partial execution cannot populate the result cache. Python receives a newly boxed result on each hit.
- [Pair producers](../src/recompyler/ir/_pair_stream.h) check both the input and the previous private output. An unchanged input alone cannot justify returning a caller-owned list. On divergence the engine drops its pins before running the existing per-pair ownership checks and prefix reuse.

The existing name, type, observer and effect guards still run before reuse. Dictionary and type subscriptions in the IR backend remain independent. Untracked object fields, custom arithmetic, arbitrary mappings and foreign buffers do not receive implicit stability guarantees.

### Optional list storage generations

On the Windows x64 GIL fork, setting `RECOMPYLER_LIST_EPOCHS=1` before the adapter loads enables write tracking for new list storage. The adapter looks up both optional fork functions dynamically. The default and older builds keep the structural check. No live storage moves solely to register a reader.

The fork reserves an 8 MiB process-wide pool with Windows write watch. It commits 128 KiB per slot on demand and keeps committed pages for reuse. Up to 64 allocations of 4,096 through 16,384 pointers can be watched concurrently. This uses capacity, so overallocation can put a shorter list outside the pool. Other allocations use Python's allocator. Pooled backing arrays bypass PyMem accounting and custom allocator hooks, including debug guards on the backing array itself. This affects unrelated lists once enabled, which is one reason the feature remains opt-in.

A clean generation validates a span of pinned immutable leaves. The OS query checks pages, so its cost depends on the watched extent. Writes via the interpreter, a native extension or a borrowed item pointer dirty the same storage. Under the owning GIL the first reader after a write resets the watch and publishes a fresh process-wide serial. Other readers still see their old serial mismatch. Failed queries, exhaustion, new storage and untracked sequences require full structural validation. A write requires checking at least the affected storage. A recycled slot starts with no generation. A changed generation only becomes valid for a snapshot after an exact comparison or a successful repair.

For nested sequences each eligible row gets its own generation. Every row boundary is checked and smaller rows still compare directly. The outer list alone cannot certify an aliased row. Scalar view admission uses measured reads and reused views, so a handful of wide rows can qualify. Exact list and tuple integer scans accept up to 16,384 values. Range arithmetic and copies retain their previous limits.


### Dirty-page validation

The Windows fork can return a generation and a 32-bit mask of pages written since a reader's previous generation. Each bit covers 512 pointers in a 4 KiB page. The fork collects and resets the operating system's watch in one call. Each storage slot keeps the last eight transitions, including changes first observed by a reader that requested only the generation. An exact match in that history permits combining the newer masks. A missing generation, a recycled allocation, a failed query or an unexpected page layout forces full comparison. The list length and every row boundary are still checked independently.

The shared validator visits dirty pages in increasing address order, clipping the last page to the live length. A changed pointer triggers the existing type and layout checks. Restoring the original slots before a read can still yield a clean hit. Pinned references and ownership checks remain in effect. Sparse updates avoid a full pointer scan, but the system query still checks a bounded region and a dense rewrite can require scanning the entire list.

### Incremental recomputation

An exact snapshot can supply both the previous value and the position of a changed leaf. The shared [dependency validator](../src/recompyler/ir/_data_dependencies.h) compares full spans or just the live slots on known dirty pages. It collects up to 32 ordered edits per eligible argument under the GIL. Shape changes, unrecognized values and larger edits discard the candidate. A write to an untracked list can still benefit. Discovering edits costs up to a linear scan, even if the repair itself touches only one term.

On AVX2-capable x64 builds the runtime checks 16 pointer identities at a time with four unaligned vector loads per side. An exact guard stops at the first differing group. A repairable guard uses the same comparison masks to visit changed lanes in increasing order without rescanning the matching prefix. It checks only the live values for eligibility. The scalar path handles the tail and unsupported CPUs. For repairs it compares blocks of up to 128 pointers and inspects individual slots in differing blocks. No vector crosses a row or page span supplied by the validator.

The owner counter `dependency_vector_slots` counts positions in full vector groups checked against pinned snapshots, including a failing group. It excludes scalar tails, skipped pages and preliminary admission trials. It measures validation work separately from `dependency_changed_slots` and `dependency_recomputed`.

#### Sharing validation within one call

Indexed arguments and nested rows can refer to the same sequence. A successful check assigns the same local group number to spans observed as aliases. Group zero means the snapshot has no prior proof. The next check can reuse a comparison only when both the previous group and the current exact list or tuple agree. Each span still checks its own shape. If two previously distinct sequences join, the engine checks both saved copies on that call. If they split, it checks them independently again.

The stack-local `RcDepBatch` holds up to eight sources for spans of at least 128 slots. Eviction gives the next source a fresh number, so it can only cost reuse. Only the 16-bit group numbers survive the pass. No borrowed sequence addresses survive. All participants commit their edits together or drop their snapshots. A repeated row replays its source edits at the new flattened offset and still counts toward the 32-edit limit. A changed span cannot satisfy an exact guard, including an argument used for window bounds. A skipped epoch is cleared so that a later split cannot trust a stale generation.

Read-only stencil arguments with the same live object and conversion can borrow the first argument's packed storage for the current call. The original argument alone owns and publishes the buffer. A separate cached pack stays untouched and must validate independently on later use. Sharing does not cross callbacks, writable layouts or invocations. The `dependency_shared_slots` counter reports logical leaf slots covered by a prior check or borrowed tracked pack. It is separate from physical vector comparisons and dirty-page skips.

#### Publishing borrowed record fields

An unboxed float cannot distinguish assigning a new equal float from retaining the old one. For borrowed records the compiler accepts direct fresh float arithmetic only. The original reference is required for copies and constants, and an integer assignment must keep its type. Those cases fall back. Private virtual objects have their own representation.

Writable packed rows carry a second word per field, set by a companion store on the same control-flow path. Bit 31 in the serialized dirty mask identifies this format. The installer rejects legacy unmarked writes. The runtime uses the existing field layout guards, requires unwatched inline destinations, rejects duplicate receivers, and holds the GIL. A failed kernel restarts without external writes. Success requires the return value and all executed stores to be boxed before the first destination changes. The marker preserves identity for untouched rows even when another row assigned an arithmetically equal value.

#### Ranking work across programs

`tools/kernel_lab/coverage_audit.py` includes `priorities` in its JSON output. `programs` keeps measured job, setup and outside-job costs separate, including programs with full entry coverage. Missing setup samples leave setup unknown and include it in the execution budget. `sites` and `groups` use exclusive baseline weights capped per source by the current job after measured setup. Module work participates in the cap but is excluded from function rankings. Duplicate source hashes count once. Each group reports source count and concentration in its largest contributor.

The exposed portion describes work that entry counters did not cover. Work beneath a completed caller is reported separately because a native entry can inline a child or still call it through Python. A recursive call count includes nested observations even when the completion denominator is outer calls. Neither lane measures actual savings. Cross-check hot paths with sampling, retained call counters and unprofiled timings before choosing a rewrite.

The admission trial for integer reductions also accepts sparse differences on repairable arguments with at least 1,024 slots. The previous trial bytes serve only as a comparison input. A full successful evaluation and fresh pinned snapshot still precede the first repair. Other arguments, including slice bounds and index sequences, must match exactly. Private pair output checks retain their existing ownership rules.

| Consumer | Work after a successful sparse comparison |
|---|---|
| Read-only numeric packs | Convert only edited leaves under the original layout and widening guards. Keep row addresses and lengths intact. A failed conversion discards the private buffer before retry. |
| Integer products | Merge the two sorted streams of edits. Replace each affected product once and ignore positions beyond the shorter input. Use checked arithmetic on the accumulator. |
| Integer slice sums | Test membership using normalized offset, stride and length. Apply each selected value difference to every affected window. |
| Other integer slice reductions | Scan saved and live leaves for each affected window and combine the two results with the original operations. Cap speculative rescans at a quarter of the previous full evaluation's measured reads. |

A changed source that also supplies iteration indices takes the ordinary path. Repeated row references remain independent logical occurrences. All changes must succeed before the snapshot can be reused. An overflow, unsupported type, guard failure or failed budget check discards the partial repair. Floating-point reductions keep their original evaluation order. Their input packs can still be repaired.

### Reusing reductions across helper calls

The [call planner](../src/recompyler/ir/_call_fold.h) recognizes a private integer accumulator updated by a positional call on each iteration. Discovery screens for a small integer seed, one loop and one call. The native decoder verifies the entire caller. A global helper must already qualify when installed. A helper passed as an argument is resolved at entry. Every invocation checks the function versions, observers, namespaces and actual builtin bindings, even on a cache hit. A changed helper body discards the old dependencies and any saved window bounds.

Up to four helper bodies can participate. A forwarding call can permute or duplicate arguments. The terminal helper must return a supported scalar reduction or a sum or difference of two reductions on the same input. It can bind one private slice if both its source and bounds come from parameters or constants and every consumer reads that binding. The compiler maps operands back to the caller's slots and uses the ordinary view evaluator. No helper frame, local, function or namespace is stored in the plan. An unsupported effect, binding, argument convention or computation leaves execution to Python before any visible update.

For expressions combining only `sum` and `len`, the difference of the lengths is zero after the shape check. The repair combines that zero and the edited sum with the original operand order and signs. Extrema and truth reductions retain their bounded rescan.

For a fixed flat source and at least 128 outer entries, the first sparse repair records each nonempty window's inclusive endpoints and signed stride. At most 16,384 six-byte records belong to a snapshot. Later repairs require unchanged indices, bounds and shape. If both endpoints progress in the same direction, the evaluator walks the records in ascending endpoint order and binary searches across gaps between edits. A final stride check selects the actual elements. Multiple edits in one window produce one term update. Allocation failure keeps ordinary bound resolution. Nested rows keep their row boundary checks.

### Unordered windows

Inline loops, passed helpers and global call chains all use the same [window repair](../src/recompyler/ir/_view_reuse.h). It initially scans unordered bounds. After each successful repair it accumulates the number of unaffected contributions. A repair affecting at least half the nonempty windows resets this count. When the count reaches twice the number of records, the next sparse repair sorts the records by lower endpoint using two stable radix passes. This heuristic estimates potential savings. Strided windows can overlap an edit without reading it.

Only private integer contributions undergo reordering. The original iteration order stays intact for Python execution, including callbacks and errors. Repeated windows remain separate records. Bounds and strides contain no borrowed pointers. Sorting uses up to 96 KiB of temporary storage. If the upper endpoints decrease anywhere after sorting, the snapshot also retains up to 32 KiB of prefix maxima. A prefix maximum below an edit proves that every earlier window ends before it. A larger value provides no such proof, so the search checks the actual upper endpoint and stride. Highly overlapping spans can still require a linear pass. If either allocation fails, the evaluator can scan the records directly. All retained storage follows the [snapshot lifetime](../src/recompyler/ir/_indexed_dependencies.h).

`folded_calls` counts logical calls covered by completed native folds. `reused_helper_calls` excludes terms recomputed during a repair. `indexed_windows` counts records successfully sorted for unordered inputs. `repair_windows` counts candidate windows tested for membership, including unsuccessful repair attempts. It excludes index construction, endpoint searches and dependency validation. The source and index checks can still be linear.

### Calls inside native entries

The [record guards](../src/recompyler/ir/_record_access.h) check method bodies, shadowing and inline storage. The [method fold](../src/recompyler/ir/_method_fold.h) and packed record path resolve fields to byte offsets once and verify capacity and validity on each exact-type row. Arithmetic and winner selection stay private until every input and destination passes. An aliased accumulator reads its pending values. A watched destination, custom setter or invalidated dictionary leaves the original updates to Python.

Field transfers and linked traversals share a getter decoder. Only an unconditional field read can cross a traversal step without a call. The runtime checks the receiver, method binding, code version, monitoring and object lifetime. An action that still needs Python runs on the original frame. The session totals `folded_calls` for covered helper calls, row methods, predicates and getters, and `retained_calls` for actions actually dispatched by native walks. These counters do not include every nested Python call. `library_whole_hits` is the subset of completed native calls attributed to selected library entries. A completion can contain a retained call.

### Private native workers

The [resident worker](../tools/native_engine.h) and one-shot launcher share the [plan verifier, image builder and invocation code](../tools/native_run.h). A worker accepts one framed request at a time. Its content-addressed cache holds up to 16 verified plans including declines. Each call reads the source again. Only machine code, immutable plan metadata and unbound vector schedules survive. Arguments, memo tables, collection storage, vector bindings and output belong to one request.

[Child processes](../tools/native_child.h) handle cold planning and Python fallback. Each gets new standard handles, its requested working directory and its own Windows job. The child may use existing native packs and foreground optimization. It skips detached training. A pre-output native decline can fall back once. A completed application is never replayed by the transport. See the [client and protocol](NATIVE-ENGINE.md) and [coverage measurements](NATIVE-ENGINE-2026-12-17.md).

### Interpreter-free application and library boundaries

The [driver](../src/recompyler/_native_driver.py) maps input reads to checked parameters and sends the body to the existing print-entry compiler. A direct call with wire inputs keeps the original function as the entry. [Stateless method analysis](../src/recompyler/_native_methods.py) requires all class, instance and bound-method uses to disappear. The [linker](../src/recompyler/_native_link.py) reads declarations without importing application code. It resolves aliases and rewrites private symbols per module. Runtime fallback always receives the original script.

For local libraries the ABI and driver key addresses a protected relative-path manifest. The manifest digest and ordered dependency digests qualify a separate protected plan. The [native verifier](../tools/native_dependencies.h) checks the import environment, current lookup candidates and exact bytes before accepting a disk or resident hit. One request can reuse that check across identical manifests. Each subsequent request rechecks its own root and files. See [coverage, restrictions and measurements](NATIVE-EXPANSION-2026-12-17.md).

### Immutable native sequences

The [generator pass](../src/recompyler/_native_generators.py) and [declaration ordering pass](../src/recompyler/_native_order.py) feed the same entry compiler used by direct launches, linked helpers and resident workers. A read-only sequence can own storage. Transfer an unaliased temporary or copy a mutable owner before exposing a tuple. The shared list runtime checks size and descriptor ownership. [Integer reductions](../tools/native_reductions.h) consume a bounded range of that storage. See the [safety and timing results](NATIVE-SEQUENCES-2026-12-17.md).

### Closed scopes and numerical traversal

The planner validates original syntax alongside any transformed tree. [Closure lifting](../src/recompyler/_native_closures.py) preserves lexical reads and [binding normalization](../src/recompyler/_native_bindings.py) proves each original call before removing unused values. Linked applications use the same call rules after module resolution. Explicit package re-exports participate in dependency validation.

A scalar tuple has one typed slot per field. A nonescaping slice carries an owner, logical bounds and an optional index transform. Reads through different helper names refer to the same owner. After inlining, the compiler traces incoming edges from each borrowed read to its snapshot. It declines a path with intervening writes. The [native scans](../tools/native_reductions.h) validate monotone traversal once per reduction. Two adjacent words encode a contiguous interval. Three words encode first index, count and signed step. Both the slot packer and launcher account for implicit operands. See [release evidence](NATIVE-SCOPES-2026-12-17.md).

### Stable setup and terminal sequence results

The [setup pass](../src/recompyler/_native_order.py) finds direct helper references to stable module bindings and propagates required arguments back through callers. It checks the original signature before extending each call. A shadowed dependency, escaping helper, rebinding or premature read disqualifies the transformation. Mutable captures use the caller's descriptor throughout the inlined body.

The [compiler](../src/recompyler/_stencil_compile.py) lowers immediate reverse traversal of numeric storage to the same signed spans as a negative slice. A reversed window keeps the original snapshot boundary. Reversed ranges use checked signed arithmetic to compute the last reachable value, with Python fallback for unrepresentable intermediates. Saved cursors are ineligible.

A two-byte recipe distinguishes integer, binary64 and Boolean lists and tuples and identifies a pinned descriptor. Array objects share numeric storage but retain distinct representation requirements. The [launcher](../tools/native_run.h) checks the allocation, capacity and length before rendering into request-local storage. It publishes only complete results. See [terminal output checks](NATIVE-TERMINAL-2026-12-17.md).

### Ownership through helper calls

An inlined call that returns its argument forwards the original sequence descriptor. A fresh allocation receives its own descriptor at each static call site. A list or tuple constructor can take over a fresh list returned directly to it if that list has no other escape. A named mutable source needs a copy.

[Fixed containers](../src/recompyler/_stencil_products.py) keep an ordered sequence of typed fields. Construction and shallow copies save scalar values and retain references to nested containers. A scalar read from a mutable field must survive subsequent updates. Stores to locals also save any old words still needed by pending assignment targets. The compiler can resolve list identity from the allocation, and can track bare object markers without embedding Python pointers. Unknown identity, a changing field type or a changing mixed layout requires Python.

The compiler expands supported nested results at the final observation. Repeated references read the same live descriptor. The compiler bounds expansion and the launcher checks the remaining output capacity for every fragment, including separators. See [ownership checks and timings](NATIVE-OWNERSHIP-2026-12-17.md).

### Reusing storage in loops

During lowering, the compiler records each repeated allocation and the local bindings that refer to its descriptor. This includes a fresh owner returned from an inlined call. Returning an input leaves its allocation site unchanged. Deferred streams can have multiple possible owners, so the analysis checks them against all repeated sites.

The [control-flow pass](../src/recompyler/_stencil_liveness.py) propagates two kinds of obligations through expanded bytecode. A reset can leave an old binding stale. A path without an assignment can leave a local absent. Both analyses use forward propagation and union at branch joins, including nested loops and zero trips. Each tracks its own facts. A rebinding kills the corresponding stale bit. An actual assignment or successful check establishes presence. Comprehension cleanup can restore a missing binding, so the lowering pass distinguishes temporary shadowing from assignment.

The standalone planner gives eligible local bindings separate descriptor pairs when an earlier value can survive. Each pair maps to one of at most eight physical buffers. A binding takes a reference to its source's current owner. A fresh allocation through a shared pair takes an unused buffer. Mutations update the owner's contents and publish pointer and length changes to every alias. The number of referenced buffers cannot exceed the number of pairs. A shared owner therefore guarantees a free buffer for detachment. A simultaneous assignment retains pending references before redirecting a pair.

Checked scalar and numeric sequence reads with a possible missing binding test a flag at the read. Helper invocations reset flags on entry. A failed check restarts the original program before output. Unsupported virtual values decline. A slice can borrow storage only if the [snapshot check](../src/recompyler/_stencil_compile.py) excludes writes through possible aliases, including a rebinding of a tuple descriptor. Comprehensions use append when resizing through an alias can change the number of iterations.

### Consolidating call and iterator checks

The [closed-tree helpers](../src/recompyler/_native_tree.py) validate positional-only parameters, fixed arity and ordered keywords before passes change signatures. Defaults and flexible arguments remain with the separate binder. Lowering checks the identity and code of both direct helpers and stream callbacks. The standalone namespace and the compiler share iterator and reduction names. Consumers still establish the required cursor representation and evaluation order. The hosted and standalone backends call the same [checked integer power helper](../src/recompyler/ir/_typed_stencil_core.h).

See the [optimization inventory](OPTIMIZATION-INVENTORY.md) and [isolated comparison](NATIVE-GENERATIONS-2026-12-17.md) for coverage, cost and remaining boundaries.

The same tree helpers propagate captures through the incoming calls of nested functions and functions that read module setup values. Each required name carries its original owner. Every caller must see that owner, and calls from the owner must occur after the binding. The two front ends retain their own eligibility checks.

### Boolean values and eager evaluation

The [decoder](../src/recompyler/_stencil_ops.py) preserves value-producing `TO_BOOL` instructions. A conditional branch can consume truth directly. The [compiler](../src/recompyler/_stencil_compile.py) shares the comparison between branches, short-circuit reductions and materialized values. A false branch on an ordered float test must also take the unordered path. Boolean identity compares canonical values only when both operands are known Booleans. A mixed Boolean and integer comparison can have numeric equality and distinct identity.

An owned Boolean sequence uses the integer storage layout. Element kinds survive indexing, copies, helper returns and alias binding. A scan can share integer arithmetic while preserving the result type required by its reducer. The output tags 154 and 155 denote Boolean lists and tuples. The compiler rejects a type-changing store. The hosted compiler also checks that moving an eager producer into a stream cannot discard an exception after an early exit. See the [Boolean study](NATIVE-BOOLEANS-2026-12-17.md).

### First-request cost

The [launcher](../tools/freeze_launcher.py) embeds private planner modules alongside the existing compiler. It only imports the passes needed for a given source. The public module search path stays available for user scripts. The [release builder](../tools/build_release.py) converts bytecode generated during verification to checked hashes so source validation survives extraction with changed timestamps. [Shared tree operations](../src/recompyler/_native_tree.py) preserve the parser's sharing and source locations while avoiding general-purpose copying and collection imports.

The worker keeps the hidden Windows console by default. The opt-in pipe-only mode skips console creation while retaining the job object and explicit handle list. See [release checks and timings](NATIVE-LIFETIME-2026-12-17.md).

The Windows planner can transfer up to two open protected files to the launcher for a single cold retry. These are the plan and, for linked code, its manifest. The launcher derives each path from the current source and ABI, compares file and volume identity, and reads through the matching handle. Failed checks release the handles before ordinary lookup. DPAPI authentication, checksums and import resolution still apply. Handles close before the script runs.

### Shared application planning

The [source planner](../tools/_native_run.py) collects potential normalization passes, stores and local import dependencies in one walk. Facts belong to one syntax tree. Linking and rewriting invalidate them. Compilation still checks original syntax and rejects unsupported bytecode. The launcher imports the ordinary script runner only if it needs that path.

The [driver](../src/recompyler/_native_driver.py) accepts a terminal print either at module scope or in a single isolated zero-argument entry call. It keeps local variables inside a function. Linked callbacks use [lexical scope checks](../src/recompyler/_native_link.py) that distinguish a comprehension's iterable from its targets. A [stable cell](../src/recompyler/_stencil_liveness.py) has one definition outside repeated sites. Its checked reads use the ordinary local assignment analysis.

The [stencil compiler](../src/recompyler/_stencil_compile.py) shares scalar conversions between calls and callbacks. Materialization uses the same traversal as reduction with a consumer that appends every yielded value. A deferred iterator must retain the sequence selected at construction, including through adapters. Rebinding a name leaves that sequence alive. Writes to the sequence remain visible. Both hosted and standalone lowering reject stored iterators that may be consumed repeatedly, including aliases and loads inside a loop. See the [application measurements](NATIVE-APPLICATION-2026-12-17.md).

Module setup and nested functions use [one capture analysis](../src/recompyler/_native_tree.py). Follow calls back to the original binding and check availability at the call site. A later definition may satisfy an earlier function body if execution reaches the definition before the call. The [planner](../tools/_native_run.py) delays importing the stencil compiler until a program reaches lowering.

### Nested numeric sequences

Standalone materialization gives fresh homogeneous rows two private arrays. One stores exclusive row ends and the other stores all elements. For `[[7, 8], [], [9]]` the ends are `[2, 2, 3]` and the data are `[7, 8, 9]`. Looking up a row produces the same bounded window used for a slice. Iteration, indexing, unpacking and numeric scans use its logical length. A saved window retains its own bounds. An immediate inner comprehension can append straight to the data array.

Flattening requires proof that a mutable row has no other observer. A fixed collection can instead hold repeated references and select the actual owner for each use. The [output formatter](../tools/native_run.h) checks the descriptors and bounds before publishing a buffered result. See the [measurements and limits](NATIVE-NESTED-2026-12-17.md).

### Mutable row projections and field types

A projection carries its data owner, checked bounds and row ordinal. [Row lowering](../src/recompyler/_stencil_compile.py) distinguishes live references from snapshots. A write through a live reference must preserve the scalar type. Saving the reference captures its ordinal and bounds. Adjacent empty lists may share both bounds and still be distinct. A copy materializes values before subsequent writes. The proof for ordinary borrowed slices still checks for intervening writes.

A consistent fixed-width row can carry a sequence type for each field. The planner can select a constant field or unpack the row without promoting the numeric values to a common type. The [formatter](../tools/native_run.h) checks the width and container type before using the scalar formatter for each field. A dynamically selected mixed field needs a type proof or fallback.

The [shared syntax utilities](../src/recompyler/_native_tree.py) distinguish references in a comprehension's outer iterable from its bound targets. [Argument binding](../src/recompyler/_native_bindings.py) and [linking](../src/recompyler/_native_link.py) use the same scope boundaries. See the [row and startup measurements](NATIVE-ROWS-2026-12-18.md).

## Resizing rows and selecting fields at runtime

When any operation can change row lengths, the planner refreshes a saved selection's bounds from the owner's end offsets before consumption. An [edit request](../tools/native_run.h) names the owner buffers, ordinal, method, index and value. The [slot allocator](../src/recompyler/_stencil_dependencies.py) preserves the request layout. A live inner cursor can prevent resizing. An outer loop can keep using its ordinal.

Selection from a numeric schema at runtime produces a raw word and a tag. These travel through calls together. A field assignment checks the tag against the schema before storing. Numeric consumers branch on the representation only when they need it. A materialized column keeps the pairs in one allocation. See [dynamic row measurements](NATIVE-DYNAMIC-2026-12-18.md) for cost, fallback and validation.

The [freezer](../tools/freeze_launcher.py) extracts a private subset of the bundled parser for the embedded planner. Public Python imports still use the runtime library. The plan cache identity includes the parser source. Syntax passes share a single copy-and-replace walk where the transformation can identify its replacements before copying.

## Reusable iteration across program boundaries

A stored range supplies a fresh cursor every time a caller or an inlined helper loads it. The [lifetime pass](../src/recompyler/_stencil_liveness.py) accepts a captured loop variable only with a single binding instruction immediately following the loop header, with reads confined to that body. A comprehension may save and restore a private binding. The existing stream lifetime checks still reject stored generators inside a loop.

When an outer list repeats, the [compiler](../src/recompyler/_stencil_compile.py) snapshots the row count and the checked result length. Indexing and traversal check that logical extent before taking the ordinal modulo the original count. The resulting row is an ordinary live reference. A subsequent append to the outer owner cannot extend the repeated period. Slices use the selected row's length for clipping and its start for translation. A shape-changing write to the data buffer invalidates borrowed snapshots.

The same stream traversal feeds checked byte columns, private integer sets and row reductions. An octet column supports numeric reads but never exposes list mutation or tuple formatting. Only the closed launcher can reset a private set on repeated construction. The existing [zero promotion proof](../src/recompyler/_stencil_graph.py) can start at the entry of an inlined scalar scope. Nested consumers share that entry. An empty traversal falls back before a float can be observed in place of integer zero.

The planner uses a common lexical traversal for setup, binding and linking. Retain executable statements in order when lifting passive declarations. An indexed write must target a known private list or one of its aliases. The worker passes cache misses directly to the planning child, which still validates the source and published plan before execution. See the [whole-program study](NATIVE-PROGRAMS-2026-12-18.md).

## Declaration order and object identity

A closed record groups its methods at one declaration site in the [source analysis](../src/recompyler/_native_order.py). A factory can forward an owner, but every initializer must still have its dependencies available at the original call. The compiler keeps the allocation slot for each direct object even if all fields are references. A column projection keeps its original position. The loop pass checks aliases against the reachable allocations and treats a helper return as fresh only when the helper allocated its storage. See [application initialization and ownership](NATIVE-OWNERS-2026-12-18.md).

## Ordered application effects

Use the same [declaration-order analysis](../src/recompyler/_native_order.py) for private setup mutations and calls through helpers and methods. Moving a passive declaration requires every dependency at the original point of use. The executable statements retain their order. An output operation observes all of its arguments after evaluating the last argument. A later mutation can change an owner without changing a previous observation. Snapshot mutable storage with the ordinary sequence copy operation, and use the product renderer for both intermediate and terminal output. A failing guard discards all staged bytes before the child executes the original script. Keep immediate I/O and unknown effects on Python.

A worker without resident plans may skip a speculative source read only when it can prove the recipe directory is absent. Never carry this fact across requests. Recovery after concurrent publication, source changes and disk cleanup still passes through the usual validation. See the [startup and effects study](NATIVE-ORDERED-2026-12-18.md).

## Representation selection before lowering

The [layouts release](NATIVE-LAYOUTS-2026-12-18.md) separates three decisions. The source planner checks whether an application has a possible representation and validates the original program. The bytecode analysis uses bounded operand lookup and direct aliases to choose storage. The compiler still checks every actual write, ownership transfer, index and control-flow join. Missing use information can cause a decline. It cannot authorize a conversion.

An exact numeric list can store a uniform scalar or a sequence of tag and raw value pairs. Use the same choice for constructors, copies and fresh helper results. Store both parts in one owner, translate indices at the boundary and publish length changes to all aliases. Keep an existing owner on a forwarded return. A tagged source does not grant permission to split or rebind nested references.

The [offline profiler](../tools/kernel_lab/profile_native_planning.py) records the first loss, groups reports deterministically and checks retained plans by exact input. A planned program, a validated native load and a reused image are different observations. Keep those measures separate in cost and coverage reports.

## Runtime selection of numeric owners

A selected reference carries the identity of its live allocation and a layout code. The [lowerer](../src/recompyler/_stencil_compile.py) binds these together for indexed collections, control-flow joins and direct returns. The existing compact or paired storage stays with the allocation. Access, iteration and edits dispatch on that layout. Only a value snapshot or an independent copy may repack the contents. The [dependency pass](../src/recompyler/_stencil_dependencies.py) confines variable layouts to closed programs and prevents them from being rebound into fixed-layout descriptors.

[Possible writers](../src/recompyler/_stencil_products.py) include positional helper calls and directly returned parameters. Keep this inference bounded and separate from validity checks. The [dispatch measurements](NATIVE-DISPATCH-2026-12-18.md) compare admitted plans with observed execution on matching sources and requests.

## Conditional arguments and numeric reductions

Join each argument independently on a forward evaluation stack. Keep the possible destinations of a mutation separate from the numeric values it may store. Preserve column facts for compatible groups and share repeated subrows. A selected immutable row carries scalar snapshots and live references to its nested lists. Discard uncertain hints and validate each actual write.

The stream reducers share scalar selection and strict comparison with ordinary expressions. Integer and floating comparisons preserve exact order even when an integer has more than 53 significant bits. The sum accumulator tracks whether CPython has left its fast path separately from the current result type. On Windows x64 the range check applies to each integer operand before promotion, while a running subtotal may be wider. See the [precision results](NATIVE-PRECISION-2026-12-19.md).

## Passing original code to a Python child

The [closed planner](../tools/_native_run.py) and [linker](../src/recompyler/_native_link.py) share import classification. Unsupported top-level standard-library imports stop rewriting. Nested imports still determine whether a negative recipe is valid. A parsed driver can move into the linker after source and scope checks. Never apply pre-link facts to a rewritten module.

A short child script that must run in Python can reuse the code from validation once. Only the original bytes are compiled for this path. The [runner](../src/_recompyler_run.py) rechecks the actual file and compiler environment before execution. This is independent of the persistent script cache. The [entry study](NATIVE-ENTRY-2026-12-19.md) separates child execution with partial native work from a whole worker-resident program.

## Foreground sampling and private results

[Discovery](../src/recompyler/_native_discovery.py) owns the pending-plan lookup. A weak reference must still point at the exact code object. Leave the plan in place during observation and consume it for the live retry. Its raw instructions and decoded facts may be shared across routes. Bindings, arguments and completed calls belong to the current invocation.

[Foreground monitoring](../src/recompyler/_run_training.py) separates eligibility for another start or resume from independent jump and call events. Preserve sampling if screening is uncertain. Only background training consumes path snapshots, synthetic feedback and loop-start counts. A private child can publish a single shared recipe when staging succeeded and no existing script directory needs repair.

[Local consumer facts](../src/recompyler/_stencil_analysis.py) distinguish a single traversal from multiple reads of a private numeric comprehension. Returning a Python list requires a stronger proof than computing its values. Every append must box a new arithmetic result. Check incoming control flow after resolving jumps. A repeated object on a different return edge can require a restart in Python. See the [foreground study](NATIVE-FOREGROUND-2026-12-19.md).

## When to install a first-call plan

Use the same [decoded range operands](../src/recompyler/_stencil_ops.py) for cost estimation and representation selection. Automatic launches and private children can defer a short first traversal after cache lookup. Do this before installation creates synthetic training counts. Preserve real starts and backedges for the [exit trainer](../src/recompyler/_run_training.py). The estimate never substitutes for an execution guard. Keep a bounded pending plan and the caller's probe so another call can install with current inputs. The [layout selector](../src/recompyler/_stencil_compile.py) can independently skip float signatures for direct, unchanged integer bounds when the original argument binding is known.

For eligible straight-line and branching wrappers, [call discovery](../src/recompyler/_native_discovery.py) reserves enough events for each direct call and one possible deferral. Retire sites independently. Keep conservative discovery for indirect calls and wrappers with control flow that could exhaust the budget. The [one-shot study](NATIVE-CALL-COST-2026-12-19.md) measures the cost of attempts, successful installations and cache writes separately.

## Training after native completion

Keep synthetic entry and loop locations separate from the monitor's real counters until exit. The [stencil runtime](../src/recompyler/ir/_typed_stencil_rt.h) can record the extrema of an unboxed integer in the installation's optional observation buffer. The [range analysis](../src/recompyler/_stencil_ops.py) uses the same start, stop and step for first-call admission and an upper estimate over completed calls. Each decision affects compilation cost only. A missing observation leaves training eligible.

The [exit decision](../src/recompyler/_run_training.py) applies to the complete set of entries. A warm pack replaces discovery. Dropping one short entry while training another could strand the first on larger inputs. When all qualify, skip publication and leave the next process free to train. See the [mixed-program regressions](../tests/test_native_oneshot.py) and [measurements](NATIVE-TRIP-BATCH-2026-12-19.md).

## Preserving completed helpers across launches

The [foreground runner](../src/recompyler/_run_training.py) associates an installed helper with its caller, including helpers discovered while installing a partial loop. A caller already running a region needs no additional discovery probe. If an object-bound helper or an entry without a training backedge has a staged recipe, retain its site after the usual number of completed calls. Training can then keep separate entries for unrelated hot loops. Existing layout requirements, including vector and alternate numeric checks, take precedence.

When no function needs detached training, the same call-site file can serve the next process directly. This requires repeated completions and a staged or restored recipe for every active stencil. Otherwise retain discovery. The empty module manifest includes the file stamp so a damaged hint can be rebuilt. [Restoration](../src/_recompyler_run.py) still checks the recipe and live function. Runtime guards can decline even after a successful restore. See [warm helper tests](../tests/test_native_oneshot.py) and the [process study](NATIVE-WARM-RESTORE-2026-12-19.md).

## Expanded positional arguments

The stack before `CALL_FUNCTION_EX` can still hold an arbitrary iterable. The [typed emitter](../src/recompyler/ir/typed.py) checks for an exact positional tuple before acquiring operands for the C call. For other values it preserves the original stack and program counter so CPython performs conversion and binding. This includes tuple subclasses with a custom iterator. Exercise [expanded calls](../tests/test_typed_run_cli.py) with visible effects before the instruction and verify launches after training as well as fresh runs.

## Typed frame writeback

The [typed emitter](../src/recompyler/ir/typed.py) creates a private LLVM function per fixed boxing signature in each entry module. A local write and a stack exit use the same `frame_word` operation. It builds an owned CPython stack word with the normal allocation checks and immortal tag. Each call creates its own result. Virtual tuples and instances keep site-specific layouts and class bindings. The same helper builder emits cold range and slice iterator reconstruction.

Keep dirty and bound tests at the use site. Box the value, publish it in the frame and only then release the previous reference. Object slots retain the existing ownership transfer. A callback can change the live frame. On return, the quiet check and all local validation failures at that callback share one exit. They precede ownership transfer and resume with the same stack and instruction. Never merge failures from distinct calls or from after the transfer. See the [callback and reload regression](../tests/test_typed_tier.py) and [training measurements](NATIVE-FRAME-WORD-2026-12-19.md).

## Restoration through an imported caller

The [cold runner](../src/recompyler/_run_training.py) can record a script caller, an observed imported wrapper and a stencil target as a single path. Hold a weak reference to the wrapper code while sampling. Keep the site's existing success threshold and require an available shared recipe across this boundary. The [warm runner](../src/_recompyler_run.py) groups each caller by its final targets. It starts with the code in the script, resolves the imported caller only when the actual function appears at a monitored call and retires probes as targets resolve. Check shared recipes for imported code separately from script-local records.

Installing a local CALL probe on a trained wrapper can inhibit its earlier native backedge. If the module has trained entries and the wrapper has one recorded target, first try the existing shared recipe for a same-file global named by the wrapper. Require an exact string-keyed namespace, an exact Python function in that namespace and a matching layout key. The recipe checks the actual code and dependencies. A miss leaves live CALL resolution in place. This path never compiles an unobserved branch.

## Recording container sizes on completed calls

The [plan](../src/recompyler/_stencil_ops.py) and [runtime](../src/recompyler/ir/_typed_stencil_rt.h) share the optional 24-byte signed extrema record. Byte 3 selects the scalar range input with 1 or a stencil argument index plus 2 for an exact object list read by a sequence loop. Save the length at entry. Update the low and high values only on native completion. The list length says how much input was available. An early exit may visit fewer elements.

For an object loop with a staged recipe and an observed caller, retain the layout with a mixed pack after two or more completions whose minimum input length meets the existing backedge budget. Other helpers still require the ordinary call limit. Direct publication without a trained pack still requires full coverage at that limit. The extended record stays local to the installation. Restored stencils start with fresh observations. See the [measurement and controls](NATIVE-LIST-EXTENTS-2026-12-19.md).

The run directory key includes the layout path version. The foreground manifest and [worker](../src/recompyler/_run_cache_worker.py) include file stamps for imported layout paths even if there are no typed entries for those modules. The feedback envelope now ends with the dependency policy and layout input stamps. The worker accepts prior short envelopes.

## Warm session lifetime

The [automatic runner](../src/_recompyler_run.py) owns the native session it opens for a trained pack. Register its existing [close method](../src/recompyler/ir/_typed_warm.h) immediately after opening. The interpreter runs exit handlers in reverse registration order. Handlers installed by the script can still call trained functions. The statistics callback can inspect live entries. Restored layouts release their handles before the pack closes. The session then removes its finder, clears the main function watcher, releases watched globals and detaches the remaining entries before interpreter teardown. Explicitly closing a session earlier is safe. A bypassed pack or layout-only launch has no such session.

Closing before teardown matters even when all entries were excluded. The watcher can keep the main globals and objects reachable from them alive past normal module cleanup. The statistics emitted before automatic close do not include this release cost. Use a parent process timer and a separate descendant wait. See the [lifetime tests](../tests/test_launch_setup.py) and [process measurements](NATIVE-WARM-CLOSE-2026-12-19.md).

## Scalar comparison and iterable reduction

[Discovery](../src/recompyler/_native_discovery.py) and [decoded analysis](../src/recompyler/_stencil_analysis.py) share the same conservative iterable check. A min or max name alone no longer justifies treating multiple positional operands as a traversal. An ambiguous call, a possible single input, keyword or expanded arguments, another stream operation or independent loop evidence can still trigger full analysis. This affects the loop requirement only. Scalar comparisons remain available inside larger computations. Actual starts and jumps can still train an ordinary entry.

For hosted numeric results the [compiler](../src/recompyler/_stencil_compile.py) records the accumulator of each positional min or max. Follow scalar copies across branches, loop-carried moves and inlining. If a selected object can reach a numeric return or either word of a pair by copies alone, decline that representation. A fresh box could change Python identity even at exactly the same numeric value. This conservative test can reject a slot overwritten later. Arithmetic may still consume a selection, and closed standalone programs keep their existing output lowering. See the [identity regressions](../tests/test_native_oneshot.py) and [process study](NATIVE-SCALAR-SELECTION-2026-12-19.md).

Both tiers use the same backward walk over possible object transfers in [analysis](../src/recompyler/_stencil_analysis.py). The [typed planner](../src/recompyler/ir/typed.py) follows local assignments, stack parameters, copies and aggregate construction back to positional selections. It then follows nested operands to the inputs that need their original references. Suppress numeric demand for these slots even if an earlier comparison specialized. Otherwise a later call or guard failure could recreate the argument from its numeric value. Arithmetic results end a path.

## Training a traversal over integer rows

The [stencil compiler](../src/recompyler/_stencil_compile.py) carries a Python argument slot through row selection and local copies. Both levels of indexing use the existing subscript observations. The [runtime](../src/recompyler/ir/_typed_stencil_rt.h) intersects eligibility across completed calls for a row argument. Its bit requires an exact list of exact lists larger than the reusable pack limit. Other sequence arguments retain their existing list observations. The training decision still requires repeated use and an ordinary portable loop. Scratch storage and partial exits keep their existing layout paths. A typed load checks the live operand again. See the [tests](../tests/test_typed_run_cli.py) and [paired measurements](NATIVE-ROW-FEEDBACK-2026-12-19.md).

## Sharing generic operations across frame states

The [typed emitter](../src/recompyler/ir/typed.py) acquires strong operands and checks callback and finalizer safety once. When a callback is possible, publish the frame first. Both paths execute the same C API operation and release the same consumed arguments. Failure on the path that skipped publication must publish before unwinding. On success, reload only the path that exposed the frame, validate locals before taking any references and merge changed iterator positions. The operation's value and method receiver are already common. Reload uses the same integer conversion and ownership logic as initial frame entry. The compiler keeps initial entry inline and shares private reload helpers within a module. See the [tests](../tests/test_typed_tier.py) and [measured effects](NATIVE-GENERIC-CALLS-2026-12-19.md).

## Sharing call checks without sharing runtime answers

In [callshape](NATIVE-CALL-CHECKS-2026-12-19.md), the typed emitter checks the release of each owned input at its own call site. That includes the callable itself, since a bound method can have weak references. Only the invocation check is shared by positional argument count. Decode the receiver before joining the two descriptor layouts. Let LLVM inline a unique site. Keep one helper when sites repeat.

A primitive key alone says nothing about arbitrary resident keys. Generic reads, membership and dictionary methods share the exact dictionary lookup proof. Publish before an uncertain operation and reload after it. Do not test a defaultdict for presence before reading it. The trial itself can run Python. Scope warm binding checks to actual dependencies of the generated entry.

## Evidence for starting a trained compiler

The [shared type predicate](../src/recompyler/ir/_adaptive.py) and snapshot decoder have no LLVM dependency. A location must be hot and its code must supply adaptive type evidence. Apply first-tier feedback only to generic instructions at real offsets. The [worker](../src/recompyler/_run_cache_worker.py) tests the completed observations after dependency selection and before allocating a module slot. Skip only a whole module without an eligible observation. Its source remains a manifest dependency. An eligible module keeps its cold helpers, hints and bindings.

The publisher checks individual observations and the emitter checks the supported region. Each may still decline work. The live compiler uses the same admission rule before importing the backend. See [the admission study](NATIVE-TRAINING-EVIDENCE-2026-12-19.md) for scope and later promotion.

### Adjacent private slices

For an exchange of two contiguous slices, the standalone planner proves that both snapshots survive unchanged through the use and verifies the partition after Python clipping. The [exchange operation](NATIVE-SLICE-EXCHANGE-2026-12-20.md) shares its bound pair with the destination slice. The slot allocator pins this pair like the bounds of numeric reductions. The split point in the third operand is a live input. The decoder rejects descriptor overlap and invalid scalar offsets. The runtime checks ownership and ordered bounds against the current length before moving words in place. Existing aliases retain their owner and length.

### Direct numeric iteration on warm launches

The [stencil plan](NATIVE-NUMERIC-ITERATION-2026-12-20.md) matches a sequence step to the actual source argument slot. Object lists use this fact for length sampling. Read-only numeric iterations use it to preserve their guarded layouts at successful call sites. A synthetic start with an untyped iterator can otherwise replace the working layout with a repeatedly deoptimizing entry. A numeric sequence step provides no evidence of the Python container's concrete type. The existing cache and entry checks remain responsible for revalidation.

### Frame synchronization across Python callbacks

The [callback helpers](NATIVE-CALLBACK-FRAME-2026-12-20.md) share the normal frame materializer and loader across synchronization sites within a typed entry. They exchange the bound mask, dirty mask and flattened local fields in one order. A private helper is available for real frame slots numbered below 64 when the two masks and values fit in 64 fields. Wide frames keep the inline path. Publication precedes the callback and ownership is handed to the frame. Only successful validation after the callback transfers it back. A failed reload leaves the edited frame intact. Operand stacks, observer checks, active iterator state, control flow and resume offsets remain site-specific.

### Exact sums over private integer payloads

[Wide numeric scans](NATIVE-WIDE-SCANS-2026-12-20.md) keep an identity column and separate signed quotient and nonnegative remainder columns. Only an identity guard or a complete numeric domain can establish which elements contribute. The tag itself cannot substitute for an opaque value in arithmetic. Both tuple hash consumers and guarded scans use the same checked base-1,000,000,000 operations and terminal carry. Tag 165 lets a closed repeated output reuse a validated numeric field, including tag 163 for two-word integers. Reallocated output storage preserves the start of the rendered element. The engine publishes only complete results.

### Private frequency reductions

[Counter observations](NATIVE-PRIVATE-COUNTS-2026-12-20.md) and typed buffer digests share the import path checks, authenticated absence manifest and immediate terminal observation check. Structural declines can be cached. The presence of a local provider or an uncertain lookup must be rechecked. The counting pass maps exact integers or one-byte values onto a bounded integer column. Pairs pack left to right. The ordinary checked loop, allocation and replay machinery handle updates. The output sink reads a single validated owner and emits sorted nonzero items with the correct Python representation.

### LLVM optimization of offline callback bodies

[Framepasses](NATIVE-FRAME-PASSES-2026-12-20.md) uses the existing marker on a shared reload helper to select a shorter LLVM sequence during offline training. Both paths share API annotations, constrained arithmetic attributes, module verification and target configuration. The offline object identity includes the pass choice. Direct compilation, single-site reloads and numeric kernels without shared frame synchronization retain the default pipeline. No entry or retirement decisions depend on this optimization.

### Inherited sequence and comparison slots

[Slotguard](NATIVE-SLOT-GUARDS-2026-12-20.md) shares the builtin length check and size load between boxed and unboxed lowering. Exact type misses can consult the frame provider for inherited list or tuple length. Specialized iterator creation asks a separate question about the iterator slot. Neither answer authorizes indexing, append, pop or storage adoption. For generic object equality, guard both live comparison slots and reject the final owned release even if both inputs alias. Keep the Python comparison API, propagate failure at its original instruction and resume unproven operations with their operands intact.

### Training evidence at exit

[Callproof](NATIVE-TRAINING-EVIDENCE-2026-12-20.md) separates the decision to train from the choice of type hints. A speculative installation may justify training after repeated misses. The first-tier hints need evidence from the primary body, since another numeric layout has its own observations. Fixed kernels expose their completion count. Before inserting synthetic hot locations, compare completed calls against the larger of monitored Python starts and declined dispatches. Those sources overlap. A hot count above completions keeps the function available to the offline compiler and suppresses its speculative type hints. Existing specialization, list masks and runtime guards retain their roles.

[Integer width](NATIVE-INTEGER-WIDTH-2026-12-20.md) is an optional training observation on the first 64 local slots of eligible frames with at most 64 locals. The worker carries each observed wide integer as a complemented local index in feedback. Code offsets stay nonnegative. The same source traversal underlies return selection, identity and arithmetic analysis. Arithmetic follows inputs only for integer additions, subtractions and multiplications. An observed slot can change representation and the training object key. It cannot establish a live type, eliminate an overflow check on an unboxed operation or authorize a user-defined operation. The frame provider exposes the original immutable integer slots for guarded exact operands.

[Trained loop starts](NATIVE-LOOP-WIDTH-2026-12-20.md) can use a different representation from loop entries at the same function. For a width observation, lower the wide loops first. The normal checked start is eligible if each reachable loop header has a successful lowering, its region covers the original blocks and it avoids a generic operation. Retain the complete profile for cache identity. Existing deoptimization and re-entry preserve work done before overflow, including updates visible to Python. [Start recovery](NATIVE-START-RECOVERY-2026-12-20.md) gives the fork sole control over the miss budget for this split start in offline objects. After 16 consecutive misses, one wide local at the first fallback loop can identify a change. At that same loop require 16 consecutive successful completions with the slot holding a small exact integer. Only the next invocation can retry its original checked start. Require 16 useful starts before another retirement can become eligible. Retired owners remain detached. A site's retired flag describes its current state and aggregate retirements count events.

The [combined release](NATIVE-COMBINED-151-2026-12-20.md) verifies the ordinary compiler alongside the standalone [worker admission and lowering changes](NATIVE-OPCODE-COVERAGE.md). A resident worker route reuses a plan across requests. A typed loop completion occurs inside a Python process and can follow a partial interpreter execution. Keep the two measurements separate.

[Jump and return observations](NATIVE-JUMP-PROBE-2026-12-20.md) fill gaps when installing the first tier disables global jump monitoring. The caller callback can continue through dominant misses up to its usual cap. For an uncovered hot function the training tool can enable local jump and normal return observations together. [Intermediate width](NATIVE-INTERMEDIATE-WIDTH-2026-12-20.md) is sampled once for each distinct backward jump, directly in the callback before disabling the site. At the next normal return with pending jumps, merge their masks and the return mask. Unwinding alone publishes nothing. A later normal invocation of the same code can complete that observation. The existing synthetic start and last jump remain admission hints. Additional recovery sites require both a modeled jump and an actual observation. Only measured entry counters establish native work. Sampling stays in the event callback or its immediate record function because the adapter searches three frames. Merge masks after sampling. Range-derived copies retain their specialized representation unless directly observed wide.

[Overlapping loop entries](NATIVE-LOOP-GROUP-2026-12-20.md) can share offline lowering across different headers within a function. Every target must be selected, independently profitable and reachable inside the lead region with the same incoming value and iterator representations. Use the checked jump instruction to select the header for both the initial state and the fallback destination. Exclude every incoming iterator from virtual construction. Keep per-jump metadata, lazy mapping and retirement even when the cache stores a single immutable payload. Ordinary function starts, explicit compilation and generator entries retain their existing contracts.

[Mixed training](NATIVE-MIXED-RECOVERY-2026-12-20.md) separates two decisions at exit. A first-tier layout that covers useful work can still suppress typed training, and only successful first-tier calls supply synthetic type hints. When a function remains eligible, retain actual modeled jumps from its completed width observation even if small inputs later dominated the first tier. A shared header can have multiple live jump instructions. Record each observed jump and let the typed planner decide which bodies can share generated code.

[Guarded integer division](NATIVE-WIDE-DIVISION-2026-12-20.md) separates observed width sources from predicted growth. Follow floor division and remainder through the shared source graph. Only widen an operation that touches an observed source, so a bounded reduction of a potentially wide power can stay unboxed. Both normal and augmented operators share the exact integer slot table, type checks, ownership and error handling. Before boxing or consuming either operand, require an exact nonzero divisor of one CPython digit. On a miss resume at the original operator. Multidigit division can check signals and reach Python.

[Join41](NATIVE-CLOSED-FRAMES-2026-12-20.md) extends the shared frame compiler at instruction dispatch and call binding. A subclass keeps private class, closure, exception and suspension state during compilation. The ordinary frame path keeps its original call restrictions. Loading an assigned mutable scalar into a closed value copies it before a later store can change that value. Guard function-local snapshots against names missing at loop exits. Check all method declarations for unmodeled hooks. The executable can reuse a checked recipe from a prepared cache without loading the Python runtime.

[DigitRem](NATIVE-INDEXED-REMAINDER-2026-12-20.md) retains the compact start and delays a single-use list or tuple dividend in the loop body. Only borrow across checked local reads, constants and checked sequence reads. Preserve the integer object for fallback until its consumer. Unpack compact values normally. Reduce wider values by digits with a one-digit divisor or mask the low digit for a known power of two. Use the common floor correction for the divisor sign.

[Join51](NATIVE-INTEGER-REDUCTIONS-2026-12-20.md) adds a closed integer reduction pass on a planning miss. Reuse the shared driver, generator input, replacement and name utilities. Resolve imports, helper uses and ranges before rewriting. Prove nonnegative values for digit loops and total, read-only tables for lookups. Retain outer iterable scope, private targets and filter order. Compile the original tree for scope errors and send the new tree through the existing planner. Explicit native publication and ordinary typed training still have distinct launch costs.

[TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) separates observed jumps from installable generator starts and resumes. Jump-only generator profiles keep ordinary discovery open. The worker and typed publisher share entry eligibility, including the existing generator step threshold and a short prefix that unconditionally constructs a function. Preserve full nested and callee observations if the module can produce any entry. Empty worker results retain source dependencies. A later dense run can still pay the full compilation cost.

[Gate48](NATIVE-SHIFT-AND-INTEGRATION-2026-12-21.md) integrates reviewed closed programs, shared argument binding, training eligibility and late discovery. The x64 register emitter and scalar stencil agree on sign extension for large right shifts. Keep the checked count expression and replay negative shifts. Rebuild the checkout adapter when changing its inputs, including shared headers.

[Range49](NATIVE-RANGE-INPUTS-2026-12-21.md) uses the numeric layout table for range parameters. A read-only column can have a separate signed progression layout. The indexed view and stencil dispatcher share the compact iterator check. Each use has its own cursor, and the compiler lowers operations from the decoded instructions again with the new argument kind.

[Entry50b](NATIVE-GENERATOR-CALLEES-2026-12-21.md) reuses the bounded local CALL monitor for unbound generators on fresh automatic runs. One exact list, tuple or range argument can supply a size hint. Otherwise the probe waits for actual nested generator backedges before early installation. Deferred sites retain ordinary discovery. Scheduling evidence never replaces entry guards.

[Edge51b](NATIVE-BRANCH-CALLEES-2026-12-21.md) shares local CALL rearming between training and warm layout recovery. An unseen conditional direction can reset a retired CALL while preserving other events and independent tools. One unsuccessful speculative layout dispatch supplies no synthetic training heat. Real starts and backedges remain available.

[Late52c](NATIVE-LATE-CALLEES-2026-12-21.md) shares first-entry observation between training and warm layout delivery. Branch and subscript hints schedule a bounded set of loop-bearing functions. A natural Python start identifies a caller whose next CALL can supply the live function. Existing guards still decide whether to execute and publish a recipe. Both paths remove local observations on helper code referenced by the installed layouts before native entry.

[Decimal53](NATIVE-DECIMAL-2026-12-21.md) adds private decimal values to the standalone frame emitter and launcher. Decimal helpers use the existing checked instruction offsets, authenticated import dependencies and buffered output. Each request owns its arithmetic context and values. The planner can hoist a closed repeated producer only when its generator target is unused and flags cannot be observed. It preserves every rounded addition. The Windows build statically links the same x64 libmpdec 4.0.0 provider as the bundled CPython build.

[Fold54b](NATIVE-DECIMAL-FOLDS-2026-12-21.md) shares literal range validation between Counter and decimal lowering. A single loop emitter handles both generator sums and explicit decimal updates with an integer induction variable. It separates integer and decimal operations, propagates dependencies through straight-line instructions, shares exact conversions and moves invariant operations before the loop. The last-element check precedes the stride update. Context changes or exceptional status remain subject to the existing guards.

[Wide55b](NATIVE-WIDE-ITERATORS-2026-12-21.md) lowers private integer iterators into the shared frame emitter. It snapshots count arguments and advances through skipped items in order. Wide signed arithmetic uses request-local storage, checked products and a corrected floor quotient. Bounded lists and sums publish through existing output paths only after all guards pass. The two-word sum helper is unchanged.

[Stream56](NATIVE-STREAM-WORDS-2026-12-21.md) shares integer endpoint transfer between the IR domain and the standalone count planner. Successful proofs replace the complete wide pipeline with signed slot instructions, including the accumulator. Other fixed-cost plans count wide helper calls over the exact visited, selected and resumed portions before caching. Dynamic loops retain their runtime guard. Only materialized lists have the 65,536-item limit.

[Depth57](NATIVE-LOOP-DEPTH-2026-12-21.md) shares offline recovery bodies across overlapping loop headers whose stacks are prefixes of the same owned iterator signature. The guarded jump selects the depth and resume address before any optional iterator is read. Failed entry preserves the incoming stack. Dispatch budgets and retirement remain independent per jump.

[Sets58](NATIVE-INTEGER-SETS-2026-12-21.md) checks closed integer and set signatures before lowering private values to signed masks in the existing scalar compiler. Operators and methods share proofs. Set iteration requires an independent integer sum with no observable order. Standalone self-calls reuse the admitted body under the existing signature and frame checks.

[Proof59](NATIVE-SET-ORDER-2026-12-21.md) shares validation helpers between the source planner and frame compiler. For an order-sensitive loop, the set proof follows a unique chain of private assignments and positional arguments to a closed constructor. The target interpreter supplies the exact order. Each function creates one private sequence per distinct order on entry. The portable recipe identity includes the bundled Python DLL.

[Numeric61](NATIVE-NUMERIC-MODULES-2026-12-21.md) lowers ordered module setup, fixed calls and private double arrays through the existing frame compiler and checked scalar operations. Scalar fields are snapshotted before effectful calls. Buffer aliases retain a single owner. The final renderer can reuse the scalar hexadecimal formatter for tuple and list elements. Planning charges inlined statements even when they emit no rows. A guard failure discards buffered output before replay.

[Records62](NATIVE-PRIVATE-RECORDS-2026-12-21.md) extends numeric statement lowering with nullable references and checked inherited dispatch. Record identities and fixed list identities are indices into a private buffer. Common field offsets, one kind per field, guarded headers and list-local bounds preserve state through aliases. Unbound or missing values and exhaustion replay before printing.

[Spatial63](NATIVE-PRIVATE-GRAPHS-2026-12-21.md) shares record layouts, class dispatch, arguments, local bindings and numeric lowering. A growable private buffer holds records and stable reference-list descriptors. A separate bounded stack saves suspended scalar slots at recursive sites. Paired returns use the same checked instructions. The numeric domain distinguishes floats from values that may still be integer zero. Unsupported operations and guard misses replay before output.

[Admit64](NATIVE-ADMISSION-2026-12-21.md) reuses the planner facts pass for empty lists and shares class and method eligibility with numeric lowering. Graph and array paths use the operation table for local append. The offline shared-frame pipeline keeps IR validation and optimization separate from the machine emission level, which participates in the object key.

[Queue65](NATIVE-RECORD-QUEUES-2026-12-21.md) uses the private descriptor for all aliases. Removable lists add a capacity mask and head, with shared logical indexing for iteration, replacement, growth and removal. Empty list subclasses require an inert declaration. Explicit two-argument super calls check the receiver hierarchy and reuse lookup from the next class.

[Share66](NATIVE-SHARED-BODIES-2026-12-21.md) collects function-local syntax facts once per declaration for numeric, record and graph compilation. After instruction exhaustion the graph compiler can reuse a closed dispatch or function body across calls of the same kind and module namespace version. Separate scratch slots preserve caller values. The existing recursion stack stays independent.

[Classes67](NATIVE-CLASS-STATE-2026-12-21.md) shares hierarchy lookup for class methods and instance calls. Bind the actual receiver class, snapshot cell reads, distinguish reference identity from a later rebind and invalidate earlier shared bodies when an inherited binding is overridden.

[Frame69](NATIVE-FRAME-EMISSION-2026-12-21.md) uses the same private frame helper mechanism for default-level offline reference increments and decrements. Repeated sites keep one internal definition. Each site retains the exact ownership operation in order, including deallocation. Training and entry eligibility are unchanged.

[Nested70](NATIVE-NESTED-2026-12-21.md) retries private slot exhaustion with shared method bodies. It summarizes nested writes before allocating storage for live caller values. Guarded fields, global snapshots, buffer lengths and return selectors preserve each caller's observable state. Recursive edges into active bodies replay before output. Physical slots and instructions retain the existing limits.

[Comprehend71](NATIVE-COMPREHENSIONS-2026-12-21.md) resolves simple declaration providers through the existing authenticated dependency graph. Standard module origins and possible local shadows are validated separately. Private record comprehensions use shared call storage, tagged scalar elements, stable numeric tuple sorting and the existing integer and nested tuple hash helpers. A heap boundary guard permits reuse across an invariant generator only when writes remain private to the iteration.

[Sequence72](NATIVE-SEQUENCES-2026-12-21.md) shares slot coloring across method graphs and private recursive frames. Nonmemoized calls copy pinned scalar arguments and rewind request-local list storage to the frame entry boundary. The compiler rejects stores of nested lists inside recursion. Digit strings survive through buffered output. Observable integer set traversal follows the bounded clean CPython table layout. Small immutable sets use checked masks only where order cannot affect results. The provider dependency graph guards direct bisect imports.

[Plan73](NATIVE-PLANNING-COST-2026-12-21.md) collects record syntax once for compatible graph and record attempts on an unchanged module. Emission state and speculative layout changes stay local. The allocator records the virtual occupants of each physical slot. Testing disjointness against the current conflict set preserves fixed slots, preferred moves and first-fit order.

[Chain74](NATIVE-ENTRY-PATHS-2026-12-21.md) refines the same minimum-work check for automatic cached starts. At a forward join, compute the maximum prefix length and separately propagate whether a prefix avoided generic calls. Decline only if all complete paths must cross a call and none reaches the existing floor. Leave uncertain paths, loops, explicit compilation and later observations alone.

[Frame75](NATIVE-IR-GRAPH-REUSE-2026-12-21.md) shares original verified bytecode graphs across callee plans and roots in one training publication. The table is keyed by function, with code identity checked on every hit. Explicit nested graphs bypass it. Per-call type inference and mutable lowering decisions remain local. The table never enters the serialized object store.

[Frame76](NATIVE-FRAME-SHARING-2026-12-21.md) records restoration positions until the first numeric list adoption. The emitter then allocates the buffer in the entry block, emits direct calls at later sites and fills earlier sites during finalization. This preserves restoration on a backedge to a previously emitted block. Bodies without adoption have no restore wrapper or list arena.

[Start77](NATIVE-START-ADMISSION-2026-12-21.md) distinguishes eligibility of a function start from readiness to publish a script-wide pack. The automatic trainer keeps the 16-visit snapshot threshold and observes otherwise isolated ordinary starts up to the existing 64-call threshold. A qualifying peer keeps the entire snapshot. A run with only brief starts can exit without closing later discovery.

[Watch78](NATIVE-FRAME-OBSERVERS-2026-12-21.md) moves the live observer check into the shared frame reload operation. The helper receives the frame and thread and derives the locals pointer using the entry layout. Every call rechecks observer and event state before loading locals. Each caller keeps its own continuation and stack. Wide frames retain the inline check.

[Prefix79](NATIVE-CALLBACK-PREFIX-2026-12-21.md) tracks the provenance of frame-backed fast loads across callbacks. The consumer and interpreter continuation preserve the borrowed reference. This depends on the fork’s fast-local lifetime proof and the frame proxy retaining overwritten values. Region traversal accepts a stopping predicate, shared by mandatory call and generic operation checks. Short automatic object loops can skip the outer compiled entry while leaving a descriptor or callee eligible.

[Pay80](NATIVE-TRAINING-VALUE-2026-12-21.md) adds a temporary layout route for large, short automatic profiles with a proven foreground loop. Only the ordinary reader accepts the extra manifest field. It checks the tuning key, validates the existing seven fields and consumes a bounded use by atomic replacement after rechecking the record under the build lease. Changed arguments or an exhausted count reopen discovery. Explicit tuning requests a full generation before comparing execution routes.

[Scope81](NATIVE-CALL-COST-2026-12-21.md) tracks the longest path before and after the first generic call in the same forward traversal. A pure local write before that call can require publication to the observed frame, so it earns no credit toward automatic entry. A fused load and work following the call still count. This applies to one or more blocks and keeps a call-free return eligible. The emitter and frame lifetime rules are unchanged.

[Loop82](NATIVE-LOOP-COST-2026-12-21.md) reuses the region traversal for automatic starts and nested loop entries. For cost estimation only, follow the next-item edge of observed iterators until a generic operation or forced exit. A local backedge, a long prefix or supported arithmetic preserves eligibility. The outer entry considers hot headers only within its own observed jump range. Shared and individual emission cache this decision per plan, entry, event and count of forced exits. Actual control flow still handles empty iterators.

[Route83](NATIVE-LOOP-ROUTES-2026-12-21.md) allows mixed iterator representations in one native image. Validate the incoming jump and frame depth first. At each position, select only the matching iterator representation and pass its state to the correct header. Identical representations share a load. Other stack words still require identical signatures. Each jump keeps independent feedback and recovery.

[Source84](NATIVE-SOURCE-2026-12-21.md) attempts a closed integer source plan on opt-in standalone cache misses before loading Python. The target runtime generates its operator table from the shared integer mapping. Both planners use the same decoder, arithmetic, user-bound recipe protection and output sink. A source plan is still subject to input and execution guards. The launcher reloads the source and reopens the authenticated record before execution. Output descriptor 174 is an empty capture. An absent descriptor on RET_NONE still means a Python None result.

[Engine85](NATIVE-ENGINE-SOURCE-2026-12-21.md) makes the same source planner available on worker misses. Both saved and newly created plans enter through the authenticated reader. An unavailable cache leaves the live table intact. A guard failure goes directly to a child with the original arguments, even if an image has already been created. A first native success followed by continued reuse now counts separately from a first child followed by native success and reuse.

[Facts86](NATIVE-RECORD-FACTS-2026-12-21.md) shares necessary syntax checks between the source planner and record and graph compilers. A class assignment, module loop or direct collection output can rule out an attempt before the compiler loads. These checks cannot authorize a recipe. Preserve dependency visits and facts needed by nested graphs, including facts obtained during earlier attempts.

[Views87](NATIVE-SOURCE-VIEWS-2026-12-21.md) extends the shared source reader with private integer owners and read-only views. A view holds a reference to its owner plus captured contiguous bounds. Avoid exposing owner addresses to scalar operations. Direct builtin calls require a binding proof. Range construction, indexed loads, repeated vectors, truth reductions and checked sums use existing runtime helpers. A loop with a fresh target and a single accumulation over the same owner may use the builtin sum operation. Earlier bindings remain live and prevent this fold.

[Streams89](NATIVE-STREAM-CALLS-2026-12-22.md) shares fixed-signature checking between private call normalization and numeric stream analysis. A named producer may keep an arithmetic leaf call in its value or predicate when the lexical proof protects that declaration. Pass helper signatures explicitly. The default numeric proof still excludes calls. Use independent_setup to validate assignments before the last declaration. Preserve call position and let the existing inline compiler decide how to consume the stream.

[Returns90](NATIVE-OPTIONAL-RETURNS-2026-12-22.md) keeps optional numeric results in the existing standalone return mechanism. A real None edge in a mixed numeric helper exits before the caller uses the result. Earlier unresolved None jumps can become replay exits when the first numeric result appears. Uniform None and hosted calls retain their rules. The module ordering proof also protects names stored as strings by pattern captures. Single-element list literals used by matches share ordinary list construction.

[Helpers91](NATIVE-STREAM-HELPERS-2026-12-22.md) shares pattern_binding and local_deletion between helper analysis and declaration ordering. stream_helpers retains the arithmetic check, then proves local bindings and effects of more complex helpers. It returns signatures and approved AST nodes. Keep permissions specific to those nodes. Never transfer a helper's authorization to an unrelated match or deletion in another scope. Leave short circuiting, operand typing and replay in the existing execution path.

[Rows92](NATIVE-SOURCE-ROWS-2026-12-22.md) keeps nested integer rows in flat private data plus cumulative offsets. Views refer to an owner and captured bounds. Validate relative indices before adding the owner offset. The source reader shares iteration between constructors and generator sums, which consume each item directly. Virtual repetition shares RC_SEQ_MAX_ITEMS with private sequence storage. A single pass over the repeated period requires an independent additive contribution proof. Otherwise iterate the logical length.

[Strides93](NATIVE-SOURCE-STRIDES-2026-12-22.md) resolves plain module sys imports at execution order and looks up availability when a private call is expanded. None may mark a slice component. It is excluded from scalar and sequence consumers. Signed views use first, count and step. Share owner positions across indices, constructors, loops, generator sums and the checked signed reduction helpers. Sequential row traversal restarts per period when contributions depend on earlier iterations. Explicit row indices still check logical bounds before translation.

[Collections94](NATIVE-SOURCE-COLLECTIONS-2026-12-22.md) shares the constructor and generator iteration path with private byte sequences and set cardinality. Numeric byte lengths and each produced item use the same bounds guard as lazy range spans. Private bytes and bytearray use read-only integer storage. Integer sets use the shared map helpers. A captured size has its own kind, separate from scalars and sequences. Only len copies it into an integer. One map handle per active nesting level is safe while all observable aliases retain just that size.

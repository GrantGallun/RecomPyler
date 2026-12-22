# Native coverage for 41 more CPython instruction cases

Sixteen workloads that previously launched a child on each request now reach native reuse. These are original functions, methods and class bodies from CPython 3.14.4 with small drivers. The [previous 19 cases](REAL-OPCODE-CASES.md) exercised 10 of the 51 instructions under investigation. Stock instruction monitoring found all 41 remaining instructions here. The packaged candidate traced each target through its bytecode handlers and returned a native recipe.

The new cases provide example coverage. They cannot establish general Python compatibility. No upstream library or application as a whole is claimed to compile. A small driver supplies the missing environment, such as a private queue monitor, an attribute container, a template checker or the coroutine completion protocol. No GUI, event loop, real lock or XML library is initialized by the compiler.

## Measurements

The median first request across cases changed from 50.529 to 49.764 ms. Eight case medians fell and eight rose. The median repeat request changed from 35.780 to 0.336 ms. The median of individual repeat ratios was 110.6×. All 96 paired repeat comparisons favored the candidate. The largest first-request regression was the XML child factory, up from 53.762 to 62.029 ms.

The control started a fresh child for every request. The candidate used a child for its first request, native execution for its second and reuse for the next five. Every request matched stock output, exit status and empty stderr. Most of the measured advantage comes from avoiding another process launch. Several cases reduce to constants. The longer native loops cover 45,000 forwarded calls, 32,000 async elements, 50,000 delegated elements, 7,000 caught closure errors and 12,000 named exception-group iterations.

| Program | First before (ms) | First after (ms) | Repeat before (ms) | Repeat after (ms) | First wins out of 6 | Stencil rows |
|---|---:|---:|---:|---:|---:|---:|
| [Template values](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_string/test_templatelib.py#L91-L102) | 49.221 | 49.705 | 34.837 | 0.330 | 2 | 6 |
| [Named exception group](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_sys_settrace.py#L1448-L1456) | 55.427 | 47.183 | 42.950 | 0.349 | 6 | 13 |
| [Tk default root](https://github.com/python/cpython/blob/v3.14.4/Lib/tkinter/__init__.py#L305-L316) | 47.845 | 49.476 | 35.017 | 0.345 | 2 | 2 |
| [Lazy class annotations](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_opcodes.py#L48-L53) | 52.383 | 50.197 | 39.286 | 0.342 | 4 | 2 |
| [Class namespace lookup](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_scope.py#L774-L776) | 47.174 | 47.822 | 35.713 | 0.322 | 2 | 4 |
| [Stringized field](https://github.com/python/cpython/blob/v3.14.4/Lib/test/typinganndata/ann_module5.py#L9-L10) · [source 2](https://github.com/python/cpython/blob/v3.14.4/Lib/test/typinganndata/ann_module5.py#L3-L3) | 43.398 | 49.830 | 34.021 | 0.777 | 1 | 4 |
| [Inherited teardown](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_ttk/test_extensions.py#L202-L204) | 40.703 | 43.245 | 32.462 | 0.295 | 1 | 4 |
| [Queue accounting](https://github.com/python/cpython/blob/v3.14.4/Lib/queue.py#L72-L92) | 48.499 | 49.876 | 35.846 | 0.304 | 3 | 14 |
| [Deleted closure cell](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_scope.py#L333-L338) | 57.037 | 49.674 | 43.903 | 0.351 | 6 | 13 |
| [Async collection](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_unittest/testmock/testasync.py#L757-L762) · [source 2](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_coroutines.py#L777-L778) | 55.445 | 51.345 | 41.422 | 0.394 | 5 | 18 |
| [Delegation and close](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_yield_from.py#L973-L974) · [source 2](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_yield_from.py#L976-L977) | 51.837 | 50.006 | 40.158 | 0.436 | 5 | 20 |
| [Mapping pattern](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_patma.py#L2266-L2271) | 46.749 | 49.822 | 35.672 | 0.306 | 2 | 4 |
| [Sequence pattern](https://github.com/python/cpython/blob/v3.14.4/Lib/test/test_patma.py#L2249-L2254) | 60.817 | 50.210 | 38.483 | 0.314 | 4 | 6 |
| [XML child factory](https://github.com/python/cpython/blob/v3.14.4/Lib/xml/etree/ElementTree.py#L419-L434) | 53.762 | 62.029 | 34.718 | 0.322 | 2 | 8 |
| [Argument forwarding](https://github.com/python/cpython/blob/v3.14.4/Lib/operator.py#L234-L236) · [source 2](https://github.com/python/cpython/blob/v3.14.4/Lib/operator.py#L128-L130) | 55.064 | 48.111 | 43.867 | 0.350 | 6 | 12 |
| [Top-level package](https://github.com/python/cpython/blob/v3.14.4/Lib/importlib/metadata/__init__.py#L1054-L1059) | 47.189 | 46.566 | 34.557 | 0.326 | 4 | 2 |

The [source manifest](../tools/kernel_lab/coverage41.json) contains the full upstream file hashes, line ranges, required scopes and complete drivers. The [evidence](coverage41-evidence.json) includes all 1,344 timed requests, instruction site counts, packaged handler traces, bytecode recipe sizes, execution routes and SHA-256 digests. The [runner](../tools/kernel_lab/coverage41.py) checks the original file before extracting each source range and normalizes only line endings and enclosing indentation. It rejects a missing stock instruction, missing handler, changed source, incorrect output or unexpected route.

## Which instructions ran

| Workload | Verified CPython instructions |
|---|---|
| Template values | `BUILD_TEMPLATE`, `BUILD_INTERPOLATION` |
| Named exception group | `CHECK_EG_MATCH`, `CALL_INTRINSIC_2`, `DELETE_FAST`, `PUSH_EXC_INFO`, `POP_EXCEPT`, `RAISE_VARARGS` |
| Tk default root | `STORE_GLOBAL`, `DELETE_GLOBAL` |
| Lazy class annotations | `DELETE_NAME`, `LOAD_LOCALS`, `LOAD_FROM_DICT_OR_GLOBALS`, `LOAD_BUILD_CLASS`, `CHECK_EXC_MATCH` |
| Class namespace lookup | `LOAD_FROM_DICT_OR_DEREF`, `LOAD_LOCALS` |
| Stringized field | `IMPORT_FROM`, `SETUP_ANNOTATIONS` |
| Inherited teardown | `DELETE_ATTR`, `LOAD_SUPER_ATTR` |
| Queue accounting | `LOAD_SPECIAL`, `WITH_EXCEPT_START`, `RERAISE` |
| Deleted closure cell | `DELETE_DEREF` |
| Async collection | `GET_AITER`, `GET_ANEXT`, `END_ASYNC_FOR`, `GET_AWAITABLE`, `SEND`, `END_SEND` |
| Delegation and close | `GET_YIELD_FROM_ITER`, `CLEANUP_THROW`, `SEND`, `END_SEND` |
| Mapping pattern | `MATCH_KEYS`, `MATCH_MAPPING`, `GET_LEN`, `DELETE_SUBSCR` |
| Sequence pattern | `MATCH_SEQUENCE`, `GET_LEN`, `DELETE_SUBSCR` |
| XML child factory | `DICT_UPDATE` |
| Argument forwarding | `DICT_MERGE`, `CALL_INTRINSIC_1` |
| Top-level package | `UNPACK_EX` |

## Scope and limits

The [closed-frame compiler](../src/recompyler/_native_closed_frames.py) specializes private state while the [frame emitter](../src/recompyler/_stencil_frames.py) emits checked scalar instructions. It never imports or calls application functions at planning time. Branches over known integer computations get an emitted guard. An unsuccessful proof discards the recipe. The [standalone planner](../tools/_native_run.py) keeps the standard-library provider check for the future import.

* **Templates and patterns.** Exact interpolation values and static tuples can be projected and compared. Mapping and sequence patterns operate on private builtin containers. A function's locals snapshot can drop a key independently of the local slots. Starred unpacking preserves both ends. Arbitrary descriptors, custom mapping hooks and escaping objects remain unsupported.
* **Calls and state.** The binder handles a private positional signature, optional defaults, extra positional arguments and keyword maps. It distinguishes overwriting an entry from duplicate call keywords. The class path supports a single private base, captured class bindings, lazy annotation namespaces and normal instance fields. The Tk example checks the observable flag after deletion without touching real GUI state.
* **Exceptions.** Named exception-group cleanup releases the target. An unbound closure cell raises at its read and routes to the caller's exception table. The queue method takes both a successful path and a failing path through a nonsuppressing context. The compiler declines observable tracebacks, arbitrary context protocols, exception groups it cannot close and unhandled errors.
* **Iteration.** A private range can be delegated and explicitly closed. An immediate async chain with an append-only collection can carry sum and count in native slots. An external suspension, arbitrary throw, escaped iterator or unawaited coroutine remains outside this path.

## Reproduction and validation

These are separate private builds from a snapshot of the uncommitted checkout at historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602`. They are independent of the shared MixedEdges and WideProof checkpoint timings. The benchmark alternated build order over six rounds with fresh worker caches. The first request includes worker startup and preparation. The repeat statistic takes the median of the final five requests per round and the median across rounds. Small cold differences can reflect concurrent system load.

| Build | ZIP SHA-256 |
|---|---|
| cases41-lab/.cache/before | `bfb18f4598e9eb665e594c77956a209d8f50980efe5ef509b2cd1d71a78fc552` |
| cases41-lab/.cache/candidate | `3dfdae38e2d6b738d0e4c4f9b892b2b42e4607d5d3c522bc77223d49513f4a21` |

Use stock Windows CPython 3.14.4 with its full Lib/test files and two trusted portable release directories. The runner accepts a different library root through `--lib`. The executable must be under `final/*/recompyler.exe` on both sides.

```powershell
py -3.14 -I -B tools/kernel_lab/coverage41.py --baseline .cache/before --candidate .cache/candidate --output .cache/candidate/bench.json --rounds 6 --steady 5
```

The private candidate passed 359 targeted tests, including [the new cases](../tests/test_coverage41.py) and changed-input checks. All 37 earlier opcode controls and the 19 previous real workloads also matched 168 stock responses and retained native reuse in a separate route check. No shared release or 159-application residency result is implied.

# Worker G report

## Native object cache

`compile_typed(function, cache=directory)` reads through a local cache on the native-frame fork. `install=False` can populate it offline. A later process can pass `cache_only=True` to load existing entries and let cache misses run in the interpreter. This mode raises `UnsupportedBytecode` on a miss. The directory holds executable machine code and must be trusted.

Each record contains MCJIT's optimized object bytes for every compiled entry of one code object, plus its events, bytecode PCs, entry offsets, external names, and object relocations. The key includes the loaded fork DLL and frame provider binaries, compiler sources including `typed.py`, the LLVM version and target, the original marshaled code including constants, names and frame layout, and typed compile options. Files carry a checksum and publish by atomic replacement.

Static CPython addresses use offsets from the DLL base. LLVM switch cases use offsets for static types and method definitions. Heap builtin callables such as `len` and the `math` functions use relocatable identity comparisons. Heap symbols use stable descriptor names. Code-owned constants and names, root globals and builtins, qualified function and type references, module dictionaries, and private runtime types are resolved against the loading process. A bound source constant retains its identity. Inline dependencies use one code snapshot per load and must match the compiled code hash. Unresolvable objects and identity mismatches decline the record.

A cache hit resolves and checks the entire entry table before linking the object bytes with MCJIT. It creates fresh execution owners and calls the existing fork installer for starts, backedges, and generator entries. Entry budgets start fresh and runtime deoptimization and observer checks still apply. Cached loading skips bytecode planning, IR emission, LLVM optimization, and machine-code generation. Compilation without a cache keeps the raw-address default.

## Whole-process timing

Windows x64 with the supplied `launch.py` function enumeration and `w_*.py` scripts at 50 repetitions. Each module has one empty-directory cold run and ten fresh-process warm, plain-fork, and stock trials. Trial order alternated. Plain fork runs use the same executable as the typed modes. Whole-process time includes Python launch and exit. All four modes produced identical output for each workload.

| Workload | Stock plain ms | Fork plain ms | Typed cold ms | Typed warm ms | Paired warm minus fork plain ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| difflib | 70.5 | 142.8 | 36644.7 | 500.7 | +356.0 |
| statistics | 468.0 | 688.8 | 26394.9 | 946.9 | +255.3 |
| textwrap | 131.3 | 225.2 | 21719.9 | 553.7 | +328.2 |
| colorsys | 323.6 | 563.1 | 3784.2 | 868.3 | +305.2 |

Warm loading eliminated LLVM compilation on every hit. All four warm workloads still took longer than both plain baselines. Importing the typed tier accounts for most of the fixed warm overhead. The warm difflib and statistics workload bodies ran faster than their interpreted fork counterparts. Those savings were smaller than the import and cache setup costs.

| Workload | Cache state | Typed and target imports ms | Compile or load and install ms | Run ms | Outside launcher clock ms |
| --- | --- | ---: | ---: | ---: | ---: |
| difflib | cold | 279.2 | 31847.6 | 21.5 | 4496.4 |
| difflib | warm | 280.3 | 80.7 | 21.5 | 116.7 |
| statistics | cold | 276.8 | 22304.1 | 444.9 | 3369.2 |
| statistics | warm | 287.3 | 91.9 | 445.5 | 119.1 |
| textwrap | cold | 273.5 | 18650.8 | 111.0 | 2684.6 |
| textwrap | warm | 268.4 | 60.7 | 105.4 | 115.5 |
| colorsys | cold | 270.2 | 2751.4 | 507.4 | 255.2 |
| colorsys | warm | 267.7 | 46.0 | 442.2 | 113.6 |

The outside-clock column combines interpreter and launcher startup before the first timestamp with shutdown after the last timestamp. Cold rows are individual accounts. Warm columns are independent medians and can differ slightly from the median whole-process sum.

The per-function medians cover successful admissions. Cold includes preparation, compilation, storage, and installation. Warm includes lookup, relocation, linking, and installation. The first warm function also pays for the fork and compiler fingerprint and native LLVM initialization.

| Workload | Median cold function ms | Median warm function µs | Warm median after first function µs | First warm function ms |
| --- | ---: | ---: | ---: | ---: |
| difflib | 213.0 | 870 | 847 | 40.9 |
| statistics | 207.9 | 810 | 806 | 41.2 |
| textwrap | 322.3 | 1,444 | 1,433 | 40.6 |
| colorsys | 220.5 | 1,042 | 996 | 40.4 |

The `release-*.jsonl` logs under `.cache/g/` record the individual results and stages. The shared timing lock was held for one workload cohort at a time with acquisitions and releases in `COORD/messages.log`.

## Cache coverage and verification

| Workload | Cache records and hits per warm process | Existing typed declines | Disk MiB |
| --- | ---: | ---: | ---: |
| difflib | 30 | 13 | 2.48 |
| statistics | 57 | 1 | 2.17 |
| textwrap | 14 | 0 | 1.40 |
| colorsys | 7 | 0 | 0.30 |

None of the 108 admitted benchmark functions had an uncacheable relocation. A separate local-function probe installed in process and omitted the artifact, counting one unqualified function and one unowned code object. Unsupported exact code-constant types, such as the buffer object in the regression test, also bypass caching. Debug callbacks use process-local symbols and disable disk caching.

- Fork typed gate passed 101 tests in each of four runs. The original three typed files ran in forward and reverse order, each with raw and relocatable addresses, with the cache tests appended.
- Stock Python 3.14.4 typed gate passed 80 tests with 21 skips.
- Separate producer and consumer processes verified exact results, source constant and attribute-name identity, start and backedge entries, generators, changed scopes, deoptimization, observer delivery, changed inline code, and damaged-record fallback. The warm subprocess disabled planning and emission.
- An emitted-IR census covered 17 modules and 415,730 IR lines from eight functions, including leaf, float ratio, and list-method cases with debug callbacks enabled. None of the seven distinct decimal literals with nine or more digits mapped to a live object, tagged pointer, Python DLL address, or callback.

## Open work

The end-to-end target requires reducing startup overhead and improving the native regions that run the selected workloads. The first cache lookup pays for build fingerprinting and LLVM initialization. Every hit reads and links individual entry objects, even when the script never calls the function. Process startup and teardown also contribute to whole-process time. A module index or grouped loading would be separate ways to reduce these costs. Hot functions can still be recompiled with raw pointers in process, but the cache does not implement automatic tier-up.

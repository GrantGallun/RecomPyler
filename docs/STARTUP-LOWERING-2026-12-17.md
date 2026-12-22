# Startup and repeated native lowering

December 17, 2026

## Scope

Automatic local sessions still use a real private bytecode directory. This keeps CPython fallback loaders from consuming a stale same-length, same-timestamp .pyc in the project or caller's cache. The [session runner](../src/recompyler/_session.py) creates a random directory with private permissions and the normal creation audit event under the configured temporary root. It removes an empty directory directly. If a loader wrote bytecode it checks directory identity before recursive cleanup. A preloaded tempfile module, an unknown temporary root or an allocation failure uses the standard temporary directory implementation. Changed-source children still get a separate prefix.

The portable launcher now embeds the automatic session policy. The import path uses CPython's existing filesystem import machinery and the native session uses built-in type definitions when available. The public contextvars import still performs its standard registration. In a cold helper profile, the previous build spent 19.45 ms in the tempfile import tree. The new profile loaded neither tempfile nor shutil in that case. These profiles identify work and are separate from the timed pairs.

## What the engine skips

1. The [native session](../src/recompyler/_session_native.py) retains up to 16 decoded library plans under weak code identity. Plans with nested code or potentially user-owned constants do not survive job teardown. A new module still gets live globals, functions, guards and counters. This works even when persistent stencil storage is disabled.
2. The [shared stencil cache](../src/recompyler/_stencil_cache.py) remembers up to 64 lowering keys by exact weak code identity and SIMD mode. It decodes up to 64 immutable instruction records of at most 32 KiB each, keyed by all the protected payload bytes after verification. Larger or mutable records still load normally. Every installation resolves current bindings and allocates fresh observation state.
3. The [native stitcher](../src/recompyler/ir/_typed_stencil_rt.h) validates every operand, branch target, slot boundary, terminator and applicable SIMD and storage constraint. It then compares all six parsed fields per instruction and the effective fusion setting against released pages. An exact match skips layout, patching and image comparison. It retains GIL requirements and restores per-body fusion counters, including for multiple regions. Whole-function stencils, backedge regions and numeric leaves use this same path.
4. A plan contains only a numeric copy of the operands and execution metadata. It owns no Python references. It follows its page into and out of the existing exclusive-owner pool and is freed on eviction, replacement or shutdown. The extra non-executable payload is capped at 4 KiB per eligible page, at most 256 KiB across 64 idle pages plus allocator overhead. Plans that do not fit still use the usual full assembly and exact-byte page comparison where eligible. Uncertified pages bypass both shortcuts.

The new counters in `adapter.stencil_page_stats()` distinguish `stitched` (layout and assembly attempts) from `plan_hits` (assembly avoided). The pre-existing `reused` count includes both plan hits and exact matches after assembly. Counters measure engine work, not hardware instructions.

## Full process measurements

The [session comparison](../tools/bench_session_imports.py) ran four trusted scripts from the prior measurement directory, alternating portable builds over 12 pairs per row. Times are medians in milliseconds from process creation through shutdown. Each launch checked stdout against the bundled interpreter. Separate untimed runs verified isolation choices and native hits. The two helper case applies aliases and mutates a module variable each job.

| Automatic session | Bytecode writes | Single job, previous → new | Wins | 300 jobs, previous → new | Wins |
| --- | --- | ---: | ---: | ---: | ---: |
| No helper | Off | 23.944 → 21.438 | 8/12 | 31.434 → 25.602 | 10/12 |
| One helper | Off | 45.377 → 25.628 | 12/12 | 64.571 → 44.740 | 12/12 |
| Two helpers | Off | 46.243 → 25.363 | 12/12 | 89.048 → 63.020 | 12/12 |
| Native loop | Off | 46.177 → 28.368 | 11/12 | 88.077 → 62.341 | 10/12 |
| No helper | On | 24.207 → 21.653 | 10/12 | 30.266 → 27.328 | 9/12 |
| One helper | On | 44.539 → 25.909 | 12/12 | 67.891 → 47.277 | 12/12 |
| Two helpers | On | 46.368 → 26.474 | 12/12 | 82.917 → 62.255 | 12/12 |
| Native loop | On | 47.883 → 28.850 | 12/12 | 100.226 → 74.342 | 12/12 |

The three helper sessions took 39–45% less time for one job and 25–31% less across 300 jobs. Native jobs kept all 300 native hits. The 300-job cases compiled one or two helpers and reused their code 299 or 598 times, unchanged from the previous build.

## Steady execution with fresh modules

A separate probe ran 12 alternating pairs using each packaged interpreter. It created a new module and current globals for each job, with six warmups and 300 measured jobs per process. It checked every result against the expected value. The numeric case used persistent recipes. The list and range cases disabled them to measure in-process reuse independently.

| Case | Old µs/job | New µs/job | Faster pairs | Range emissions, old → new | New plan hits |
| --- | ---: | ---: | ---: | ---: | ---: |
| No native loop | 9.772 | 10.075 | 6/12 | 0 → 0 | 0 |
| Numeric loop | 37.468 | 32.431 | 9/12 | 0 → 0 | 300 |
| List comprehension | 156.296 | 89.171 | 12/12 | 300 → 0 | 300 |
| Range reduction | 170.173 | 106.468 | 12/12 | 300 → 0 | 300 |

Each native case retained 300 hits in each build. Both versions reused 300 executable pages per native case. The prior runtime always assembled an image before matching those pages. The new runtime recorded zero assemblies during each measured batch. A first installation, a changed program or eviction can still require work. The no-loop control moved slightly against the new build.

## Standalone controls

Warm `run` launches were mixed. The second sample reused the same published caches, checked the warm route and native hit counts in a separate launch, and then alternated the two launchers without statistics. Each cell reports median milliseconds from the previous to the new build.

| Case | First 12 pairs | Next 32 pairs | New wins in second sample |
| --- | ---: | ---: | ---: |
| Package, 4,000 calls | 24.472 → 24.529 | 25.413 → 25.637 | 16/32 |
| Package, 400,000 calls | 56.023 → 57.005 | 52.052 → 51.673 | 15/32 |
| Main, 4,000 calls | 22.292 → 21.718 | 22.816 → 22.305 | 21/32 |
| Main, 400,000 calls | 48.822 → 50.459 | 53.090 → 52.361 | 16/32 |
| Package, 24 functions and 96,000 calls | 30.493 → 33.130 | 31.720 → 32.555 | 17/32 |

The largest package was slower by median in both samples. Its second sample split almost evenly by pair. No consistent standalone launch speedup was established. Startup of a new process and native binding still cost time.

## Verification

- The debug allocator selection passed 1,305 tests and 20 subtests with one existing deprecation warning. Seven optional tests skipped there and passed in the 317-test tracking run. CLI tests passed 106. The typed tier passed 108. Counts overlap.
- [Private cache tests](../tests/test_session_bytecode_isolation.py) cover both write settings, custom pycache prefixes, editor saves with restored timestamps, fresh child execution, cold allocation, exceptions and cleanup. [Session lowering tests](../tests/test_session_lowering_reuse.py) check weak lifetimes, changes to bindings and code, and actual emission counts. [Page and recipe tests](../tests/test_stencil_plan_reuse.py) cover fusion changes, invalid operands, changed constants, certification, mode changes and memory bounds.
- A separate debug stress run installed 12,004 native entries covering 131 programs, kept four owners live, rebound range and toggled fusion. All outputs matched. The engine recorded 9,511 plan hits, 2,493 assemblies, 2,429 evictions and 64 pages idle at completion.
- All 159 fixture outputs, 168 function results and 114 focused checks matched the previous portable build. Both isolated compilation probes lowered and emitted 6 functions on the first build, 0 after moving the program, 2 after an edit and 0 on reversion. Each drive detected 100 of 100 restored-timestamp edits. All 1,670 archive entries passed CRC verification and the six relevant Python modules and native adapter matched the working files.

Local evidence resides under `.cache/entryreuse`, including `startup/`, `startup-final/`, `sessions.log`, `writes.log`, `nativebench.json`, `standalone.log`, `soak2.log`, `parity/work.json`, `isolated.json` and suite logs. The comparison used the portable builds from `.cache/liveimports/final` and `.cache/entryreuse/final`.

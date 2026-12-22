# Windows runtime and cache audit, December 17, 2026

The reference bundle is in `.cache/frontdoor/final`. The candidate is in `.cache/osreuse/final`. Both are Windows x64 developer builds labeled 0.2.0. The release zip is separate from the application-specific packs measured below.

## Where Windows and CPython already help

| Area | Existing behavior | Decision |
|---|---|---|
| Native code | The foreground loader maps a module pack read-only and checks individual payloads when used. Each function can reference live Python objects, helper addresses and writable data. | Omit alignment padding and let Windows supply zeros. Keep relocations and the transition from writable to executable memory. |
| Library loading | The interpreter and Windows load native extensions. The engine already shares compiled objects by content and resolves live bindings independently. | Keep loader provenance checks and code guards. Identical serialized code can have different addresses or owners at runtime. |
| Source freshness | A live automatic session previously compared last-write time, size and file ID. A regular script launch still validates source bytes before accepting cached code. | Use Windows file journal versions where available for live sessions. Fall back to byte comparisons. Keep independent validation on new process launches. |
| Scheduling | Windows enforces a byte-range lock between competing compiler processes. | Take it before reading the feedback file. Check published work before disassembly and stale module stamps before compiler imports. Keep timeouts and process isolation. |
| Input buffers | Immutable tuple storage has a stable owner. Mutable lists can change behind a stable address. | Reuse bounded conversions of eligible exact float and mixed numeric tuples by identity. Mutable inputs retain their dependency checks. |
| Authenticated caches | The Windows data protection API returns a record with a digest. A Windows file mapping alone cannot verify that the record matches the source. | Pass one read-only view from verification to the existing decoder. Keep compression for script records and authentication for scripts and stencils. |

## Native storage

The ELF normalizer stores the actual text and data separately. Fixups and entry points still use the intended virtual offsets. The loader validates text and entry bounds, checks the alignment gap is shorter than a page and rejects fixups outside the image or crossing into the gap. It reserves zero-initialized memory, copies each populated segment once, applies relocations and changes text to execute/read. Both the Python loader and the direct loader share the mapper. It accepts the previous contiguous byte encoding subject to the existing build and ABI checks.

| Artifact | Previous bytes | Candidate bytes | Reduction |
|---|---:|---:|---:|
| Six functions relocated across packages | 33,784 | 20,098 | 40.5% |
| 24 imported functions | 121,087 | 72,103 | 40.5% |
| One imported function | 7,568 | 5,527 | 27.0% |
| One main function | 7,566 | 5,525 | 27.0% |

For the six-function set, the reference normalizer and the new one ran on the same LLVM objects. Reintroducing the implicit zeros restored identical entry offsets, bytes, symbol order and both fixup tables. The direct mapper test also checks local and external address arithmetic on both representations. Disk savings depend on where text ends within its last page. Virtual address space requirements have not changed. No result here assumes that executable pages patched with process-specific addresses are shared.

## Invalidation and isolation

During initial analysis, automatic sessions take a version on each side of reading a script or local helper. A usable version includes volume, file identity, the Windows update sequence number, last write and size. A changed version sends the job to a fresh process. An unavailable version, unsupported record, missing journal, disabled native support or inconsistent initial read invokes the content check. This is a live-session optimization for trusted projects. It does not promise a transaction against a simultaneous editor or replace validation of persistent executable code.

A prototype using change time alone missed 74 of 100 rapid same-size edits with restored last-write time. Rapid writes can fall in one clock tick. The system drive returned usable per-file journal versions. The project drive returned zero. The candidate detected 100 of 100 edits on each drive and picked up independent script and helper edits in live CLI runs with ordinary bytecode caching enabled.

CPython can otherwise accept a stale timestamp-based helper cache after a same-size edit. The automatic local route now isolates its bytecode cache for the session, restoring the caller's prefix after each job. A changed-source child gets a fresh temporary cache prefix with writes disabled. This can add import time and changes the cache path visible in those contexts. No user bytecode files, journal settings or Windows privileges were changed by the implementation.

The native worker still checks the ordinary run manifest and live code. Its file stamps are hints, separate from the new live-session guard. This work does not install a file watcher or a background service.

## Measurements

The microbenchmarks use the previous and candidate portable interpreters, 20 process pairs in alternating order and the median of seven timed batches per process. Values below are median nanoseconds per call. Both versions returned the expected result. The index read runs through a native entry with a read-only sequence argument. The mixed reduction still performs arithmetic for every input. A win means the candidate took less time within that pair.

| Repeated input | Elements | Previous ns | Candidate ns | Wins |
|---|---:|---:|---:|---:|
| Float tuple, index read | 128 | 141.5 | 119.0 | 15/20 |
| Float tuple, index read | 2,048 | 295.0 | 120.8 | 20/20 |
| Float tuple, index read | 16,384 | 1,392.6 | 118.5 | 20/20 |
| Mixed tuple, weighted sum | 128 | 442.0 | 423.9 | 15/20 |
| Mixed tuple, weighted sum | 2,048 | 5,338.0 | 5,112.1 | 16/20 |
| Mixed tuple, weighted sum | 16,384 | 40,959.7 | 39,931.8 | 18/20 |
| Mutable float list, index read | 128 | 142.9 | 145.5 | 6/20 |
| Mutable float list, index read | 2,048 | 289.4 | 293.6 | 9/20 |
| Mutable float list, index read | 16,384 | 1,352.0 | 1,389.0 | 11/20 |

The 11.75× result applies to the repeated native entry for a large immutable input. The old path repeatedly scanned the tuple, while the new path took 5,621 identity hits in 5,622 calls. It preserves the existing size bounds and avoids saving rounded conversions as immutable input. Mutable list medians were slightly slower and continue to require validation.

The same run separately timed an automatic routing decision on a tiny script. On the system drive, the previous check took 20.45 microseconds and the journal check took 21.46. On the project drive the previous check took 15.12 microseconds and the content fallback took 29.99. These are regressions for a stronger correctness check. The content path scales with file size. This measurement excludes the actual job and the extra cost of imports when a helper changes.

Whole-process results were mixed. These are median milliseconds over 14 alternating rounds with two warmups and stats disabled. Diagnostic launches retained all expected native calls.

| Native work | Previous ms | Candidate ms |
|---|---:|---:|
| One imported function, 4,000 calls | 20.15 | 19.41 |
| One imported function, 400,000 calls | 41.52 | 43.57 |
| Main module, 4,000 calls | 20.17 | 20.57 |
| Main module, 400,000 calls | 48.53 | 47.27 |
| 24 imported functions, 96,000 total calls | 33.36 | 25.24 |

Process startup still includes Python initialization and shutdown. The test does not establish a general standalone speedup. The aggregate startup cost for a large import can also include detached compilation. One previous run on the ipaddress source spent roughly eight seconds producing native entries in an isolated worker. Reducing redundant worker setup will not eliminate LLVM lowering time.

## Verification

The packaged runtime matched 159 expected outputs and 168 recorded native function results from the reference build. All 114 focused checks passed. Two isolated cross-package comparisons each lowered and emitted 6 functions at first, 0 after relocation, 2 after a relevant edit and 0 after reverting. Archive integrity passed for all 1,665 entries and the packaged adapter and six changed Python runtime files matched the working tree byte for byte.

The final debug allocator selection passed 1,243 tests and 20 subtests. One existing code-swap deprecation warning remains. Seven optional tests skipped there and passed in the 317-test tracking selection. Separate selections passed 166 session tests, 108 tier tests and 106 CLI tests. Counts overlap. The tier, tracking and general CLI runs preceded the last Python-only change to isolate session bytecode. The session suite, debug selection, packaged comparison, application edit tests and archive checks were repeated afterwards.

The local evidence under `.cache/osreuse` includes `layout.log`, `steady-bench.json`, `launch-quiet.json`, `normal3.log`, `iso3.log`, `audit3.log`, `parity/work.json` and the test logs. The timing probes use separate caches for each bundle. All decisions in the engine use representation, ownership, validation or synchronization properties. There are no filters for these applications or their function names.

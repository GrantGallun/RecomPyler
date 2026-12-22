# Standalone warm launches

December 17, 2026

## Shared paths

The [runner](../src/_recompyler_run.py) now decides whether to use a published pack before importing [training](../src/recompyler/_run_training.py). This applies to script, console and file-backed module launches. A warm function pack, a layout restore and a validated pass-through can all skip the monitoring and feedback code. A cache miss or a Tier 0 job that needs monitoring still resolves its helpers before application code runs. The portable launcher includes the new module in its frozen table. Custom search paths and optimization levels retain the disk route.

A sized read handles small manifests and continues through EOF for records of at least 4 KiB. The reader still rejects code objects. Absolute dependencies go directly to the file check. Relative artifacts stay relative to their pack. Only the foreground main script can reuse its just-read stamp. Workers and tuning still recheck their inputs. Restoration groups targets by caller once while retaining a separate set of remaining targets.

The [native binder](../src/recompyler/ir/_typed_warm_bindings.h) creates a dependency dictionary on demand. When it resolves a private, freshly decoded table it replaces its descriptor values with addresses after checking aliases. It tracks up to eight distinct addresses on the stack and uses a set for larger tables. Each live image still owns its bindings. The [loader](../src/recompyler/ir/_typed_warm.h) remembers the CPU's CRC32C capability across calls. It still verifies every payload and supports the SHA-256 format. No cache format or source admission rules changed.

For a diagnostic run, set `RECOMPYLER_ENTRY_STATS=1`. A warm function pack reports `warm_phases` with registered, loaded and rejected counts and cumulative nanoseconds. Delivery sums hook setup, signature checks, pack reads and registration. Loading is lazy and includes resolution and mapping. Checksum time is part of payload time. These values overlap the runner's wall time. They exclude process creation and interpreter initialization. Ordinary launches and plain `--stats` skip the detailed report.

## Measured work

The comparison used the previous Windows bundle in `.cache/entryreuse/final` and the new one in `.cache/standcost/final`. Both use the PGO fork, standard site initialization and isolated application caches. Measurements below describe local medians. Import profiling and detailed counters were collected separately from process timings.

| Warm script | Runner import before (us) | After (us) | Faster pairs |
| --- | ---: | ---: | ---: |
| Main function | 331.5 | 182.0 | 17/20 |
| One imported function | 337.0 | 159.5 | 19/20 |
| 24 imported functions | 360.0 | 164.5 | 19/20 |

These are self times reported by CPython import profiling. The launcher module's serialized code fell from 105,258 to 33,328 bytes using the release compiler and frozen prefix. The rest of the training program still ships. Decoding that one module in isolation took 121.4 and 38.7 us respectively over 24 alternating pairs of 60 decodes. In the actual new 24-function process, median delivery took 369 us and lazy loading accumulated another 310 us. All 24 functions loaded without rejections. Importing the native adapter alone took about 0.95 ms.

For a separate repeated binding measurement, each process opened a 24-function pack 80 times, discarding the first five. It called and checked every function on each pass. The table shows median per-function times across 12 alternating process pairs. Checksum and resolution are included in total load.

| Per loaded function | Before (us) | After (us) | Faster pairs |
| --- | ---: | ---: | ---: |
| Checksum | 1.142 | 0.592 | 12/12 |
| Resolution | 0.758 | 0.658 | 11/12 |
| Total lazy load | 8.033 | 6.835 | 12/12 |

The manifest setup probe was effectively flat on the final run (121.6 to 122.0 us). A separate synthetic fan-out check grouped and matched 384 edges across 128 callers in 49 us, down from 1,190 us. That gain applies to the indexing step. It does not estimate the speed of a typical package.

## Full-process timing

Each row compares old and new median milliseconds with statistics disabled. The first round alternated the builds alongside interpreter and instrumented controls. The second alternated just the two launchers against the same warm caches after an untimed route check. Every output matched the reference interpreter. Instrumented launches verified the expected warm mode and hit count. The wins column counts paired improvements, so it can differ from the ordering of independent medians.

| Case | Calls | First 12 pairs | Next 32 pairs | Wins in second sample |
| --- | ---: | ---: | ---: | ---: |
| Main | 4,000 | 18.649 to 19.580 | 19.345 to 20.225 | 17/32 |
| Package | 4,000 | 20.795 to 20.732 | 21.819 to 22.154 | 16/32 |
| 24 functions | 96,000 | 29.195 to 30.274 | 26.975 to 25.610 | 24/32 |
| Main | 400,000 | 44.970 to 46.972 | 48.260 to 48.256 | 13/32 |
| Package | 400,000 | 56.666 to 62.680 | 47.469 to 49.389 | 17/32 |

The [script comparison](../tools/bench_script_launch.py) also ran three independent scripts with fresh caches for eight pairs each and two later repetitions per pair. These include worker activity and do not require publication before the second launch.

| Script | Empty cache (ms) | Second (ms) | Later (ms) |
| --- | ---: | ---: | ---: |
| Text lexer | 35.409 to 37.018 | 30.291 to 32.034 | 31.599 to 28.826 |
| Array calls | 42.090 to 38.035 | 34.301 to 33.505 | 31.973 to 32.870 |
| Changing vectors | 34.288 to 41.728 | 31.350 to 30.720 | 34.908 to 29.513 |

The phase gains are repeatable. Full process measurements include regressions and a uniform speedup is unproven. Initial phase profiling put process start through application entry at about 16.5 ms for the 24-function case. Interpreter startup, imports and shutdown remain material. No site initialization, user hook, source check or native validation was disabled in the engine to obtain these results.

Local evidence lives under `.cache/standcost`. The phase probes are in `phases/`, `phased.py`, `bind/probe.py` and `decode.py`. The paired runs use `compare.py`, `recheck.py`, `controls.log` and `manifest/compare.py`.

## Correctness and scope

- The Windows release passed the build checks for embedded modules, disk imports, NumPy, module launch, long paths, session mode and isolated native execution. The ZIP passed CRC checks for all 1,672 entries. The runner, training module, changed native headers and adapter in the archive matched the working tree byte for byte.
- The debug selection passed 1,324 tests and 20 subtests with one existing deprecation warning. Seven list tracking cases skipped on the default fork. The tracking run passed 317 tests including those seven. The CLI selection passed 106 tests and the typed tier passed 108. These are overlapping selections.
- All 159 scripts matched the recorded stdout hashes and all 168 function records matched the previous release. All 114 audit checks passed. Earlier gains over the historical reference remain unchanged.
- In isolated package and worker trials, first build, move, edit and revert required 6, 0, 2 and 0 native lowerings respectively. Emissions matched the lowering counts. The probe changed a leaf used by two of the six roots. No new reduction in lowering counts was measured here.
- The session detected all 100 same-size, timestamp-restored edits on each of C and D. The file journal was available on C. D used fallback checks. Changes to a main script or imported helper both reached the next job. These session checks are separate from the foreground manifest stamp checks.
- Regression tests cover cold training, warm imports and retraining after dependency edits, short and large manifests, duplicate edges, address alias mismatches and duplicate addresses on either side of the eight-address cutoff, multiple checksum formats and corrupt payloads. Training still uses the same 96 top-level statements from the old monitoring path, compared structurally.

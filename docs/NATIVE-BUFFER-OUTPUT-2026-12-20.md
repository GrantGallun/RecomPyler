# Terminal buffer observations and import dependencies

December 20, 2026 · Windows x64 · Diagnostic build

The [source-only scan](../.cache/listbound/bufterm_rescan.log) reproduced all [139 previous recipes](NATIVE-COLUMN-LAYOUT-2026-12-20.md) without byte changes. Four additional pinned programs require a directory check and ran natively with their original, hash-verified sources. That makes 143 of 159 with a native path under the tested lookup conditions. The source-only API still declines the four. Full-panel residency remains unmeasured.

## Resolve bindings before substituting a library operation

All four programs modify a typed array before printing a SHA-256 digest. The earlier [substitution probes](../.cache/listbound/prefixfill_next.log) already compiled their arithmetic. A [lookup probe](../.cache/listbound/bufout_env.log) confirmed that both a local public module and a local optional provider can print and raise during import. Executing the arithmetic alone would lose those effects.

- The [planner](../tools/_native_run.py) exposes grouped imports of supported modules to the usual ordered checks. Two more [independent typed array cases](../.cache/listbound/bufterm_study.log) now plan, bringing the separate 84-case study from 72 to 74 without changing the previous 72 recipes.
- The [binding check](../src/recompyler/_native_buffers.py) recognizes one direct or qualified SHA-256 call followed immediately by `hexdigest()`. It accounts for aliases, rejects rebinding and never creates a digest object in the compiled program. A source-only plan cannot authorize the transformation.
- The [linker](../src/recompyler/_native_link.py) shares script-root and importer checks with local linking. It requires ordinary lookup with user site disabled, the expected standard-library source, built-in constructor modules and either no optional extension or the bundled one. The [first build](../.cache/listbound/bufout_buffer.log) declined because [the distribution includes the optional extension](../.cache/listbound/bufout_observe.log). The [build ABI](../tools/build_release.py) includes the provider sources and the extension when present. As with other release components, this assumes an intact trusted distribution.
- An authenticated dependency named `!hashlib` records the required absence of local replacements. The [launcher](../tools/native_dependencies.h) rechecks module files, packages, bytecode and extension candidates for both names on every graph lookup. Existing path, environment and file checks also run on resident hits. A shadow or lookup uncertainty sends the script to Python.
- The [stencil compiler](../src/recompyler/_stencil_compile.py) requires a private eight-byte integer or binary64 array, an empty remaining stack and an immediate entry return. A delayed digest, arbitrary list, escaping reference or user callback cannot authorize a buffer read. The [output sink](../tools/native_run.h) uses tag 164, validates ownership, length and capacity, then calls Windows BCrypt on the native array bytes. It emits lowercase hexadecimal into the shared output buffer. All arithmetic stays in the existing checked and vectorized code.

## Execution checks

| Pinned source | Instructions | SIMD loops | SIMD items |
| --- | ---: | ---: | ---: |
| calls | 50 | 100 | 1,999,600 |
| copies | 53 | 100 | 1,999,600 |
| nested | 49 | 100 | 1,999,600 |
| vector | 56 | 400 | 7,998,400 |

[Cold and copied-executable runs](../.cache/listbound/bufterm_buffer.log) matched all eight expected output hashes. The [private worker](../.cache/listbound/bufterm_allworker.log) matched 56 selected pinned sources on child, native and two reused requests per source. Three recovery sequences also matched. [Independent variants](../.cache/listbound/bufterm_variants.log) matched stock Python in all 144 comparisons, with 120 native launches and 24 Python replays. Inputs varied aliases, array element types, signed zero, exact wide integers, mutation, repetition and bounds.

The [initial reused-worker check](../.cache/listbound/buflib_cross.log) caught a duplicate newline. The digest renderer returned before the shared NUL terminator. Routing it through the common completion path fixed the failure. All [twelve cross-directory and recovery checks](../.cache/listbound/bufterm_cross.log) then matched, including changing lookup while an identical source was resident. A [durable test](../tests/test_native_buffers.py) checks exact bytes through repeated hits and a local provider appearing and disappearing. The [launcher tests](../tests/test_native_run.py) cover packages, single files, malformed arguments, typed arrays and grouped imports.

The [grouped import comparison](../.cache/listbound/bufterm_groups.log) checked the two new array programs with three inputs on each diagnostic build. All twelve matched stock. Both now use native execution for each input.

## Whole-process diagnostic

The [process harness](../.cache/listbound/bufterm_process.py) ran three rounds per source, varying command order and giving each launch pair a fresh cache. It ran stock Python, bundled Python, the verified Entryproof launcher, the previous prefixfill diagnostic and this candidate. Each launcher used `run --native` with a second process using the first process's cache. Statistics were disabled during measurement. Each invocation ran at idle priority within a 1% CPU and 64 MiB Windows job. The driver timed creation through exit and waited separately for all descendants to finish before starting another process. All [96 output hashes](../.cache/listbound/bufterm_process.log) matched. The peak reported job memory was 61.69 MiB.

### Median foreground process cycles in millions

| Program | Stock | Bundled | Entryproof fresh | Entryproof repeat | Previous fresh | Previous repeat | New fresh | New repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| nested | 624.6 | 599.0 | 164.2 | 121.6 | 152.0 | 133.4 | 123.5 | 32.7 |
| calls | 610.6 | 571.5 | 162.8 | 139.8 | 173.9 | 138.7 | 117.2 | 31.0 |
| copies | 655.8 | 647.8 | 152.8 | 128.7 | 148.9 | 138.5 | 124.1 | 33.9 |
| vector | 2711.5 | 2687.6 | 184.6 | 114.6 | 221.0 | 203.8 | 129.5 | 37.9 |

The candidate used 17–41% fewer median foreground cycles fresh and 76–81% fewer on repeat than prefixfill. Against Entryproof the reductions were 19–30% and 67–78% respectively. QueryProcessCycleTime covers user and kernel work in the measured process. It excludes detached compiler work. The small sample, processor scheduling and the diagnostic launcher's /Od build limit extrapolation.

### Median elapsed time in milliseconds

| Program | Stock | Bundled | Entryproof fresh | Entryproof repeat | Previous fresh | Previous repeat | New fresh | New repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| nested | 631.6 | 639.3 | 58.7 | 34.0 | 505.5 | 31.6 | 489.6 | 9.9 |
| calls | 629.0 | 590.7 | 538.6 | 34.9 | 46.3 | 483.6 | 32.4 | 9.2 |
| copies | 1134.2 | 1123.5 | 42.8 | 36.2 | 39.6 | 491.7 | 37.6 | 10.1 |
| vector | 3581.5 | 3563.9 | 47.1 | 31.5 | 61.6 | 477.7 | 31.6 | 11.6 |

Throttling distorted elapsed times. The nested case was slower fresh than Entryproof by elapsed time, even with fewer foreground cycles. An individual vector repeat took 499 ms while the median was 11.6 ms. The [raw samples](../.cache/listbound/bounded-process-2ibmgode/samples.json) preserve elapsed milliseconds, foreground cycles in millions and the separate wait for descendants in milliseconds. Median fresh post-exit waits ranged from 1,185 to 2,994 ms on Entryproof, 618 to 640 ms on prefixfill and below 0.1 ms on the candidate. No production speedup claim follows from this capped run.

## Regression checks

| Selected suite | Passed on final run |
| --- | ---: |
| [Guarded buffers and worker regression](../.cache/listbound/bufterm_libraries.log) | 31 |
| [Buffer and grouped import launches](../.cache/listbound/bufterm_live.log) | 8 |
| [Planner facts](../.cache/listbound/bufterm_group.log) | 15 |
| [Local linking and scope](../.cache/listbound/bufterm_regular.log) | 96 |
| [Entry tables](../.cache/listbound/bufterm_tables.log) | 19 |
| [Admission](../.cache/listbound/bufterm_readmit.log) | 22 |
| [Hosted list compiler](../.cache/listbound/bufterm_host.log) | 22 |
| [Indexed loops](../.cache/listbound/bufterm_reindexed.log) | 4 |
| **Total** | **217** |

The first run of [local linking tests](../.cache/listbound/bufterm_links.log) used isolated Python, which sets safe path and intentionally prevents the linker from using the script directory. The retry used normal script lookup with user site and environment overrides disabled. All 96 passed without changing the guard. One [indexed test](../.cache/listbound/bufterm_indexed.log) matched stdout and status but missed its expected native route at 64.89 MiB peak. The [subprocess trace](../.cache/listbound/bufterm_trace.log) showed the expected four fresh native routes, and the unchanged suite also passed on retry. Keep this intermittent issue open alongside the previous indexed mismatch. [Entryproof's predicate returns](../.cache/listbound/bufterm_returns.log) still fail four of six controls. All six match here.

## Reproduction and next work

Use the [staged diagnostic](../.cache/listbound/bufterm_stage.log) in `.cache/listbound/bufterm/dist` with the [frame provider](../.cache/listbound/bufout_bohost_frame.log) and [adapter](../.cache/listbound/bufout_bohost_adapter.log) from `.cache/listbound/bohost`. The [56 frozen modules](../.cache/listbound/bufterm_freeze.log) and [linked launcher](../.cache/listbound/bufterm_link.log) use the final code. The earlier bufout and buflib builds are probes only. Use an unused prefix for future work.

Sixteen pinned programs remain without a demonstrated native path here. Revisit module-scope value binding and escaping generators, private object layouts and typed storage across methods. Check whether path-dependent planning should share more import analysis with the source-only pass. Retain exact Python fallback for custom arithmetic and observable imports. First validate predicate returns and indexed fallback on an optimized production build when resource limits permit. Run the full serial release audit, unthrottled process comparisons with independent variants and the full residency panel. Keep native completions and background drain separate.

# Native sequences and application setup

December 17, 2026. Windows x64 portable build. See [engine usage](NATIVE-ENGINE.md) and the [previous checkpoint](NATIVE-EXPANSION-2026-12-17.md).

## Execution model

The compiler now distinguishes a buffer's lifetime from its permitted operations. A range tuple owns a private numeric allocation and exposes read-only access to aliases and inlined functions. An anonymous numeric comprehension can transfer its buffer directly into the immediately enclosing tuple call. A named list requires a snapshot. A mutable list and its tuple copy can therefore diverge. Only proven immediate consumers may reuse storage at a repeated tuple or sequence repetition site.

List and tuple repetition checks size before allocating a distinct result. The runtime copies whole blocks by doubling. A zero or negative count gives an empty result. Native-only helper IDs are separate from hosted list helpers. The launcher validates each descriptor and verifies that a copy cannot target its source. A failed native compiler invocation during packaging now fails the build instead of silently shipping a command wrapper alone.

The planner recognizes a single range generator consumed immediately by list or tuple construction. Range bounds remain in the enclosing scope. Numeric expressions cannot call user code, observe a suspended frame or capture other names. The compiler uses the same eager construction path as for a comprehension, including signed steps. It requires the original source to compile as well. A second pass separates plain function declarations from setup only where the original binding order cannot be observed. Only unique numeric literals can replace reads of a setup variable in a helper. Parameters retain their local meaning.

Integer sum, minimum, maximum, any and all share checked whole-column and slice scans. Overflow in any partial sum or an empty extremum returns to Python before output. Slices clip oversized bounds. Mutable slices require immediate consumption or a loop with no writes through any alias of the source. The compiler declines programs whose snapshot semantics it cannot prove.

## Validation

- All 477 output hashes and exit statuses matched across three passes of 159 applications. All 26 previous resident routes were retained and 12 more applications reached native execution and reuse. The independent function audit matched all 168 records and all 114 checks.
- Across 36 independently varied programs and 1,188 calls, 28 first native admissions, 774 resident hits and 386 child executions matched Python. These include 260 expected exceptions. The linked snapshot test executed with only the launcher present. Six applications sharing driver bytes but using different dependencies passed 3,000 alternating requests with 71 handles before and after.
- Both existing compilation probes kept the initial, moved, edited and reverted lowering counts of 6, 0, 2 and 0. Two drives each detected 100 timestamp-preserving changes. The portable ZIP passed CRC checks for 1,689 files and 15 selected files matched their source or staging bytes.
- Native and protocol tests passed 575 cases, session tests passed 189 and CLI tests passed 106. The allocator-debug compiler selection passed 1,206 cases and 20 subtests with one pre-existing deprecation warning. The seven optional skips passed as part of 317 tracking tests. These groups overlap.
- Of the remaining 121 applications, separate diagnostic passes observed native hits within 119 then 118 children. These count partial native work only. The first blockers were unsupported function names, flags or closures (37), observable statements (33), lowering (19), driver scopes (14), array construction (7), imports (6) and other entry or declaration restrictions (5).

## Warm measurements

Compare the previous expansion build with this release on the same machine. Each worker starts with a separate empty cache. After three untimed runs, alternate order for 12 pairs per application. Verify every result against the bundled interpreter. Medians include client IPC, validation and execution. They exclude startup and planning. The sum and package controls stay native. The two-print control stays in Python.

| Case | Previous ms | Current ms | Faster pairs |
| --- | ---: | ---: | ---: |
| sum.py | 0.1084 | 0.1129 | 9/12 |
| calibrate.py | 0.3299 | 0.3231 | 7/12 |
| all_ones.py | 33.6457 | 4.9940 | 12/12 |
| any_zeroes.py | 33.1221 | 4.9504 | 12/12 |
| prefix_len.py | 29.2631 | 0.4614 | 12/12 |
| rolling_sum.py | 30.7558 | 6.7605 | 12/12 |
| sum_length.py | 32.2142 | 6.8881 | 12/12 |
| tuple_reuse.py | 87.4686 | 1.8460 | 12/12 |
| variant_windowlen_direct.py | 29.4031 | 0.2433 | 12/12 |
| variant_windowspan_direct.py | 30.4083 | 1.2550 | 12/12 |
| variant_windowsum_direct.py | 31.8937 | 1.8167 | 12/12 |
| variant_windowsum_loop.py | 36.6818 | 2.8694 | 12/12 |
| variant_windowtruth_direct.py | 29.6961 | 1.3479 | 12/12 |
| window_span.py | 32.6495 | 4.1980 | 12/12 |
| effect.py | 29.5832 | 32.5675 | 3/12 |

All 12 newly native programs won 12 of 12 timing pairs each. The speedups of 4.55x to 120.85x include avoiding a process and interpreter. An intermediate per-element implementation of the minimum and maximum window case took 36.03 ms against 35.09 ms in that sample. The final checked integer scan took 4.20 ms against 32.65 ms in the final sample.

The Python-only control slowed from 29.58 to 32.57 ms in the first 12 pairs. A separate 48-pair check measured 33.80 to 33.24 ms with only 22 wins. The already-native sum measured 0.120 to 0.118 ms and the package measured 0.415 to 0.406 ms on that repeat. These controls give no consistent evidence of improvement or regression. The result is specific to eligible applications on this machine.

## Limits

Planning still uses Python. Unproven captures, arbitrary lazy generators, mixed container contents, visible identity, dynamic effects and general package initialization can still require a child. Local package linking requires PYTHONNOUSERSITE=1 with ordinary source resolution. The build was tested on Windows x64. The opt-in native worker isolates invocation state for trusted programs. It does not isolate OS resources.

Local evidence is in `.cache/immutable`. The previous build is in `.cache/expand`. Per-application routes, independent function records and timings are in `all_apps.json`, `parity/work.json`, `final_paired.json` and `final_control.json`.

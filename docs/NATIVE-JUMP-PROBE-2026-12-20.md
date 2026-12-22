# Observe loop execution before using return width

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[JumpProbe](../.cache/jumpprobe/final/recompyler-0.2.0-win-amd64.zip) combines the [ordinary return experiment](NATIVE-RETURN-PROBE-2026-12-20.md) with a check for actual loop execution and concurrent [standalone bytecode work](NATIVE-BYTECODE-IMPLEMENTATION.md). The baseline is the [combined worker and ordinary compiler](NATIVE-COMBINED-151-2026-12-20.md). No Git commit was made. The [source manifest](../.cache/jumpprobe/source-state.json) records the packaged compiler sources and selected launcher inputs.

[ZIP SHA-256](../.cache/jumpprobe/verified.log) `d9f51da1b4522674fbce6706e80a3752775fb353af0f793aff2c2bf3109c1937`.

## Why the extra check matters

A first-tier installation can suppress jump monitoring even when every call declines. The previous experiment took a single width reading at a normal return after repeated misses. If a function returned on its first iteration that reading described the exit path. Applying it to other iterations increased the cost of later small inputs. An earlier [switching trial](../.cache/returnprobe/extra_pairs.log) took 21.94 ms vs 19.62 ms on the prior release, with a paired cycle ratio of 0.829.

The [training monitor](../src/recompyler/_run_training.py) now uses the same dominant-miss count for caller observation, deferral and exit promotion. The existing caller budget bounds discovery. After 16 missed dispatches that outnumber completions, an eligible code object with a modeled loop and no earlier wide evidence can request local JUMP and PY_RETURN events. The current tool must have neither bit active. It records each distinct backward jump once, then disables that callback at the site. On a normal return it removes the two bits and reads the live integer mask only if a backward jump was seen. Exceptional exits may leave the observation pending until a normal return or tool cleanup. Previously observed jumps in that interval can still contribute.

The existing synthetic start and last backward jump stay available. For a hot uncovered function with a wide sample, additional recovery candidates come from the intersection of observed and modeled jumps. A candidate must pass ordinary lowering and profitability checks before installation. No new cached code format or dispatch path. The [typed planner](../src/recompyler/ir/typed.py) excludes single-source range copies from backward widening unless directly observed wide. Arithmetic and ambiguous joins keep their checks.

## Verification

The [snapshot test](../tests/test_typed_run_cli.py) captured [mask zero](../.cache/jumpprobe/cli-tmp/test_return_width_needs_a_take0/width.txt) after an immediate return and [mask 12](../.cache/jumpprobe/cli-tmp/test_return_width_needs_a_take1/width.txt) after actual loop execution. The same suite checks exceptions on the sampled call and updates to a visible counter before an overflow. The [planner tests](../tests/test_typed_wide_feedback.py) distinguish explicit observations from range copies. [38 selected CLI tests](../.cache/jumpprobe/cli.log) and [259 backend, cache and worker tests](../.cache/jumpprobe/backend.log) passed. [All 283 packaged sources](../.cache/jumpprobe/source_check.log) matched the extracted files and checkout when built.

The [serial audit](../.cache/jumpprobe/audit.log) against the combined release matched all 477 outputs and 168 [ordinary function records](../.cache/jumpprobe/parity/work.json) and passed 114 checks. [Worker coverage](../.cache/jumpprobe/all_apps.json) remains at 151 of 159. The first-tier and typed frame results below are ordinary processes and do not increase that count.

## Early returns

[The independent controls](../.cache/jumpprobe/extra.log) again matched all 780 outputs across stock, bundled Python, the combined release and JumpProbe. For each program, three training roots exercised large values, exceptions around the observation point and small values. Each root saw 13 launches per runtime. The [instrumented check](../.cache/jumpprobe/extra_stats.log) distinguishes a plain sum handled by the first tier from a function returning on the first wide item. That early return still ran under Python after 16 unsuccessful starts. There was no jump at which to recover. Small inputs still made 1,400 full starts on the same cache in a separate process.

The [three-way comparison](../.cache/jumpprobe/short_pairs.py) used wide-trained caches, checked the script bytes across builds, checked output against stock and alternated the three builds in 24 rotating runs per mode. The switching run used wide inputs for 200 calls, small inputs for 1,000 and wide inputs again for 200. The first wide phase retired the narrow start. The small middle phase reused the loop entry. [Observed process medians](../.cache/jumpprobe/short_pairs.log) follow.

| Input | Combined ms | Returnprobe ms | JumpProbe ms | Combined million cycles | Returnprobe million cycles | JumpProbe million cycles |
|---|---:|---:|---:|---:|---:|---:|
| Switching | 15.82 | 18.57 | 16.06 | 70.39 | 81.36 | 69.84 |
| Wide only | 15.99 | 15.67 | 15.60 | 68.05 | 68.76 | 68.74 |
| Small only | 15.77 | 16.11 | 16.24 | 67.31 | 67.04 | 67.10 |

JumpProbe won all 24 switching pairs against Returnprobe in time and cycles. Median paired speed was 1.171× Returnprobe and 1.012× the combined release. This removes the measured switching penalty. It does not revive retired starts.

## Arithmetic recovery

In [the six loop controls](../.cache/jumpprobe/hold.log), each of the five width-sensitive programs ran 3,800 calls with large integers and then 3,800 with small integers in a separate process using the same profile. [The release traces](../.cache/jumpprobe/observe.log) show that each wide run made 16 unsuccessful starts and then completed all 3,800 calls via native loop entries. Four of those programs previously retired both the start and the loop, a gain of 15,200 completions. The counter loop retained its coverage. All five subsequent small runs made 3,800 clean starts each. The range product still lacked a typed profile and took 43.70 ms vs 34.82 ms on stock.

[Paired launches](../.cache/jumpprobe/paired_hold.log) alternated populated caches over 24 pairs per wide input without stats flags. Process times are medians. Ratios are medians of prior divided by new within each pair. Larger than one favors JumpProbe.

| Input | Combined ms | JumpProbe ms | Speed | Time wins | Cycle ratio | Cycle wins |
|---|---:|---:|---:|---:|---:|---:|
| Adjacent differences | 37.53 | 31.66 | 1.167 | 23 | 1.200 | 24 |
| Weighted sum | 35.52 | 32.97 | 1.064 | 17 | 1.068 | 18 |
| Sequential loops | 44.94 | 43.72 | 1.033 | 17 | 1.028 | 17 |
| Squares | 34.04 | 33.97 | 1.009 | 15 | 1.008 | 17 |
| Counter control | 25.08 | 25.04 | 1.001 | 12 | 1.000 | 12 |

Adjacent differences again showed the largest gain. The control and squares were near parity. The earlier controls and these five variations are related numeric workloads, so a broad application comparison is needed separately.

The [original ten cases and two controls](../.cache/jumpprobe/probes.log) retained 50,495 loop completions and five completed starts across the ten cases, with 11,000 clean starts in the narrow and unused-wide controls. [All 180 changed-input checks](../.cache/jumpprobe/late.log) matched. In a separate [16-round comparison](../.cache/jumpprobe/extra_pairs.log), the wide dot product went from 29.76 to 26.77 ms, the lagged reduction from 33.04 to 29.04 ms and two reductions from 24.61 to 23.20 ms. The small dot product lost, from 18.84 to 19.78 ms. Small-only training still misses later wide inputs when a new process reuses that cache.

## Standalone worker checks

The [reduced bytecode suite](../.cache/jumpprobe/opcodes.json) exercised the concurrent worker implementation in this archive. The [driver](../tools/kernel_lab/native_opcode_cases.py) compared outputs with stock using four rotating rounds and three steady requests per round. All 14 selected programs changed from child execution to native residency, with no losses. They cover cells, module and global bindings, local deletion, sets, dictionary operations, unpacking, length, subscript deletion and expanded calls. [Steady request medians](../.cache/jumpprobe/opcodes.log) moved from 31.762–56.457 ms to 0.345–4.844 ms. These are requests in a running worker. The selected programs are separate from the 159 application inputs. Later entries in the concurrent bytecode log require their own verification.

## Ordinary whole-process measurements

The [matrix driver](../.cache/jumpprobe/matrix.py) checked source, output and working files over [672 ordinary launches](../.cache/jumpprobe/matrix.json). Each of four rounds per input used independent roots, rotating and reversing build order. Stock and bundled Python each ran three times per round. Each release ran once with a fresh cache and three more times after background work finished. Old denotes unified151. New denotes JumpProbe. Foreground medians are in milliseconds. Wait columns total the separate descendant drain after the four fresh launches in seconds.

| Input | Stock | Bundled | Old fresh | New fresh | Old repeat | New repeat | Old wait | New wait |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tree | 136.28 | 126.34 | 147.54 | 145.56 | 131.35 | 142.62 | 6.97 | 7.19 |
| psro | 76.59 | 60.81 | 68.88 | 77.14 | 58.35 | 67.51 | 2.72 | 2.87 |
| _cpp_embed_headers | 64.76 | 55.82 | 65.23 | 64.28 | 52.90 | 61.14 | 3.79 | 4.03 |
| yaml | 65.40 | 52.02 | 67.83 | 74.00 | 52.85 | 62.24 | 3.88 | 4.34 |
| deltablue | 35.38 | 37.68 | 72.60 | 62.57 | 40.89 | 37.16 | 23.77 | 23.99 |
| barnes_hut | 57.90 | 49.96 | 64.09 | 81.66 | 49.13 | 53.39 | 19.00 | 20.05 |
| meteor | 133.40 | 132.93 | 158.70 | 140.30 | 120.28 | 142.18 | 10.08 | 11.59 |
| squares | 51.30 | 44.72 | 82.66 | 75.64 | 50.25 | 50.69 | 2.18 | 2.83 |
| pairs | 53.18 | 49.95 | 72.28 | 72.04 | 53.80 | 42.69 | 1.91 | 1.89 |
| counted | 44.64 | 46.02 | 64.49 | 60.79 | 31.76 | 32.92 | 2.24 | 2.16 |
| double | 56.25 | 57.03 | 72.84 | 75.78 | 61.92 | 57.54 | 1.85 | 2.59 |
| skew | 52.96 | 46.99 | 69.30 | 68.80 | 49.78 | 46.45 | 1.67 | 1.92 |

The [group ratios](../.cache/jumpprobe/analyze.log) are geometric means of reference median divided by JumpProbe median. The four changed loops exclude the counted control. The seven earlier applications are a separate comparison.

| Group | Fresh vs old | vs stock | vs bundled | Repeat vs old | vs stock | vs bundled | Wait old to new, seconds |
|---|---:|---:|---:|---:|---:|---:|---:|
| Seven applications | 0.980 | 0.848 | 0.760 | 0.906 | 1.023 | 0.916 | 70.21 to 74.07 |
| All five loops | 1.024 | 0.732 | 0.693 | 1.068 | 1.138 | 1.077 | 9.85 to 11.38 |
| Four changed loops | 1.015 | 0.731 | 0.678 | 1.096 | 1.089 | 1.009 | 7.61 to 9.23 |

Fresh launches cost more than direct Python in every group. Repeat gains on arithmetic come with more background work. Six of the seven other programs had slower repeat medians than the prior package in this run. That warrants a longer comparison on populated caches.

## Rechecks

[Eight alternating fresh-cache pairs per loop](../.cache/jumpprobe/controls.log) each included a repeat and a foreground cycle count. Adjacent differences won eight repeat pairs in time and cycles, with paired ratios of 1.238 and 1.223. The weighted sum showed a smaller 1.022 and 1.007. The two-loop case improved on repeat in all eight time pairs but its median fresh drain increased from 452 to 593 ms. In the [two-loop source](../.cache/jumpprobe/hold/double/double.py) a successful entry at the first loop covers the second. The [measured second entry](../.cache/jumpprobe/hold.log) had zero attempts in that wide run. Other inputs may still need that entry after a guard fails.

[Independent profile capture](../.cache/jumpprobe/entries.log) matched all 66 entry records across the seven applications. The totals were 151,206 attempts, 805 deoptimizations and 36 retirements. The selected entries and those counts give no explanation for the earlier timing difference.

The [populated-cache recheck](../.cache/jumpprobe/repeat.log) used 24 alternating pairs per application, with output checks and no diagnostic flags. The geometric mean of the seven median paired ratios was 1.015 for elapsed time and 1.002 for foreground cycles. Individual time ratios ranged from 0.989 to 1.047. The initial slowdown did not reproduce and there is no persuasive general improvement. Absolute timings also moved between runs. Keep both measurements.

## Decision and next steps

Use the verified archive as the next local comparison point. Keep the earlier experiment for attribution only. Two concurrent inputs changed after packaging, `tools/_native_run.py` and `src/recompyler/_stencil_compile.py`. Verify any later combined build against the archive. No later bytecode additions are implied by the 14 controls.

1. Measure how much of the additional post-exit time comes from separate lowering, optimization and emission of multiple entries into one function. Investigate sharing common loop code while preserving independent guard failures, retirement and later entry. Include paths that skip or exit the first loop.
2. Exercise small-only profiles followed by wide traffic. Look for bounded evidence after retirement before paying to rebuild a profile. Keep starts cheap for stable small values.
3. Eight worker inputs still use children. For Decimal, the existing hosted path uses CPython number slots. Investigate sharing arithmetic semantics with the bundled libmpdec backend while checking context precision, rounding, traps and flags. For recursive traversal, first isolate the shared admission failure. Keep the worker audit separate from the ordinary process comparison.

# RecomPyler performance across programs, December 15, 2026

Windows x64, stock CPython 3.14.4, RecomPyler `flow-1215` through `910ad208`. The previous build is `shared-views-1215`. All ratios divide the baseline time by RecomPyler time. Above 1 means faster. These are measurements on one machine.

## What to prioritize

1. **Choose the execution path using actual process time.** Dijkstra took 33.41 ms on its first launch and 51.34 ms on repeat. Both release builds attempted the cached function ten times and deoptimized on every attempt. A loop inside it still registered ten successful entries. A positive hit count alone is insufficient grounds to retain a plan.
2. **Profile across method and helper boundaries.** In the native-session audit, SciMark Monte Carlo never probed 240,000 calls to `Random.nextDouble`. The caller had no plan. In contrast, the built-in arithmetic Monte Carlo workload ran 10.82x faster end to end. These are different programs, so their speed ratio does not isolate a single cause.
3. **Reduce first-run cost on import-heavy programs.** Seven of twelve installed package workloads chose passthrough, two stayed cold, and three reported a warm cache. NetworkX took 864 ms on the first run, 230 ms on repeat and 232 ms on the bundled interpreter. Start here before crediting gains to the compiler.

## Default launches

| Panel | Cases | First vs stock | Repeat vs stock | Repeat vs bundled Python |
|---|---:|---:|---:|---:|
| Existing project workloads | 12 | 2.37x | 3.66x | Not measured |
| Additional pyperformance drivers | 10 | 0.91x | 1.07x | 0.96x |
| Installed packages | 12 | 0.57x | 1.21x | 1.04x |

Geometric means of individual ratios. First is one observation per case, excluding any later background compilation. Repeat uses process medians. Stock and bundled Python differ in runtime build, paths, dependencies and startup cost. The bundled control removes some of these differences. A separate comparison below switches off the cached native entries inside the same launcher.

### Standard suite

Eight alternating pairs per workload. Computation alone averaged 10.67x. All twelve process medians beat stock on this run, ten on first launch. Marginal wins varied across runs. Dijkstra was 0.99x in the initial run. One longer mixed script took 1,924.5 ms on stock, 87.8 ms cold and 100.9 ms on repeat inside the timed computation, one observation each.

| Workload | Stock ms | First ms | Repeat ms | Repeat process | Repeat compute |
|---|---:|---:|---:|---:|---:|
| nbody | 92.80 | 35.22 | 25.50 | 3.64x | 8.90x |
| spectral_norm | 99.77 | 52.62 | 18.09 | 5.52x | 24.79x |
| fannkuch | 407.29 | 58.43 | 44.72 | 9.11x | 13.65x |
| mandelbrot | 86.85 | 35.41 | 17.23 | 5.04x | 38.52x |
| dijkstra | 54.11 | 33.41 | 51.34 | 1.05x | 1.10x |
| text_lexer | 129.99 | 32.71 | 17.13 | 7.59x | 87.09x |
| monte_carlo | 183.06 | 32.26 | 16.92 | 10.82x | 95.10x |
| word_score | 30.98 | 38.79 | 28.94 | 1.07x | 1.10x |
| recursion | 84.26 | 50.39 | 26.92 | 3.13x | 7.50x |
| ray_oop | 21.66 | 25.29 | 18.73 | 1.16x | 1.56x |
| dict_int_dp | 35.54 | 26.76 | 21.32 | 1.67x | 3.02x |
| array_math | 245.59 | 37.43 | 21.76 | 11.28x | 52.83x |

The original suite stopped while waiting 30 seconds for an integer dictionary cache. Both builds ran a native stencil for `collatz_memo` without publishing a cache. They reported cold mode and about 3 ms of compilation on subsequent launches. The complete run uses the new opt-in `--allow-uncached` flag and labels that row. The strict default still waits for publication, as does an in-progress training job.

### Additional workloads

The first ten drivers retain benchmark definitions from a local pyperformance 1.14.0 checkout and replace the timing harness with deterministic inputs and outputs. These are custom drivers, not official pyperf scores. They cover arbitrary-precision arithmetic, object dispatch, constraint solving, decimal arithmetic, recursive generators, comprehensions, random number generation, FFT, a quadtree simulation and a puzzle solver. The remaining twelve run installed packages with the existing project inputs.

Each uses six rounds covering all six orders of stock, bundled runtime and launcher. Each measured launch starts a fresh process. Every timing and diagnostic launch had to match stock stdout exactly. Workloads print deterministic results or checksums. This is a correctness check on those outputs only. The mode comes from separate diagnostics before and after the timed rounds. An earlier two-way package comparison with eight pairs averaged 1.056x against stock. The difference from 1.213x below underscores why the bundled control matters.

| Workload | Stock ms | Runtime ms | First ms | Repeat ms | vs stock | vs runtime | Mode |
|---|---:|---:|---:|---:|---:|---:|---|
| pidigits | 113.4 | 110.2 | 119.8 | 110.9 | 1.023x | 0.994x | warm-cache |
| richards | 66.3 | 56.2 | 72.6 | 62.4 | 1.063x | 0.901x | warm-cache |
| deltablue | 52.1 | 47.1 | 56.2 | 42.7 | 1.222x | 1.104x | warm-passthrough |
| decimal_pi | 131.1 | 121.2 | 133.9 | 117.0 | 1.121x | 1.036x | warm-cache |
| tree | 92.3 | 84.0 | 100.2 | 84.8 | 1.089x | 0.991x | warm-passthrough |
| widgets | 70.3 | 56.0 | 107.1 | 65.0 | 1.082x | 0.861x | warm-cache |
| scimark_mc | 86.2 | 77.4 | 89.4 | 91.1 | 0.947x | 0.850x | warm-cache |
| scimark_fft | 88.2 | 81.4 | 101.5 | 81.7 | 1.080x | 0.997x | warm-cache |
| barnes_hut | 60.3 | 53.6 | 60.2 | 49.1 | 1.228x | 1.090x | warm-passthrough |
| meteor | 106.4 | 99.6 | 110.3 | 115.8 | 0.919x | 0.860x | warm-cache |
| markdown | 148.8 | 117.6 | 277.3 | 112.3 | 1.325x | 1.048x | warm-cache |
| yaml | 106.6 | 98.2 | 171.0 | 95.4 | 1.117x | 1.029x | warm-passthrough |
| jinja2 | 115.8 | 98.7 | 177.4 | 95.9 | 1.208x | 1.030x | warm-passthrough |
| pygments | 141.9 | 127.1 | 206.7 | 120.6 | 1.177x | 1.054x | warm-passthrough |
| networkx | 261.2 | 232.0 | 864.2 | 230.1 | 1.135x | 1.008x | warm-passthrough |
| dateutil | 130.6 | 120.7 | 159.3 | 119.3 | 1.094x | 1.011x | warm-passthrough |
| packaging | 127.2 | 110.1 | 148.7 | 105.6 | 1.205x | 1.043x | cold |
| mpmath | 73.6 | 61.1 | 199.1 | 58.3 | 1.261x | 1.047x | warm-cache |
| numpy | 161.9 | 143.5 | 385.8 | 144.8 | 1.119x | 0.991x | cold |
| toml | 50.8 | 46.3 | 74.3 | 40.3 | 1.260x | 1.148x | warm-passthrough |
| bs4 | 220.3 | 153.4 | 477.6 | 146.6 | 1.503x | 1.046x | warm-cache |
| pycparser | 94.6 | 78.4 | 125.7 | 78.6 | 1.204x | 0.998x | warm-passthrough |

## Same-launcher cache check

I selected six workloads where the repeat timings or counters raised questions. Each comparison alternated the normal warm launcher and the same launcher with its cached entries bypassed using the existing tuning mechanism. Both sides used the same script, arguments and package. No tuning choices were persisted. The table reports medians and wins for the normal route. Diagnostic launches reported the following cache hits and deoptimizations, which are counts of entries and returns to Python, not estimates of time saved.

| Case | Cached ms | Bypass ms | Cached wins | Hits | Deoptimizations |
|---|---:|---:|---:|---:|---:|
| Dijkstra | 47.31 | 46.92 | 5/10 | 11 | 11 |
| SciMark Monte Carlo | 91.03 | 74.30 | 0/10 | 26 | 55 |
| Richards | 57.61 | 53.99 | 2/10 | 41,982 | 271 |
| Widgets | 65.00 | 54.04 | 0/10 | 37,500 | 64 |
| Meteor | 116.91 | 100.84 | 0/10 | 51,529 | 323 |
| SciMark FFT | 80.72 | 78.33 | 2/10 | 70 | 88 |

A second run on fresh directories verified the three clearest losses. Cached vs bypass medians were 92.13 vs 75.24 ms for SciMark Monte Carlo, 69.92 vs 58.56 ms for widgets and 116.12 vs 98.97 ms for Meteor. Bypass won all 30 additional pairs. The cached path added 17–22% to elapsed time on these three in the verification run. This comparison includes the cost to activate the cached entries. It cannot distinguish setup costs from time executing compiled code.

## Native-session coverage and automated search

The session audit used separate launches for profiling, native counters and process timings. This execution path differs from ordinary warmed launches. In particular the warm launcher can load a compiled module for a case where the session compiler produces no native entries.

| Session panel | Cases | Samples per case | vs stock | vs previous | Median wins over stock |
|---|---:|---:|---:|---:|---:|
| Standard | 12 | 6 | 2.399x | 0.983x | 10 |
| Planner microbenchmarks | 9 | 6 | 3.263x | 1.001x | 9 |
| Existing external and mixed-input drivers | 11 | 6 | 1.582x | 0.986x | 8 |
| Additional pyperformance drivers | 10 | 4 | 0.918x | 0.988x | 0 |

The older external panel includes N-Queens size 9 at 3.23x stock with 725,760 region hits, Pyflate at 2.54x, and a long FontTools vector at 2.37x. The N-body pair driver took 118.36 ms at 0.74x stock despite 2,328,480 native inner iterations. Float objects and the BPE count also trailed stock. Integer dictionary DP and Fannkuch initially triggered regression flags against the previous release. Reversing the launcher order for 14 pairs did not reproduce either flag. The recursive tree case was 0.92x the previous release on four samples. With reversed order and 12 pairs the two builds were within 0.2% of each other.

On the ten additional drivers both session builds recorded zero completed native calls and zero region hits. The biggest observed gaps were decimal arithmetic, recursive search, large integer division, generator traversal, and FFT. The profiler saw no probe for `Tree.__iter__` across 150,003 entries including resumes. The FFT compiler replay stopped at a call, as did the SciMark Monte Carlo caller. These are the first reported failure points, not necessarily the only blockers.

The search generated up to six edits or edit pairs per program, 27 distinct candidates across eight drivers. It had no proposals for Richards or the arbitrary-precision digit generator. The original stock output matched the edited stock and native-session worker output on all 27 trials. None gained a completed native call or region, so none advanced to speed confirmation. No benchmark source was rewritten in place.

## Reproduce

Use stock Python on Windows with the packages installed for both runtimes. The drivers require the local pyperformance benchmark directory used by the coverage auditor. Only run trusted inputs. Measurements were taken sequentially. The 50 targeted benchmark, search, coverage and slice-consumer tests passed.

```powershell
$new = "dist/flow-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$old = "dist/shared-views-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/bench_suite.py --launcher $new --pairs 8 --allow-uncached
python tools/bench_external.py --launcher $new --pairs 8 --all
python tools/kernel_lab/bench_field.py --launcher $new --pairs 6 --packages --output .cache/field-results.json
python tools/kernel_lab/bench_field.py --launcher $new --pairs 6 --cache-pairs 10 --cases scimark_mc widgets meteor --output .cache/cache-results.json
python tools/kernel_lab/coverage_audit.py --launcher $new --previous $old --suite standard --suite planner --samples 6 --explain
python tools/kernel_lab/coverage_audit.py --launcher $new --previous $old --suite field --samples 4 --explain
python tools/kernel_lab/coverage_audit.py --launcher $new --previous $old --suite numeric --suite external --suite indexed --suite changing --suite slice_examples --case nqueens --case nqueens_9 --case fannkuch --case float --case spectral --case font_8 --case font_32768 --case changing_vectors --case bpe_pairs --case nbody_pairs --case pyflate --samples 6 --explain
```

The field runner needs a fresh JSON path. Its diagnostics include per-entry attempts and deoptimizations when available. During test development, temporary script names shadowed imports in the decimal and package cases. All reported three-way timings use the corrected, prefixed filenames and a complete rerun.

## Native session entry audit

Compared the portable `flow-1215` build and `discovery-1215` (runtime commit `a0452895`) with CPython 3.14.4 and JIT off. [Reproduction commands and counter definitions](COVERAGE-SEARCH.md#check-native-entry-across-scopes) describe the new coverage checks.

The session now walks the existing code inventory recursively and handles exact bound methods. A backedge can accept a reduction when the surrounding Python function has keyword-only arguments, variadic arguments, exception handling or unrelated cells. Python still executes the surrounding code. Reads and writes of captured variables inside the reduction remain unsupported. Static numeric inference treats unused parameters as opaque Python objects.

### Controlled coverage

Each case computes the same sum of squares over 500,000 integers. Numbers below compare median launch times for each case over six pairs, then take the median ratio across newly covered cases. Process times include startup. Job times exclude process startup and include compilation.

| Backend | Previous cases covered | Current cases covered | Median process speedup on gains | Median job speedup on gains |
| --- | ---: | ---: | ---: | ---: |
| Range backedge | 2/10 | 10/10 | 1.33× | 6.97× |
| Whole list kernel | 1/6 | 6/6 | 1.22× | 2.40× |

The 13 newly covered cases won all six launch pairs each, with per-case process ratios from 1.18× to 1.47×. The three already covered cases are excluded from those speedup summaries. All 16 results matched stock Python. These are equivalent forms of one arithmetic workload.

All 21 standard and planner cases kept their per-case completion totals. The flow checks passed 17/17 and consumer checks passed 15/15. The auditor flagged available wrapper regions in recursion and array math. The session watched the wrappers and recorded one native Fibonacci call and 155 native array-kernel calls respectively. Forcing a wrapper region could lose those calls.

### External coverage and cost

The ten field drivers executed 155 function-like code objects. Both builds recorded zero native completions, including zero region completions. The session inventoried 33 before and 155 after. Probes rose from 21 to 32. Of those 32, 31 had no installation and the FFT bit-reversal plan had zero hits. The other 123 split into 107 filtered functions and 16 eligible functions whose calls were not observed.

The separate first-entry experiment disabled the loop requirement for diagnosis. Of the 123 missed functions, 109 declined, eight could not be resolved and six produced plans. All six were DeltaBlue methods with constant returns or empty bodies. No additional range plan was found on these drivers. The main outstanding costs include decimal operations, big-integer tuple arithmetic, recursive generators, stateful methods and calls within loops. These results give no reason to turn on unrestricted probing by default.

Initial timings flagged several slowdowns. The first field pass overlapped with tests, so the follow-up checks carry more weight. A 12-pair check retained a warning on the long planner case. A 20-pair follow-up found no case above the auditor's 5% process threshold among the long planner case, plain sequence and Richards. Richards still took 59.89 ms versus 57.20 ms per process and 27.00 ms versus 24.27 ms per job. Across eight paired launches of six repeated jobs, median first-job compile time rose from 0 to 2.34 ms and fell to 0.03 ms on job three. This is an observable cost of trying unproductive candidates on short runs.

## Mixed numeric layouts

Compared `discovery-1215` with `mixed-final-1215` on Windows using `session --native` with JIT off. [The audit commands](COVERAGE-SEARCH.md#check-mixed-numeric-execution) rerun the matrix and controls.

Each case runs 32 reductions over 32,768 elements. The table gives the previous median divided by the new median over seven paired launches. Process times include startup. Job times include compilation. All 11 checks passed. The nine mixed cases improved in every pair, with a median process ratio of 1.54× and median job ratio of 3.33×. These are designed coverage tests with repeated calls, so the results depend on amortizing the cost of additional compilation.

| Input or operation | Native completions before and after | Process | Job |
| --- | ---: | ---: | ---: |
| Integer and float columns | 0 → 32 | 1.48× | 2.94× |
| Changing column types | 16 → 32 | 1.16× | 2.21× |
| Mixed items and a float column | 0 → 32 | 1.54× | 3.33× |
| Indexed weighted inputs | 0 → 32 | 1.97× | 5.88× |
| Late type change | 0 → 32 | 1.75× | 4.90× |
| Scalar and sequence | 0 → 32 | 1.40× | 3.09× |
| Three columns | 0 → 32 | 1.63× | 3.43× |
| Method with unused receiver | 0 → 32 | 1.43× | 2.94× |
| Three mixed weighted inputs | 0 → 32 | 2.02× | 4.46× |
| Uniform control | 32 → 32 | 0.94× | 0.95× |
| Unsupported mixed product | 0 → 0 | 1.04× | 1.00× |

The ten external field drivers remained at zero native completions. Their one-sample final run only checked coverage and outputs. Six other workloads were rechecked over eight pairs each. N-body, fannkuch, array math, the long and calls planner cases, and alternating uniform FontTools inputs kept their native completion counts. Array math had the largest process slowdown of this group at roughly 3.4%.

### Third-party function and controls

A 12-pair follow-up used the unchanged `vdiff_hypot2` function body extracted from the installed FontTools package. A controlled driver supplied mixed numeric vectors of 16,384 elements. Native completions rose from 0 to 160 out of 160. Median process time fell from 129.09 ms to 47.68 ms (2.71×) and median job time fell from 95.16 ms to 12.42 ms (7.66×). All 12 paired launches improved. This measures the isolated function on constructed inputs. It does not measure an end-to-end font operation.

The uniform control's median process times were 42.71 ms before and 42.67 ms after, with six wins out of twelve. Job time increased from 8.03 ms to 8.41 ms. The unsupported mixed product remained in Python and took 79.29 ms versus 75.09 ms previously, a 5.6% process slowdown with five wins out of twelve. The opposite direction in the initial run makes the magnitude uncertain. Probing and rejecting layouts has a real cost.

The targeted regression suite passed 1,019 tests. It includes 10,368 comparisons across generated numeric expressions and inputs. Those comparisons include Python fallbacks. Native coverage is measured separately with completion counters. The existing scope matrix also passed all 16 checks.

## Object references in native loops

Compared the Windows x64 mixed numeric release (`mixed-final-1215`) with `refs-copy-1215`. The [coverage audit commands](COVERAGE-SEARCH.md#check-object-references-and-mixed-consumers) use nine samples per build, with stock Python as the output oracle. Times are medians in milliseconds. Speedups divide the previous build's time by the new build's time. Process time includes launch overhead. Job time includes setup and the workload inside the session.

| Workload | Native calls before → after | Old process ms | New process ms | Process speedup | Job speedup |
|---|---:|---:|---:|---:|---:|
| Count identical objects | 0 → 48 | 49.03 | 36.02 | 1.36x | 4.46x |
| Compare identities across two streams | 0 → 48 | 71.60 | 37.57 | 1.91x | 7.73x |
| Select last non-None object | 0 → 48 | 50.53 | 37.93 | 1.33x | 3.90x |
| Sum weights selected by object presence | 0 → 48 | 71.86 | 39.58 | 1.82x | 5.72x |
| Dictionary gather | 0 → 48 | 54.65 | 56.66 | 0.96x | 0.98x |
| Filter by a second sequence | 0 → 48 | 59.37 | 42.96 | 1.38x | 2.55x |
| Replace by identity | 0 → 48 | 58.27 | 49.28 | 1.18x | 1.81x |
| Oversized integer fallback | 0 → 0 | 39.52 | 37.29 | 1.06x | 0.94x |
| FontTools `nonNone` | 0 → 48 | 52.68 | 45.20 | 1.17x | 1.75x |
| FontTools `_reorderItem` | 0 → 48 | 53.20 | 47.54 | 1.12x | 1.36x |

Each positive driver traversed 32,768 entries per call. The FontTools rows measure unchanged function bodies on constructed inputs. The two library functions and six controlled cases won all nine process comparisons. Dictionary gather won only two. The reference, mixed arithmetic, and entry checks passed 8/8, 11/11, and 16/16 respectively.

### Field coverage and limits

In four samples each across ten field drivers, Meteor gained 50 native calls to `rotate` and 57 to `flip`. Together these covered about 0.05% of profiled runtime. The other nine drivers still had zero whole-function native completions. The audit flagged DeltaBlue and widgets as possible regressions.

A follow-up compared 12 launches per build. DeltaBlue took 2.0% longer, widgets took 6.8% less time, and Meteor took 1.5% longer. Their median times moved considerably between runs. These samples establish no consistent whole-program improvement. The oversized integer case still fell back correctly, with median job time rising from 2.66 to 3.08 ms.

Dictionary gather was the clear weak spot. Median process time rose from 54.65 to 56.66 ms in the first run and from 62.17 to 73.32 ms in the follow-up. The latter won only 3 of 12 comparisons. This case uses exact string keys, so the scan required for general key tables cannot explain the slowdown. A native completion alone is insufficient evidence to prefer this route. The next useful measurement is the separate cost of checked key access, appending, and materializing the result.

### Isolating the changes

Across 15 paired runs comparing the reference path before and after combining subscript and append, dictionary gather job time fell from 24.74 to 22.89 ms and FontTools reorder time fell from 17.70 to 16.94 ms. Process wins were 8 and 7 respectively. In a separate 10-pair comparison, bulk copying pinned pointers changed median job time by about +5.4% for dictionary gather, -3.3% for filtering, -2.3% for replacement and -0.5% for reordering. These small, mixed differences do not establish a general speedup from the copy alone.

The targeted suite passed 1,045 tests with the final portable launcher. The generated reference test combines 9 predicates, 5 consumers and 250 inputs, checking admitted programs against Python including their fallback paths. Separate native counters verify that the expected loops run. The suite also exercises reference ownership, skipped conversions, custom hash and comparison hooks, and an argument finalizer that clears the input list.

## Guarded object fields and indirect reads

Compared the Windows x64 reference release (`refs-copy-1215`) with `fields-final-1215`. Each row below uses seven launches per build, plus a separate run checking native completion counts. The [coverage audit commands](COVERAGE-SEARCH.md#check-object-references-and-mixed-consumers) also compare stdout with stock Python. These are controlled inputs, including the isolated FontTools function. Columns show median process times in milliseconds and ratios of medians. Higher ratios are faster.

| Operation | Completions before → after | Before ms | After ms | Process speedup | Job speedup |
|---|---:|---:|---:|---:|---:|
| Ordinary and slotted fields | 0 → 48 | 60.07 | 49.77 | 1.21x | 2.17x |
| Eight receiver classes | 0 → 48 | 66.57 | 53.91 | 1.23x | 2.19x |
| Two consecutive field reads | 0 → 48 | 65.61 | 63.62 | 1.03x | 1.37x |
| Field of an indexed object | 0 → 48 | 67.50 | 63.36 | 1.07x | 1.43x |
| First element of list and tuple rows | 0 → 48 | 63.20 | 45.68 | 1.38x | 4.15x |
| Filter and return the same field | 0 → 48 | 71.94 | 51.54 | 1.40x | 2.18x |
| String-key dictionary gather | 48 → 48 | 57.20 | 49.93 | 1.15x | 1.22x |
| Two lookups into a large general dictionary | 48 → 0 | 38.71 | 37.06 | 1.04x | 1.20x |
| FontTools `_reorderItem` | 48 → 48 | 50.91 | 41.75 | 1.22x | 2.08x |

The sparse case deliberately declines a full key scan. The input has 8,192 keys and 2 requested reads per call. The 16-entry allowance is a heuristic, and this run does not establish an optimal cutoff. The two smaller gains for nested and indexed attributes did not clear the audit's process speedup threshold.

The first implementation kept two layouts per field and repeated class resolution when three types alternated. A direct stress test over 32,256 entries slowed down with three or more classes. The revised implementation retains the two fast entries and has 32 additional slots shared by the fields in that invocation. The same stress test improved over Python at 1, 2, 3, 4, 8 and 32 classes. A separate test exercises safe fallback with 40.

### Comparison with Python fallback

A separate 15-pair run measured dictionary gather against `mixed-final-1215`, the release before reference gathers. The old build completed zero calls natively and the new build completed all 48. Median process time fell from 55.11 to 47.17 ms, with 13 wins in 15 launches. Job time fell from 23.21 to 14.01 ms. An earlier development build improved job time but lost on median process time. Startup variability warrants retaining both measurements.

The reference matrix passed 15/15 checks, mixed numeric inputs 11/11, and session entry 16/16. Generated tests compare object identity and exceptions for 64 conditional expressions on 73 inputs each. They require native completions on the ordinary inputs while permitting fallback for custom descriptors and missing fields.

### Whole programs and regression checks

The ten external drivers gained no new whole-function completions. Meteor kept 107, and the other nine remained at zero. The four-sample run flagged DeltaBlue, decimal pi and SciMark Monte Carlo. In a 12-pair follow-up, DeltaBlue and Monte Carlo improved while median process time increased by 5.2% for decimal pi and 8.0% for SciMark FFT. Both had mixed launch results. No broad application speedup is established.

Of the prior reference operations, the initial run flagged identity count, zipped comparisons and FontTools `nonNone`. In the follow-up, zipped comparisons took 2.3% longer and `nonNone` took 4.3% longer. Dictionary gather won 10 of 12 comparisons with a 9.8% reduction in process time. Identity count remained flagged at 37.40 ms versus 35.39 ms.

A dedicated 30-pair rerun of identity count reversed direction. Median process time dropped from 38.65 to 36.18 ms, with 16 wins out of 30. The effect was inconsistent. The targeted portable regression run passed 1,058 tests. After adding the generated field test, the complete 40-test reference file passed separately.

## Native coverage across function boundaries

The [scope audit](COVERAGE-SEARCH.md#trace-a-missed-loop-through-its-helpers) compared `fields-final-1215` with `scope-final-1215` on Windows x64. All 12 standard drivers retained their native completions. Of ten local pyperformance drivers, SciMark FFT gained native execution, Meteor kept its 107 completions and eight still recorded zero. The harness checks stdout against stock Python and checks native counters separately. These are deterministic local drivers, not official pyperf scores.

### Nine paired launches

| Workload | Native execution per job | Before ms | After ms | Process speedup | Job speedup |
|---|---|---:|---:|---:|---:|
| SciMark FFT | 0 to 30 whole calls | 90.99 | 48.63 | 1.87x | 5.42x |
| Floating sum with Python setup | 0 to 1 region | 59.11 | 41.84 | 1.41x | 6.12x |
| Floating sum with Python conversion | 0 to 1 region | 59.33 | 40.29 | 1.47x | 5.63x |
| Floating sum control | 1 whole call in both builds | 37.98 | 36.51 | 1.04x | 1.04x |

The three newly covered workloads won all nine process comparisons. The control won four. Times include startup. The job ratios compare time inside the session. Region hits receive no whole-call coverage credit.

The unmodified FFT transform accounted for about 90% of the driver's profiled baseline time. The compiler now handles the validation helper's explicit exception path by returning to Python before constructing the exception. It also guards module float constants, shares the caller's private writable buffer with an inlined numeric helper, and tries scalar layouts while holding the buffer representation fixed. The caller commits its writes only after successful execution. The benchmark prints the hexadecimal representation of every output element.

The remaining misses include large-integer arithmetic in pidigits, Decimal operations, generator suspension in tree traversal, stateful method calls in Monte Carlo, and recursive calls in Barnes-Hut. The standard suite's positive counts therefore give an incomplete picture of application coverage.

### Follow-up checks

The five-pair sweep flagged Richards, Barnes-Hut, fannkuch and Dijkstra for possible regressions. A follow-up with 12 pairs each cleared the warnings. Median process times were 65.17 to 65.69 ms, 60.68 to 56.83 ms, 69.65 to 69.24 ms and 43.06 to 43.36 ms respectively. Array math also retained 155 completions. These small changes should be interpreted cautiously because the jobs ran on a shared workstation.

All 19 entry checks, 11 mixed numeric checks and 15 reference checks passed. The targeted run passed 1,088 tests. A separate generated regression test compared 792 reduction inputs, including negative steps, short and empty loops, division failures and large integers. All matched Python, including the cases that used fallback.

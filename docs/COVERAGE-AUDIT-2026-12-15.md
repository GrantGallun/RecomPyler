# Finding missed native work

Run [coverage_audit.py](../tools/kernel_lab/coverage_audit.py) from a checkout using stock Python 3.14. Point it at an extracted Windows portable release with the native session adapter. Only use trusted, deterministic, single-threaded scripts that are safe to run repeatedly. Each launch can perform real file writes or other side effects. Use a disposable working directory for scripts that modify files.

## Repeat the search

Start with one release. The default suite is the 12 standard workloads. You can also give one or more script paths. Put the common arguments last, after `--args`.

```powershell
$new = 'dist/audit-numeric-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$old = 'dist/coverage-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$audit = 'tools/kernel_lab/coverage_audit.py'
python $audit --launcher $new --output .cache/one.json examples/deviations.py --args 100000 7.0123
python $audit --launcher $new --suite standard --suite planner --output .cache/queue.json
```

Pick a high-cost function and check its sampled argument types and reason. Zero hits with an installed plan suggest a guard mismatch. Partial hits warrant checking which input types miss. When no plan was installed, inspect the lowering and its eligibility checks. When a function was never probed, check discovery first. A region can still help a function with zero full entries.

After a change, retain the earlier portable build and compare both on the same inputs. Run these commands sequentially to avoid timing contention.

```powershell
python $audit --launcher $new --previous $old --suite changing --suite numeric --samples 12 --output .cache/numeric.json
python $audit --launcher $new --previous $old --suite standard --suite planner --suite external --explain --samples 2 --output .cache/scan.json
python tools/kernel_lab/bench_stencil_fusion.py --launcher $new --previous $old --suite --pairs 14
```

The external and numeric suites use a local pyperformance 1.14.0 checkout. Supply `--corpus` with its benchmarks directory if it is outside the default sibling tree. The numeric and changing suites require FontTools installed in stock Python. The harness supplies small deterministic drivers around the third-party source. The two-sample scan is for prioritization. Repeat promising cases with more pairs to judge speed.

## Reading the results

- The JSON contains a ranked `opportunities` list and `cases` with source and output hashes, function rows, coverage estimates and raw timing samples. The current build is last. Reported ratios divide median whole-process times, including startup. The `job` samples measure the session job itself. Check both.
- A separate run on the first supplied portable runtime profiles local frames with native entry off. Exclusive times are scaled to a separately measured, uninstrumented baseline. Native counters come from a fresh run without profiling. Timed launches use `session --native --stats --repeat 1`. Every run must exit successfully and match stock stdout byte for byte. The tool checks the timed whole-function hit total against the counter run. Failed cases return a nonzero exit code and stay out of the ranking.
- Scope estimates how much baseline time fell inside completed native call boundaries. Recursion folds into outer entries. A covered caller absorbs its children. Partial hits assume equal cost per call, including across callers. Resumes count as entries, region hits receive no whole-function credit, and imports are charged to the calling frame. Module rows stay in the denominator but are excluded from the function ranking. The estimate can be biased by monitoring overhead and unequal input costs.
- Argument samples record types only, using the first item of exact lists and tuples. Use them as clues. The runtime must validate the full input. An estimated gap is a place to investigate. The measured process comparison determines whether closing it helped.

## Tracing a failed compilation

Pass `--explain` to replay unsuccessful whole-function compilation attempts from the current build. The tool uses a separate untimed subprocess. It remembers the first failed function and its first argument, then tries compilation again after execution. For a reproducible failure it shows the return site in that release's `_stencil_compile.py`, plus the bytecode operation and script line when available. No script values are written to the report. Mutable inputs and globals may change before replay, so treat this as diagnostic evidence. It does not explain a runtime guard failure or an unprobed function.

## First comparison

Windows x64, stock CPython 3.14.4, JIT disabled. Compared `coverage-verified-1215` with `audit-numeric-1215`. The changing case alternates integer and floating-point lists on 160 calls to the original FontTools `vdiff_hypot2` function, with 16,384 items per list. The other FontTools cases keep one type. These are controlled drivers around library functions, not full application benchmarks.

| Workload | Stock ms | Previous ms | Current ms | vs previous | Wins out of 12 |
|---|---:|---:|---:|---:|---:|
| Alternating types | 114.402 | 88.673 | 49.832 | 1.779x | 12 |
| External spectral norm | 93.082 | 42.076 | 42.410 | 0.992x | 6 |
| FontTools, 8 items | 81.466 | 70.469 | 66.526 | 1.059x | 7 |
| FontTools, 32,768 items | 134.611 | 59.076 | 58.226 | 1.015x | 6 |

The alternating case increased from 80 to 160 completed native calls. Estimated scope rose from 49.4% to 98.7%. Its median job time fell from 49.538 to 11.247 ms. Whole processes were 2.296x faster than stock. Ordinary cold and warm launches also reached 160 native calls with either input order. The 12 standard workloads showed little change over 14 pairs each, with geometric means of 1.007x for processes and 1.012x for jobs. The slowest process ratio was 0.970x on recursion. The single-type controls do not establish a consistent speedup.

The compiler prepares at most two guarded variants for eligible read-only numeric loops with one to four homogeneous sequence inputs and at most 96 stencil instructions. It independently lowers integer and floating-point arithmetic. The first nonempty exact list or tuple selects a candidate. Normal validation still checks all inputs and preserves fallback on unsupported values. The extra compilation can cost time even when only one type occurs.

### Remaining opportunities

The 25-case standard, planner and external scan found three external drivers with no native entries. Below are five of the largest individual gaps. Replay on the external suite identified the following first checks to investigate in this build.

| Function | Estimated gap, ms | Finding |
|---|---:|---|
| Fannkuch, external | 22.637 | The list constructor rejects the range starting at one in `list(range(1, n + 1))`. The in-tree benchmark uses a different implementation. Slice assignment and bound list methods still need separate checks. |
| N-Queens, permutations | 20.680 | The generator is excluded in the initial eligibility check. |
| N-Queens, n_queens | 19.405 | No probe was recorded. Check generator discovery and suspension before attempting entry. |
| Float, benchmark | 15.312 | The single-item list used in `[None] * n` fails a numeric element requirement. |
| Float, maximize | 6.741 | The input slice `points[1:]` does not reach an accepted slicing path. |

All 29 comparison cases matched stock stdout. A separate path-based run of `examples/deviations.py` with arguments `100000 7.0123` reported a plan installed with zero hits. That case needs runtime guard diagnostics. The scan does not show a speedup for any of the three uncovered external drivers.

## Second comparison on private numeric lists

The next audit showed a gap between two implementations of Fannkuch. The in-tree version uses indexed loops. The external version constructs a range starting at one, saves bound list methods in locals, repeatedly copies a list, and assigns a reversed slice. Enabling the range alone exposed the next rejection. The new hosted path supports these operations for eligible privately owned numeric lists, including loops with no Python helper functions.

The compiler checks that reusing a copy destination cannot change a live alias. The runtime clips insert indices and normalizes the two slice bounds independently. It reverses in place only when both lengths agree. Other cases can fall back to Python because all writes so far are private. These checks also cover negative indices and lists that outgrow their initial storage. The new operations require the hosted adapter and do not extend the interpreter-free backend.

Reproduce both sizes with the local pyperformance checkout described above. Repeat `--case` to select individual workloads in any suite. The new `fannkuch_default` driver reads the benchmark's own default argument. The original `fannkuch` case still uses 8.

```powershell
$prev = 'dist/audit-numeric-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$next = 'dist/private-lists-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
python tools/kernel_lab/coverage_audit.py --previous $prev --launcher $next --suite external --case fannkuch --case fannkuch_default --samples 12 --explain --output .cache/list-comparison.json
```

Median whole-process milliseconds on Windows x64 with CPython 3.14.4, including startup. Each driver calls the unchanged external function once and prints its result. The native session went from zero completed entries to one on both sizes. At size 9 the job itself fell from 241.892 ms to 33.666 ms.

| Input | Mode | Stock ms | Previous ms | Current ms | vs previous | vs stock | Wins vs previous |
|---|---|---:|---:|---:|---:|---:|---:|
| 8 | Session | 55.628 | 62.341 | 44.678 | 1.395x | 1.245x | 12/12 |
| 9 | Session | 265.662 | 283.308 | 73.850 | 3.836x | 3.597x | 12/12 |
| 9 | Ordinary warm launch | 261.222 | 268.194 | 68.497 | 3.915x | 3.814x | 12/12 |

Warm runs used separate primed caches and the same rotated comparison as the numeric controls. The previous release selected passthrough. The new release used one native entry in both cold and warm runs. All outputs matched stock Python. The standard 12-workload suite was effectively unchanged across 14 pairs per workload, with geometric mean ratios of 1.000x for processes and 1.001x for jobs. Individual process ratios ranged from 0.966x for Mandelbrot to 1.055x for Dijkstra.

The follow-up nine-case scan matched stock stdout everywhere. The largest remaining gaps were the N-Queens permutation generator (22.1 ms), the N-Queens solver (20.4 ms), and the float benchmark's object list construction (15.2 ms). Both external drivers still showed zero completed native entries and ran slower than stock in the two-sample scan. The next step is to check generator consumption and suspension, then object list initialization.


## Third comparison on indexed generator expressions

The first N-Queens profile made both generators look expensive. This pass accelerates one repeated consumer inside the solver. The permutation generator, the second diagonal check, the solver's comparisons and its yields remain in Python. The same operation applies to ordinary functions that consume rows without yielding.

### What the adapter recognizes

The new region begins at a loop backedge. The first row always runs in Python. On subsequent rows it can evaluate `sum(row[i] * i for i in positions)` or `len(set(row[i] + i for i in positions))` without creating the inner generator or the temporary set. It also accepts a plain indexed value and the other supported integer operations (addition, subtraction, multiplication and bitwise AND, OR or XOR). The expression must occur at the beginning of the loop body, with at most one preceding simple local load. It must have a single captured row, one iteration variable and no filtering or extra calls.

The current backend requires an exact list, tuple or generator iterator for the outer loop, a list or tuple row, compact exact integers and a local range with at most 128 positions. It checks the builtins and observation state again after advancing the producer. The producer can change its caller's environment. If validation fails after the advance, the runtime resumes at the original assignment with the already fetched row. Oversized ranges, unsupported types, overflow and indexing failures go through Python. A closed, thrown-into or partially consumed generator keeps its original suspension behavior.

### Reading the new counters

The audit shows whole-call scope and region hits separately. A native reduction inside a Python frame earns no whole-function credit. For the fused child expression, the adapter reports one avoided start plus one avoided resume per item, including the resume to exhaustion. A row that resumes in Python earns no fusion credit. The JSON keeps `gap_ms` for whole-call accounting and ranks by `remaining_ms`, which discounts the proportion of child generator entries that were fused. Charging the parent its full self time can still overstate the opportunity.

### Reproduction

Use the earlier external suite for the default eight-queen problem. The indexed suite runs the same external implementation on nine queens and a separate synthetic weighted sum over 102,400 rows, each with 16 selected positions. The script drivers print their complete results. Point `--corpus` at the same local pyperformance 1.14.0 benchmarks tree as before.

```powershell
$prev = 'dist/private-lists-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$next = 'dist/indexed-fusion-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
python tools/kernel_lab/coverage_audit.py --previous $prev --launcher $next --suite external --suite indexed --case nqueens --case nqueens_9 --case weighted_rows --samples 12 --output .cache/indexed-comparison.json
python tools/kernel_lab/bench_stencil_fusion.py --previous $prev --launcher $next --suite --pairs 14
```

### Results

Median whole-process milliseconds on Windows x64 using stock CPython 3.14.4 and two portable releases with JIT disabled. The ordinary warm comparisons prime separate caches and use eight rotated groups per size. The session comparisons use twelve groups.

| Workload | Mode | Stock ms | Previous ms | Current ms | vs previous | vs stock | Wins vs previous |
|---|---|---:|---:|---:|---:|---:|---:|
| N-Queens 8 | Session | 85.285 | 92.452 | 78.736 | 1.174x | 1.083x | 12/12 |
| N-Queens 9 | Session | 569.583 | 583.253 | 487.519 | 1.196x | 1.168x | 12/12 |
| Weighted rows | Session | 92.560 | 96.286 | 44.411 | 2.168x | 2.084x | 12/12 |
| N-Queens 8 | Warm | 88.068 | 113.025 | 79.089 | 1.429x | 1.114x | 8/8 |
| N-Queens 9 | Warm | 581.076 | 776.839 | 489.293 | 1.588x | 1.188x | 8/8 |

The measured job times exclude process startup. They fell from 59.154 to 46.397 ms on size 8, from 548.516 to 452.699 ms on size 9, and from 62.098 to 11.701 ms on weighted rows. Weighted rows is a controlled experiment in applying the same optimization to a different program. Actual workloads may spend less time in these reductions.

The size 9 solver recorded 362,879 native reductions, absorbing 3,628,790 of 3,628,800 baseline entries into its first inner generator expression. The 10 remaining entries belong to the first row. The parent frame and the permutation producer are still Python frames. In the updated queue, the permutation generator has 174.1 ms of estimated exclusive baseline work and its tuple-building generator expression has 99.3 ms. Start the next pass by investigating indexed tuple construction inside producers.

All outputs matched stock Python. Guard tests cover side effects, throw and close, errors from the source, builtin shadowing during advancement, tracing and unsupported operands. The randomized comparison covers 3,000 calls with mixed types, negative indices and exceptional paths.

Across 14 pairs for each of the 12 standard workloads, the process geometric mean was 1.000x and the job geometric mean was 0.993x versus the previous release. Native counts were unchanged on those controls. Individual process ratios ranged from 0.975x for Dijkstra to 1.053x for spectral norm.


## Fourth comparison on indexed tuple construction

For `tuple(pool[i] for i in order)`, the fork now copies references in batches after the first real yield. CPython handles the builtin dispatch, the initial item in each chunk, exhaustion, tuple conversion, errors and outer generator suspension. The native path requires an unobserved, private generator and iterator, an exact list or tuple pool, and a range or compact integer list or tuple as the order. It accepts arbitrary objects in the pool, including duplicates. It validates at most 256 indices before committing a batch. A rejected batch leaves the original cursor and output unchanged.

The native session and ordinary launcher can discover a generator in the same module when binding its consumer. The N-Queens size 9 producer recorded 362,879 hits and avoided 2,903,032 of 3,628,790 inner generator entries. The first yield and exhaustion still cost two entries per tuple. Neither parent function earns whole-call credit.

```powershell
$prev = 'dist/indexed-fusion-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$next = 'dist/indexed-gather-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$audit = 'tools/kernel_lab/coverage_audit.py'
python $audit --previous $prev --launcher $next --suite external --suite indexed --case nqueens --case nqueens_9 --samples 12 --output .cache/queens.json
python $audit --previous $prev --launcher $next --suite gather --samples 10 --output .cache/gather.json
```

Median Windows process times include startup. The controlled gather cases each project about 2.4 million references through rotating positive and negative indices. All stdout comparisons passed.

| Workload | Mode | Stock ms | Previous ms | Current ms | vs previous | vs stock | Wins vs previous |
|---|---|---:|---:|---:|---:|---:|---:|
| N-Queens 8 | Session | 89.116 | 81.237 | 77.251 | 1.052x | 1.154x | 10/12 |
| N-Queens 9 | Session | 585.054 | 493.906 | 436.322 | 1.132x | 1.341x | 12/12 |
| N-Queens 8 | Warm | 89.364 | 81.233 | 76.187 | 1.066x | 1.173x | 7/8 |
| N-Queens 9 | Warm | 594.251 | 497.412 | 439.611 | 1.131x | 1.352x | 8/8 |
| Gather 3 | Session | 222.240 | 228.771 | 213.650 | 1.071x | 1.040x | 10/10 |
| Gather 8 | Session | 140.587 | 152.874 | 116.854 | 1.308x | 1.203x | 10/10 |
| Gather 32 | Session | 104.824 | 118.213 | 60.719 | 1.947x | 1.726x | 10/10 |
| Gather 128 | Session | 95.533 | 116.922 | 51.610 | 2.266x | 1.851x | 10/10 |

Excluding startup, the size 9 job went from 457.231 to 401.084 ms. Gather 128 went from 80.861 to 16.652 ms. The 12 standard controls retained identical counters across 14 pairs each. Their geometric means were 0.994x for the process and 1.004x for the job. N-body showed the largest process slowdown (43.918 to 47.312 ms), while its job time fell from 7.400 to 7.258 ms.


## Fifth comparison across equivalent Python forms

The `variants` suite changes one thing at a time. Each family evaluates the same 38,400 rows of 32 items, with the same positions in descending order. The first three forms use a generator expression over a range, a list or a tuple. The fourth uses an immediately consumed list comprehension over the range. The checksums must agree across forms within each family, and every launch must match the corresponding stock script. A separate test checks the actual number of native regions entered in each case.

```powershell
$prev = 'dist/indexed-gather-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$next = 'dist/indexed-forms-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$audit = 'tools/kernel_lab/coverage_audit.py'
python $audit --previous $prev --launcher $next --suite variants --samples 8 --output .cache/variants.json
```

These are controlled examples of three operations. The coverage figures describe this matrix only. Inspect the `variants` object in the JSON for each form's region hits, whole-call hits, absorbed generator entries and ratio against stock Python.

| Step | Weighted sum | Distinct count | Tuple construction | Total |
|---|---:|---:|---:|---:|
| Indexed tuple release | 1/4 | 1/4 | 3/4 | 5/12 |
| Shared index reader | 3/4 | 3/4 | 3/4 | 9/12 |
| Inline comprehension support | 4/4 | 4/4 | 4/4 | 12/12 |

The shared reader accepts ranges and exact integer lists and tuples. It keeps signed indices for arithmetic and normalizes them only for the row lookup. Duplicate, negative and nonmonotone indices are valid. Each new row reads the current positions, including mutations made by a generator during resume.

For a list comprehension, the compiler checks the inlined bytecode including the induction variable save and restore, a single indexed expression, the list append and the immediate builtin call. It can omit the temporary list if the original builtin is still bound. Calls with filters, extra side effects, custom indexing or unsupported arithmetic resume in Python. The new forms retain the 128-position limit of the indexed reduction path. A successful comprehension earns one region hit and zero absorbed generator entries because there is no generator.

### Whole-process results

Medians include startup. Previous is the indexed tuple release. Each pair compares the same source in both builds.

| Variant | Stock ms | Previous ms | Current ms | vs previous | vs stock | Wins vs previous |
|---|---:|---:|---:|---:|---:|---:|
| sum range | 88.973 | 47.754 | 49.316 | 0.968x | 1.804x | 4/8 |
| sum list | 91.246 | 93.720 | 51.920 | 1.805x | 1.757x | 8/8 |
| sum tuple | 86.519 | 89.200 | 47.985 | 1.859x | 1.803x | 8/8 |
| sum comprehension | 72.593 | 84.487 | 47.923 | 1.763x | 1.515x | 8/8 |
| distinct range | 92.882 | 51.604 | 55.603 | 0.928x | 1.670x | 3/8 |
| distinct list | 91.116 | 103.409 | 49.071 | 2.107x | 1.857x | 8/8 |
| distinct tuple | 94.641 | 110.033 | 53.921 | 2.041x | 1.755x | 8/8 |
| distinct comprehension | 77.444 | 92.046 | 52.381 | 1.757x | 1.478x | 8/8 |
| gather range | 85.951 | 66.482 | 67.293 | 0.988x | 1.277x | 3/8 |
| gather list | 73.135 | 55.226 | 58.750 | 0.940x | 1.245x | 5/8 |
| gather tuple | 72.503 | 58.271 | 61.588 | 0.946x | 1.177x | 4/8 |
| gather comprehension | 57.287 | 68.903 | 51.747 | 1.332x | 1.107x | 8/8 |

The seven newly covered forms won 56 of 56 comparisons with the indexed tuple release. The five already covered forms had higher median process times in this run. Their ratios excluding startup ranged from 1.005x to 1.163x. More samples on a quiet host would help distinguish launch variation from a persistent regression. These comparisons do not establish a speedup for Python programs in general.


### Final build compared with the starting release

This check includes the producer optimization, shared reader and list comprehension changes. It uses the release from before the fourth comparison as its baseline. Warm runs prime separate caches for each build. Times below are medians of eight rotated groups in milliseconds.

```powershell
$base = 'dist/indexed-fusion-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
python $audit --previous $base --launcher $next --suite external --suite indexed --suite gather --case nqueens --case nqueens_9 --case gather_3 --case gather_128 --samples 8 --output .cache/finalcontrols.json
python tools/kernel_lab/bench_stencil_fusion.py --suite --previous $base --launcher $next --pairs 14
```

| Workload | Mode | Stock ms | Starting ms | Final ms | vs starting | vs stock | Wins vs starting |
|---|---|---:|---:|---:|---:|---:|---:|
| N-Queens 8 | Session | 97.567 | 96.770 | 88.392 | 1.095x | 1.104x | 7/8 |
| N-Queens 9 | Session | 643.042 | 541.806 | 481.196 | 1.126x | 1.336x | 8/8 |
| N-Queens 8 | Warm | 98.045 | 91.779 | 86.062 | 1.066x | 1.139x | 6/8 |
| N-Queens 9 | Warm | 621.663 | 515.897 | 464.953 | 1.110x | 1.337x | 8/8 |
| Gather 3 | Session | 252.461 | 258.483 | 252.387 | 1.024x | 1.000x | 6/8 |
| Gather 128 | Session | 106.995 | 135.878 | 58.534 | 2.321x | 1.828x | 8/8 |


The 12 standard controls kept identical native counters. Across 14 pairs per workload, the geometric means were 0.995x for process time and 1.004x for job time. Array math showed the largest process slowdown (47.485 to 50.157 ms). Fannkuch showed the largest job slowdown (31.325 to 33.596 ms). Both merit another measurement before attributing a cause.

All 12 forms also ran through ordinary cold and warm launches. Each entered a native region and matched stock stdout. One cold distinct-count launch over tuple indices recorded 38,398 hits instead of 38,399. Eight repeats with fresh scripts recorded 38,399 on each launch. The fork declines native dispatch while interpreter events are pending. The cause of this particular fallback is unresolved. The packaged session audit had consistent region counts across all timed launches.

The remaining parent-frame estimates include partially optimized work. A useful next measurement is to isolate the cost of advancing the permutation producer and updating its indices, separately from constructing the output tuple. The control with three selections shows little process benefit, so keep short sequences in that comparison.

Verification passed on the Windows fork with 917 selected runtime, coverage and compiler tests, 101 CLI tests with 14 subtests, and 58 standalone tests. The 62 focused tests are included in those counts.

Windows x64 portable archive SHA-256 is `ecbdf1336aa6ea61969370207c865392bd573848d0b63498ee61917e78619b33`. All 1,714 entries passed integrity checks and matched the extracted release.


## Sixth comparison on range advancement and list updates

In six direct runs of the size 9 permutation producer with the previous gather adapter, the median was 318.63 ms. Replacing the suffix rotation with a no-op gave 240.15 ms. Removing only the swap gave 299.08 ms. Omitting the output projection gave 166.63 ms. These diagnostic programs change the output. Their times helped prioritize the work and are excluded from the speedup comparisons.

The new adapter matches a sequence of up to four list operations at a range loop. It accepts integer increments and decrements by small constants, constant assignments, assignments of a local integer minus the index, and a left rotation expressed as `a[i:] = a[i+1:] + a[i:i+1]`. It also recognizes an equality branch after an update. The same code runs in ordinary functions and suspended generators. No function name or input size identifies a benchmark.

The first pass missed the outer loop jump after a `break` in the carry fixture. That version measured 0.920x stock Python over three groups. The compiler now looks past the inner loop exit for a jump back to the creation of `reversed(range(n))`. This path validates both builtins and the loop condition before constructing a range iterator. Python still handles any unrecognized continuation.

The adapter advances an exact range iterator by at most 32 steps per batch. It rotates at most 256 references within an exact list. A failed check before the first store leaves Python in control of that step. Failure after a store resumes at the next uncommitted operation, with the induction variable and iterator already advanced. Custom indexing, negative positions and unsupported values fall back. The optimized loop can share a frame with a tuple gather. The audit records `scan_steps` separately because a single region entry may advance several positions, and a tuple gather can enter without advancing any range.

### Reproduce the comparisons

```powershell
$prev = 'dist/indexed-forms-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$next = 'dist/scan-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$audit = 'tools/kernel_lab/coverage_audit.py'
python $audit --previous $prev --launcher $next --suite scan --samples 9 --output .cache/scan.json
python $audit --previous $prev --launcher $next --suite external --suite indexed --case nqueens --case nqueens_9 --samples 10 --output .cache/scan-queens.json
python tools/kernel_lab/bench_stencil_fusion.py --suite --previous $prev --launcher $next --pairs 14
```

Median Windows process time includes startup. The job ratio excludes startup. Wins compare the current and previous process times in each group. Every measured case matched the corresponding stock Python stdout.

| Case | Stock ms | Previous ms | Current ms | vs stock | vs previous | Job vs previous | Wins | Native steps |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rotate_forward | 113.274 | 125.533 | 45.713 | 2.478x | 2.746x | 8.906x | 9/9 | 496,031 |
| scan_increment_forward | 100.546 | 111.165 | 77.820 | 1.292x | 1.429x | 1.623x | 9/9 | 2,976,000 |
| scan_reset_forward | 82.234 | 89.519 | 74.700 | 1.101x | 1.198x | 1.588x | 7/9 | 2,976,000 |
| rotate_reverse | 121.908 | 132.199 | 47.679 | 2.557x | 2.773x | 10.410x | 9/9 | 496,031 |
| scan_increment_reverse | 91.776 | 95.673 | 78.982 | 1.162x | 1.211x | 1.543x | 7/9 | 2,976,000 |
| scan_reset_reverse | 77.712 | 81.775 | 67.658 | 1.149x | 1.209x | 1.566x | 8/9 | 2,976,000 |
| scan_carry | 111.071 | 121.402 | 86.412 | 1.285x | 1.405x | 1.758x | 9/9 | 999,996 |
| nqueens | 112.290 | 93.449 | 73.126 | 1.536x | 1.278x | 1.451x | 8/10 | 109,599 |
| nqueens_9 | 674.888 | 509.426 | 370.973 | 1.819x | 1.373x | 1.474x | 10/10 | 986,408 |

The seven synthetic fixtures won 58 of 63 paired runs against the previous build. The unchanged N-Queens solver won 18 of 20. All seven independent fixtures entered the native path in both cold and warm launches.

Ordinary warm launches with separately primed caches also matched stock output. Size 8 took 77.472 ms versus 100.887 ms previously and 113.407 ms on stock Python, winning 8 of 8 pairs. Size 9 took 380.062 ms versus 497.161 ms previously and 689.777 ms on stock Python, winning 8 of 8 pairs.

The 12 standard controls had identical native counters, with geometric means of 0.987x for the process and 1.009x for the job. Individual process ratios ranged from 0.911x on 09_recursion to 1.069x on 07_monte_carlo. The scan suite targets supported expressions and measures no population-wide Python coverage rate.

### Verification and cache compatibility

Adding the new compiler header exposed a fixed-width mask that disabled warm entry publication when the compiler directory reached 32 tracked files. The initial build failed 32 tests. The validator now uses each tracked file's nonzero ID to mark presence. A regression test removes and replaces every compiler input in turn. The release builder checks the packaged runtime before archiving it. The check rejected the initial package and accepted the corrected build. The tables above use only the corrected release.

All 938 selected compiler and runtime tests, 101 CLI tests with 14 subtests, and 58 standalone tests passed. A combined cold and cached run preserved 16,001 rotation hits alongside another compiled function. The permutation producer matched object identity and order against itertools for all 125,673 outputs across input lengths zero through eight and every valid projection length. All 1,715 archive entries passed integrity checks and matched the extracted release. The archive SHA-256 is `2ef4e26f4d2ec0655b3241ff2d95c0b9abe7b265e7dc2fed262f83c5c4765d71`.

The next useful comparison is to isolate the cost of creating a sliced index list and its generator before tuple collection. Keep the current direct gather and small-width cases as controls. The large parent-frame estimates in the baseline audit include work that already runs natively.


## Seventh comparison on sliced index sequences and tuple projection

The compiler describes selected indices by their source, offset, stride and count. It adjusts negative and omitted bounds with CPython's slice rules. Exact lists and tuples supply the selected indices directly. A compact range supplies a starting value and step. Bounds and the source are read again for every row. The view is temporary and never escapes into Python.

Sums, distinct counts and immediately consumed comprehensions share this representation for up to 128 positions. A separate path handles `tuple(pool[i] for i in order[start:stop:step])` and the unsliced form for up to 256 positions. It can start at the outer loop on an exact list or tuple iterator. It can also continue after a native scan with an optional local lookup and list exchange. Each completed store has its own resume point. A failed tuple lookup after an exchange returns to Python with the exchange already done. The original partial gather remains available when full projection declines.

The audit now reports `slice_views` for slices read without materialization and `projections` for tuples built without starting the generator. These counters overlap. A successful sliced projection counts once in each. In N-Queens size 9 the producer now avoids all 3,628,790 entries of the recurring generator expression. Range steps remain at 986,408. The overall region count fell from 1,088,639 to 725,760 because a scan and projection can complete together.

### Reproduce the comparisons

```powershell
$prev = 'dist/scan-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$next = 'dist/projection-1215/recompyler-0.2.0-win-amd64/recompyler.exe'
$audit = 'tools/kernel_lab/coverage_audit.py'
python $audit --previous $prev --launcher $next --suite views --samples 8 --output .cache/views.json
python $audit --previous $prev --launcher $next --suite external --suite indexed --case nqueens --case nqueens_9 --samples 10 --output .cache/views-queens.json
python $audit --previous $prev --launcher $next --suite gather --case gather_3 --case gather_128 --samples 8 --output .cache/views-width.json
python tools/kernel_lab/bench_stencil_fusion.py --suite --previous $prev --launcher $next --pairs 14
```

Median Windows process times include startup. Wins compare the two releases within each rotated group. The first five controlled cases select the same 16 positions from differently encoded orders, including invalid indices outside the selected range. The weighted generator and list comprehension compute the same checksum. The tests compare each output with stock Python as well as comparing equivalent forms.

| Case | Stock ms | Previous ms | Current ms | vs stock | vs previous | Wins | Slices avoided | Full projections |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| view_direct | 121.179 | 92.560 | 59.627 | 2.032x | 1.552x | 7/8 | 0 | 140,799 |
| view_prefix | 130.011 | 102.711 | 59.218 | 2.195x | 1.734x | 6/8 | 140,799 | 140,799 |
| view_middle | 157.282 | 108.868 | 73.272 | 2.147x | 1.486x | 7/8 | 140,799 | 140,799 |
| view_reverse | 131.839 | 103.700 | 77.122 | 1.709x | 1.345x | 8/8 | 140,799 | 140,799 |
| view_strided | 144.247 | 104.185 | 76.399 | 1.888x | 1.364x | 7/8 | 140,799 | 140,799 |
| view_weighted | 144.107 | 149.868 | 54.759 | 2.632x | 2.737x | 8/8 | 74,239 | 0 |
| view_distinct | 160.405 | 183.332 | 51.952 | 3.088x | 3.529x | 8/8 | 74,239 | 0 |
| view_list | 106.140 | 112.766 | 55.109 | 1.926x | 2.046x | 7/8 | 74,239 | 0 |
| nqueens | 102.041 | 70.079 | 54.324 | 1.878x | 1.290x | 8/10 | 40,319 | 40,319 |
| nqueens_9 | 685.513 | 345.567 | 198.429 | 3.455x | 1.742x | 10/10 | 362,879 | 362,879 |
| gather_3 | 296.547 | 287.090 | 120.095 | 2.469x | 2.391x | 8/8 | 0 | 799,999 |
| gather_128 | 112.362 | 57.787 | 48.045 | 2.339x | 1.203x | 8/8 | 0 | 18,687 |

All eight view fixtures improved in median time, winning 58 of 64 pairs against the previous release. Ordinary warm launches with separate caches matched stock output and won all eight comparisons at each solver size. Size 8 took 60.655 ms versus 80.989 ms previously and 109.146 ms on stock. Size 9 took 201.282 ms versus 352.620 ms previously and 652.970 ms on stock.

The 12 standard controls retained the same counters across 14 pairs each. Geometric means were 1.010x for the process and 1.008x for the job. Individual process ratios ranged from 0.973x for integer dictionary DP to 1.058x for word scoring. These results support a targeted improvement for indexed loops. They give little evidence of a change on unrelated code.

### Verification

All eight scripts produced matching stdout on both initial and repeat launches. Some immediate reruns still reported cold mode. With a one-second pause, all repeat launches reported tier 0 or warm mode. The list comprehension fixture occasionally recorded one fewer native hit when cold, including one of eight additional launches with fresh script names. The cause of that single-row fallback remains unconfirmed. Timed session counters agreed with the separate instrumented audit.

The selected suites passed 952 runtime, compiler and coverage tests, 101 CLI tests with 14 subtests, and 58 standalone tests. The producer preserved order and identity for 125,673 output tuples compared with itertools, covering input sizes zero through eight and every legal projection length. All 1,716 archive entries passed integrity checks and matched the extracted release. The SHA-256 of the Windows archive is `71479d65a6acf2e76fd78a9bb1e6dd8f588d1f245f944ea1397190397c666420`.

## Eighth comparison on direct slice consumers

The shared view now handles windows like `data[i:i+width]`, constant slices and reversed or strided bounds. A loop can start with a guarded builtin call, optionally preceded by a local accumulator load. A matching adjacent call can share the first traversal when its operands have identical bytecode. For example, the two slices in `max(a[i:i+w]) - min(a[i:i+w])` can disappear together. The rest of the loop still runs in Python.

Exact lists, tuples, compact ranges, bytes and bytearrays can feed length, integer sum, minimum, maximum and truth tests. The implementation caps scans and conversions at 2,048 selected elements. Length only needs the adjusted bounds. List and tuple conversions on lists and tuples produce the final collection directly, respecting the identity of a fully sliced tuple. Shadowed names, arbitrary callbacks, unsupported numeric types and exceptional cases fall back to Python. A slice that escapes still needs its own storage.

### Reproduction

Use the unpacked Windows packages and the same stock Python installation for both builds. The last two commands use the local pyperformance 1.14.0 corpus.

```powershell
$prev = "dist/projection-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$next = "dist/shared-views-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/coverage_audit.py --previous $prev --launcher $next --check-consumers --samples 8
python tools/kernel_lab/coverage_audit.py --previous $prev --launcher $next --suite views --suite indexed --case view_strided --case view_weighted --case view_distinct --case weighted_rows --samples 7
python tools/kernel_lab/slice_inventory.py ../../recompyler-coverage/corpus/pyperformance-1.14.0/benchmarks --output .cache/slices.json
python tools/kernel_lab/coverage_audit.py --previous $prev --launcher $next --suite slice_examples --samples 6 --explain
```

The auditor checks stdout against stock Python and compares session region counts with an independent instrumented run. The consumer checks also require the expected number of avoided slices and shared traversals. The first iteration runs in Python. All 15 checks passed, including zero work on both fallback cases. Running the same check on the previous launcher for `window_span` returned failure as expected despite correct output.

### Process results

Times are medians in milliseconds, including process startup. Wins compare the current and previous releases. Counts come from one instrumented run. The first 13 rows are constructed positive cases, followed by two fallback cases, four older controls and two isolated corpus examples.

| Case | Stock ms | Previous ms | Current ms | vs stock | vs previous | Wins | Slices avoided | Shared traversals |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rolling_sum | 98.473 | 101.008 | 62.637 | 1.572x | 1.613x | 8/8 | 138,239 | 0 |
| window_span | 216.325 | 262.663 | 71.598 | 3.021x | 3.669x | 8/8 | 276,478 | 138,239 |
| sum_length | 115.349 | 124.803 | 64.839 | 1.779x | 1.925x | 8/8 | 276,478 | 138,239 |
| strided_min | 63.969 | 78.220 | 50.368 | 1.270x | 1.553x | 8/8 | 138,239 | 0 |
| bytes_max | 109.449 | 120.489 | 65.873 | 1.662x | 1.829x | 8/8 | 138,239 | 0 |
| bytes_sum | 81.218 | 81.496 | 60.873 | 1.334x | 1.339x | 8/8 | 138,239 | 0 |
| prefix_len | 72.645 | 89.231 | 38.515 | 1.886x | 2.317x | 8/8 | 138,239 | 0 |
| any_zeroes | 99.508 | 119.371 | 61.848 | 1.609x | 1.930x | 8/8 | 138,239 | 0 |
| all_ones | 99.549 | 113.888 | 68.011 | 1.464x | 1.675x | 8/8 | 138,239 | 0 |
| tuple_copy | 69.603 | 78.394 | 61.744 | 1.127x | 1.270x | 8/8 | 138,239 | 0 |
| list_copy | 65.069 | 80.396 | 67.602 | 0.963x | 1.189x | 8/8 | 138,239 | 0 |
| row_sum | 86.591 | 89.939 | 59.989 | 1.443x | 1.499x | 8/8 | 134,399 | 0 |
| constant_slice | 205.914 | 246.966 | 66.395 | 3.101x | 3.720x | 8/8 | 268,798 | 134,399 |
| escaping_windows | 30.581 | 36.625 | 38.952 | 0.785x | 0.940x | 4/8 | 0 | 0 |
| float_windows | 115.155 | 122.110 | 121.142 | 0.951x | 1.008x | 4/8 | 0 | 0 |
| view_strided | 125.307 | 55.556 | 60.816 | 2.060x | 0.914x | 1/7 | 140,799 | 0 |
| view_weighted | 124.820 | 43.539 | 44.837 | 2.784x | 0.971x | 0/7 | 74,239 | 0 |
| view_distinct | 133.666 | 51.833 | 48.653 | 2.747x | 1.065x | 5/7 | 74,239 | 0 |
| weighted_rows | 88.687 | 47.204 | 44.445 | 1.995x | 1.062x | 4/7 | 0 | 0 |
| nbody_pairs | 87.416 | 96.213 | 119.561 | 0.731x | 0.805x | 0/6 | 0 | 0 |
| bpe_pairs | 76.062 | 76.048 | 75.638 | 1.006x | 1.005x | 2/6 | 0 | 0 |

The 13 targeted cases won 104 of 104 pairs against the previous release. Twelve beat stock Python. List conversion still took 2.5 ms longer than stock. The 12 standard benchmarks had geometric means of 1.000x for process time and 1.006x for job time across 14 pairs each. Ordinary warm N-Queens runs measured 45.313 ms at size 8 and 172.968 ms at size 9, respectively 1.903x and 3.318x against stock. Those solver cases already used the earlier indexed implementation.

### How frequently does this apply?

The inventory counts one-dimensional slice syntax in Python files, excluding test directories, site-packages and virtual environments. It records the immediate consumer, enclosing explicit for loop and simple reads of a local in the following statement. These are search hints. They do not establish runtime frequency, binding, safe aliasing or eligibility for native execution.

| Source | Files | Slices | Direct supported calls | Assignments | Other calls | Iteration |
|---|---:|---:|---:|---:|---:|---:|
| pyperformance 1.14.0 | 151 | 147 | 0 | 45 | 29 | 18 |
| Python 3.14 Lib | 720 | 2,141 | 14 | 629 | 402 | 91 |

Both scans completed without parse errors. Only two of the 14 direct calls in Lib were inside explicit for loops. Of 45 assignments in pyperformance, 17 were inside for loops. Six assignments had a simple next-statement read. One was the local slice iterated in N-body. All four slice arguments to zip were in the BPE tokenizer.

The two extracted examples preserve the N-body combinations function and the nested BPE pair-counting loop, with separate deterministic data and drivers. Neither installed a native plan. The compiler replay first stopped at a local store for combinations and a global lookup for count. These are partial workloads. Whole-program speedups cannot be inferred from these drivers. The next coverage work should track slices into local iteration and overlapping zip inputs, checking for mutations and callbacks that would expose a missing snapshot.

### Repeat comparisons and limitations

The original directories showed an unusually large N-body pair slowdown in all six initial pairs and all 14 pairs with launcher order reversed. Disabling the candidate check did not remove it. Direct execution of the same driver by the bundled Python with `-S` reproduced the difference without RecomPyler hooks. Both packages had identical Python executable and runtime DLL hashes. In ordinary warm-cache mode both recorded 480 hits, with 68.416 ms for the previous release and 70.140 ms for the current release, five wins each.

To check for installation effects, I extracted the two archives to new sibling directories and reran eight pairs, then primed each by running the N-body pairs script once in a native session with bytecode writes allowed and repeated the audit. Ratios below are previous process time divided by current process time in each comparison.

| Case | Original | Fresh extraction | After priming |
|---|---:|---:|---:|
| view_strided | 0.914x | 1.022x | 0.859x |
| view_weighted | 0.971x | 0.997x | 1.046x |
| nbody_pairs | 0.805x | 0.961x | 1.080x |
| bpe_pairs | 1.005x | 1.024x | 1.043x |
| rolling_sum | 1.613x | 1.313x | 1.627x |
| window_span | 3.669x | 2.501x | 3.873x |
| list_copy | 1.189x | 1.135x | 1.156x |
| constant_slice | 3.720x | 2.451x | 3.651x |

The cause of the directory-dependent N-body difference remains unresolved. Both fresh-directory comparisons split the N-body pairs evenly. The strided index control remains a regression risk. The previous version won 11 of 14 reversed-order comparisons in the original directories and seven of eight primed comparisons in the new directories. Its native counts were unchanged. Startup cost also matters. With bytecode writes suppressed on the fresh extraction, rolling sum took 118.51 ms, slower than stock Python. After priming it took 60.45 ms, 1.596x faster than stock.

### Verification

The selected suites passed 967 runtime, compiler and coverage tests, 101 CLI tests with 14 subtests, and 58 standalone tests. A repeat of 114 focused tests included three new audit and inventory tests, bringing the total to 1,129 distinct tests. Differential tests include 4,000 randomized inputs across eight builtins, plus aliasing, identity, exceptions, rebinding and fallback checks.

All 15 scripts matched stock stdout on initial and repeat ordinary launches. Two cold runs, window span and row sum, recorded one fewer native hit than expected. The repeat runs reached the expected counts on all 13 positive cases. Native-session checks had exact counts. All 1,717 archive entries passed integrity checks and matched the extracted build. SHA-256 is `44a378debc25e4a851f6aff8d014af2a0123cac94f97cfc298e59ccf82c55a65`.

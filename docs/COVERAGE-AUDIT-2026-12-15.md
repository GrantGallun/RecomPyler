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

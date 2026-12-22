# RecomPyler session performance, December 16, 2026

The `session-d` Windows x64 build beat stock CPython 3.14.4 on all 159 script medians in the confirmation run and in the combined measurements. It missed one script on the initial run. All comparisons used the same build. This is a measurement on one machine. Startup and the installed Python environment affect the result.

| Run | Scripts at or above parity | Native pair wins | Median speedup | Geometric mean |
|---|---:|---:|---:|---:|
| Initial, eight pairs per script | 158/159 | 1,267/1,272 | 1.751× | 1.904× |
| Independent confirmation | 159/159 | 1,385/1,432 | 1.817× | 1.920× |
| Combined | 159/159 | 2,652/2,704 | 1.778× | 1.901× |

The initial run missed `meteor` by 0.97 ms. Before confirmation we set a fixed budget of 48 fresh pairs for every script with an initial ratio below 1.12× and eight fresh pairs for all others. All four extended comparisons passed. The combined ratios divide medians of the pooled process times for each script. Each script contributes one ratio to the suite median and geometric mean. No timing samples were removed.

| Extended case | Initial ratio | Confirmation ratio | Combined stock (ms) | Combined native (ms) | Combined wins |
|---|---:|---:|---:|---:|---:|
| meteor | 0.991× | 1.031× | 114.802 | 112.038 | 37/56 |
| decimal_pi | 1.053× | 1.072× | 157.367 | 146.324 | 51/56 |
| tree | 1.085× | 1.075× | 101.365 | 92.748 | 43/56 |
| 08_word_score | 1.112× | 1.230× | 52.416 | 43.122 | 56/56 |

Stock ran `python script.py`. RecomPyler ran `session --native --stats --repeat 1 script.py`. Each pair alternated order in new processes with a zero hash seed, Python JIT disabled and bytecode writes disabled. The initial audit used [the pinned baseline](../tools/kernel_lab/native-work-159.json). All source and stdout hashes, whole-call counts, regions and stream steps matched for all 159 scripts. Of those, 121 had whole native calls and 38 had only native regions. The same release passed 91 work checks and 904 targeted tests. Confirmation reused the independent per-function inspection, verified source and stdout again and checked the whole-call and region totals on every native launch.

[Per-script results](parity-159.csv) include both runs and their combined medians. See [COVERAGE-SEARCH.md](COVERAGE-SEARCH.md) for the initial command. The local evidence in `.cache/parity-1216` includes `session-d.json`, `confirm.py`, `confirmed.json`, `d-focus.json`, `installed.log` and `all-d.log`.

## What changed

The fixed-count session closes its native handles on every job. On the last job it lets session shutdown release the monitoring tool, skips rearming CALL events and leaves cyclic garbage collection to normal shutdown. Shared and local sessions still run a young collection between jobs. Streaming jobs retain their previous cleanup because another request can arrive. Skipping the last explicit collection affects both native and no-JIT sessions. Shutdown time remains in the process measurement.

When only one possible kernel has no named dependencies and an indexed plan can verify the code object, the session can bind it before the first call. The plan reads live arguments and checks guards on the real frame. Other cases use ordinary discovery. Compilation and installation count toward job time. A dormant definition cannot cause backoff in the next job. Regression tests cover unused definitions, custom arithmetic, repeated requests, a rejected direct plan and releasing the monitoring tool.

The launcher also avoids loading the numeric leaf planner when no tuple can be built. Stateful planning requires a candidate heap class. Both paths now reject unsupported frames before importing the planners.

## Where time went

The separate focused comparison rotated 18 rounds of three fresh processes per script. All times below are median job milliseconds, which exclude interpreter startup and shutdown. The no-JIT control uses the new portable runtime.

| Script | Earlier native | New native | New no-JIT | Earlier setup | New setup |
|---|---:|---:|---:|---:|---:|
| ref_fallback | 0.719 | 0.384 | 0.340 | 0.024 | 0.014 |
| ref_sparse | 1.872 | 1.552 | 1.419 | 0.023 | 0.013 |
| meteor | 70.275 | 70.754 | 68.580 | 3.471 | 3.195 |
| widgets | 26.178 | 25.758 | 25.977 | 2.566 | 2.563 |
| barnes_hut | 20.682 | 20.189 | 19.620 | 3.207 | 3.334 |

On the four-element optional sum, changing cleanup alone lowered job time from 0.692 to 0.391 ms in 20 rounds. Its no-JIT control dropped from 0.590 to 0.335 ms as well. The corresponding native process medians were 31.70 and 31.55 ms. In a separate 24-round comparison, adding direct binding brought the job median from 0.399 to 0.368 ms. The focused measurements do not establish a consistent reduction in process time relative to the previous build.

For an isolated check, the patched interpreter alternated ordinary function calls with the installed native handle on identical, preconstructed arguments, with 12 samples per side and 120,000 calls per sample at the original input size. Each timed loop used the same call harness. All measured native calls completed. The optional sum took 59.3 ns per native call versus 84.3 ns interpreted. The two-key projection took 67.9 versus 84.7 ns. At 48 calls those differences save only about 1.2 and 0.8 microseconds. Even the new 13–14 microseconds of setup exceeds those savings.

## Rejected experiments

The search in `meteor` rejected 389,585 of 441,051 candidate sets. Two prototypes batched checks of exact frozen sets on real loop backedges. They performed 274,664 and 305,647 checks in native code but added dispatch to other loops in the same function. Neither improved median execution with compilation excluded. Both were removed. The retained native work is the original 107 transformation calls covering 439 steps.

A separate temporary loader used source hashes to check embedded standard-library bytecode during startup. In 30 rounds on `meteor` it took 109.42 ms versus 109.01 ms without the loader. The build without the loader beat stock in 21 of those 30 rounds. The loader was removed. These exploratory runs are excluded from the full comparisons.

## Consolidation follow-up

The consolidated Windows build preserved the source and stdout hashes for **159/159** fixtures and the exact whole-call, region and stream-step counts for **168/168** tracked functions. All 91 work checks and 906 targeted tests passed. [Architecture](ARCHITECTURE.md) maps the shared planner, runtime guards and scalar emitter. The subtraction regression test covers an operation missed by the pinned scripts.

Across 852 fresh process pairs against stock CPython 3.14.4, native won 822 pairs and all 159 script medians. The geometric mean was 1.801×. The closest result was `meteor` at 144.52 ms stock and 141.48 ms native. Each case got four alternating pairs, or 16 if the earlier `session-d` confirmation ratio was below 1.13×. Six cases below 1.10× on this first pass got 24 more pairs each. All samples were retained. Compare builds directly below because machine load and sample budgets differ from the earlier run.

### Direct comparison with session-d

The 13 workloads below ran in 12 rounds rotating the previous build, the consolidated build and the bundled no-JIT control. A further 24 rounds alternated the two native builds. All launches checked output. Native launches also checked work counts. The geometric mean of previous-to-current median ratios was 1.006× for process time and 1.005× for job time. Seven job medians increased. The clearest improvement was `decimal_pi`, which won every job pair. Small differences varied with run order and load. For example, the strided dot product had a higher median but won 19 of 36 pairs.

| Script | Previous job ms | Current job ms | Current job wins / 36 | Process speedup |
| --- | ---: | ---: | ---: | ---: |
| `scimark_mc` | 6.093 | 6.224 | 12 | 1.002× |
| `deltablue` | 15.755 | 14.861 | 18 | 1.016× |
| `richards` | 35.728 | 35.326 | 18 | 0.973× |
| `barnes_hut` | 36.910 | 36.098 | 22 | 1.006× |
| `tree` | 75.844 | 76.389 | 20 | 1.000× |
| `decimal_pi` | 170.631 | 144.069 | 36 | 1.127× |
| `float` | 67.106 | 67.364 | 15 | 1.009× |
| `mixed_custom` | 8.187 | 7.994 | 17 | 0.989× |
| `ref_fallback` | 0.620 | 0.664 | 14 | 1.001× |
| `ref_sparse` | 2.236 | 2.355 | 17 | 0.988× |
| `bpe_pairs` | 14.380 | 14.716 | 16 | 0.965× |
| `variant_windowdot_slices` | 11.707 | 11.374 | 17 | 0.981× |
| `variant_windowdot_strided` | 11.118 | 11.919 | 19 | 1.033× |

### Setup and execution

In the first 12 three-way rounds, 10 of 13 job medians beat the bundled interpreter's `--no-jit` mode. For the three losses, a separate probe alternated plain and installed calls on the same interpreter for 18 rounds. The two reference probes ran 30,000 calls per sample on preconstructed arguments. The simulation ran the original eight steps per sample and completed 44,011 native calls. Installation and one warmup were outside the timed samples.

| Workload | No-JIT job | Native job | Plain after warmup | Installed after warmup |
| --- | ---: | ---: | ---: | ---: |
| `ref_fallback` | 0.508 ms | 0.558 ms | 133.5 ns/call | 96.3 ns/call |
| `ref_sparse` | 1.698 ms | 2.248 ms | 104.0 ns/call | 75.6 ns/call |
| `barnes_hut` | 25.936 ms | 28.715 ms | 23.25 ms/simulation | 20.04 ms/simulation |

At 48 calls the two small kernels save an estimated 1.8 and 1.4 µs. Isolated installation took 16.1 and 14.0 µs respectively. The simulation saved about 3.2 ms after warmup, while the native session reported 4.6 ms of compile time. Setup alone can exceed the savings. These probes do not attribute the entire job gap to compilation.

## Setup and plan reuse

This run compares the previous consolidation build and the new setup changes on Windows x64. Both session builds used the same patched interpreter. Each of the 13 scripts ran 18 times in each of three modes, rotating the two native builds and the new build with `--no-jit`. Every launch had to match the pinned output. Both native launchers also had to meet the exact whole-call and region counts.

The geometric mean speedup over the previous build was 1.038x for job time and 1.021x for full process time. Eleven job medians improved. The small optional sum and the strided window dot product had higher job medians. The last column counts individual job wins against the bundled interpreter with JIT disabled. Setup is the session's reported `compile_ms`, a component of the job time. All times are medians in milliseconds.

| Script | Prior setup | New setup | Prior job | New job | No-JIT job | Wins vs no-JIT |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `scimark_mc` | 1.611 | 0.874 | 4.708 | 4.155 | 45.923 | 18/18 |
| `deltablue` | 1.278 | 0.485 | 8.217 | 7.796 | 9.995 | 17/18 |
| `richards` | 0.055 | 0.055 | 19.678 | 19.426 | 25.754 | 18/18 |
| `barnes_hut` | 3.303 | 1.479 | 20.508 | 19.132 | 19.770 | 14/18 |
| `tree` | 0.022 | 0.022 | 43.942 | 43.754 | 43.972 | 11/18 |
| `decimal_pi` | 0.032 | 0.032 | 86.551 | 85.343 | 96.904 | 17/18 |
| `float` | 1.887 | 0.801 | 41.282 | 37.228 | 44.526 | 17/18 |
| `mixed_custom` | 0.032 | 0.014 | 4.659 | 4.581 | 36.301 | 18/18 |
| `ref_fallback` | 0.016 | 0.013 | 0.395 | 0.396 | 0.362 | 3/18 |
| `ref_sparse` | 0.016 | 0.013 | 1.575 | 1.504 | 1.457 | 7/18 |
| `bpe_pairs` | 0.030 | 0.030 | 10.566 | 10.033 | 44.839 | 18/18 |
| `variant_windowdot_slices` | 0.030 | 0.032 | 9.860 | 9.544 | 135.668 | 18/18 |
| `variant_windowdot_strided` | 0.029 | 0.031 | 9.327 | 9.675 | 136.029 | 18/18 |

The cold compiler now checks current constructor and method bindings before loading whole-function lowering. An eligible range inside an unsupported wrapper can still compile. Scalar regions share instruction decoding and arithmetic with the main compiler, and a fresh job can reuse a numeric leaf schedule with new bindings. Direct sequence entries skip monitoring and admission feedback when no other candidate needs discovery.

`barnes_hut` improved from 20.508 to 19.132 ms, with 44,011 native calls. Both tiny reference fixtures still cost more than running the same interpreter with JIT disabled. Each executes only 48 calls. The setup reduction there was about 3 microseconds per job.

### Coverage and stock comparison

All 159 script medians beat stock CPython 3.14.4 in both the initial screen and the pooled results. The final geometric mean speedup was 1.8985x with 779 wins in 804 fresh process pairs. The closest was `meteor` at 112.50 ms stock and 109.61 ms native. Sample counts follow the consolidation protocol above. The four scripts that received 24 extra pairs were `08_word_score`, `meteor`, `mixed_three_items` and `tree`.

All 159 source and output hashes and all 168 tracked functions' pinned work counts matched. The 297 nonzero counters from the previous build, including views, scan steps and fused work, were unchanged. Fresh profiles passed 91 work checks. Targeted testing covered 1,166 distinct cases. The revised auditor also compared both binaries successfully on a partial numeric reduction and a whole sparse gather.

## Unified function analysis and range planning

On the 159-script discovery trace, the runner and session took 403 opcode snapshots for 403 distinct inspected code objects, down from 1,472 snapshots. This measures screening. Inlined helpers can still require a fresh decode. The 129 successful stencil lowerings matched the previous build. All 297 nonzero work counters matched and the two test groups passed 915 and 337 tests.

The unpinned screen initially beat stock in 156/159 process medians (660/708 pairs). Including 24 additional rounds each for six scripts gave 159/159 (790/852, 1.9495× geometric mean). A separate run pinned all three processes to logical CPU 8. Its first four rounds gave 159/159 (634/636). Including 24 more rounds for `meteor` gave 657/660 and 1.9608×. Against the preceding native build, pinned process speed was 1.0038× and job speed was 1.0520×. Seven job medians were over 5% slower in that short screen. The following comparison retests them.

## Shared storage analysis and regression checks

This comparison uses the unified function analysis build above as the native baseline. Code discovery now loads independently of the script cache. Local escape and storage facts are shared across lowering attempts. Argument ownership and borrowed slot checks still run against the selected layout and emitted instructions.

| Work across the same 159 sources | Before | After |
| --- | ---: | ---: |
| Whole-function lowering attempts | 202 | 190 |
| Successful lowerings | 129 | 129 |
| Failed attempts | 73 | 61 |
| Range schedules | 15 | 15 |
| Accepted / declined closed forms | 8 / 2 | 8 / 2 |
| Nonzero native-work counters | 297 | 297 |

The eliminated failures came from `widgets` (5), `08_word_score` (3), `meteor` (2) and the two nested-function wrappers (1 each). The probes compared argument kinds and the first five emitted specification fields on successful attempts, excluding process-local bindings. All matched. All source and stdout hashes, work on 168 tracked functions and 91 fresh profile checks passed. A script with native work can still spend time in Python.

### Intermediate experiments

* Replacing the sign-dependent overflow test in the shared accumulator helped mixed dot products. Initially the inner indexed fold kept its own check, and `variant_sum_range` slowed from 2.881 to 2.980 ms. Sharing the check in both loops brought it to 2.558 ms against 2.873 ms in 20 new pairs. Signed overflow tests check the exact prefix handed to Python.
* On the intermediate build, `ref_polymorphic` took about 8 or 14 ms per job. The slow mode occurred with zero overflow-table collisions on an address probe. Bucket collisions alone do not explain this. A type-version bucket experiment improved the median from 13.647 to 8.072 ms in one comparison, then took 13.977 ms against 8.822 ms on the original baseline. We removed that change. The reason for the two timing modes remains uncertain.
* The final build instead transfers an exactly sized private heap buffer when returning a list of references on GIL builds. This eliminates one allocation and one pointer copy for eligible results. The tests retain multiple outputs past native teardown, check capacity and reference counts, then resize and clear the lists. The final debug-allocator run covered 101 reference, numeric layout and native-path cases.
* A nested local function cannot be stored in the current native slot ABI. Leaving a wrapper with no global names under call observation avoided loading the full compiler for that failed attempt. `entry_range_nested` improved from 1.897 to 0.726 ms. It won 18/18 paired jobs against the intermediate build.
* After the storage transfer change, the 22-case control showed the reference replacement job dropping from 13.356 to 9.353 ms. A separate comparison kept the final Python analysis from that stage and swapped just the native extension in one scratch release. With the new extension, `ref_replace` won 20/20 pairs, but `mixed_indexed` lost 20/20 (7.870 to 8.398 ms). This isolated a runtime loss even with the same launcher, compiler code, path and interpreter DLL.
* Repeated read-only arguments with the same numeric conversion now borrow the first argument's packed storage. Strict float inputs and writable inputs remain separate. In 16 fresh pairs against the preceding experiment, `mixed_indexed` improved from 8.385 to 7.422 ms with 15 wins. `mixed_vectors` also improved in this comparison but has distinct arguments and cannot benefit directly from alias reuse.
* The alias-sharing build regressed on `mixed_late`, which has a type change near the end of an otherwise homogeneous input. The next build remembers just the previous failed index and samples the current element when in bounds. The original full guard remains. Job time fell from 10.818 to 7.397 ms in 16/16 paired wins against that experiment. The two zipped reductions `mixed_fallback` and `mixed_custom` lost 16/16 and 15/16 against the same intermediate build. They use the separate stream path. The build comparison cannot establish why their timing moved.

### Final build protocol

Each launch checked the pinned source and output hashes. Every native launch also checked total hits and region counts. The process screen used four fresh launches per side, rotating and reversing the order on logical CPU 8. Scripts within 10% of stock or slower received 24 additional rounds. Ratios use the median of each side, then the geometric mean over scripts. The job comparison excludes process startup. A separate focused run used 18 rounds each of both native builds and the same release with `--no-jit`.

> **Recovery note, December 17.** The original text above comes from the saved `owner-sample-1216` snapshot. An encoding error truncated the working copy. The sections from “Completing the 38 region-only cases” through “Storage after four applications” were reconstructed from retained measurements, test logs and the project handoff. Some details and original wording could not be recovered. “Warm publication and startup” records the subsequent work.

## Completing the 38 region-only cases

These December 16 results were reconstructed from saved runs. Of 159 fixed scripts with 168 tracked functions, 121 originally recorded at least one whole native call. The other 38 entered native regions. For each changed function the audit required the same function name, a whole hit per observed call, zero residual region hits and at least the old stream-step count. Each benchmark run checked the source and stdout hashes. A whole caller can still invoke Python, allocate objects or execute a small fraction of a script’s total work.

The portable comparisons used fresh processes on logical processor 8, rotating run order, a fixed hash seed and the interpreter JIT disabled. A job is the reported wall time inside `session --native --stats --repeat 1`. Process time includes launching the executable. Ratios divide the earlier median by the later median. Stock Python was measured separately as a process.

### Early comparisons and the first 30 callers

The layout and gather trials were sensitive to the run environment. Against `owner-share-1216` the layout-order jobs for `mixed_late` ran 1.48× faster on both processors 4 and 8. In the gather-entry confirmation with 24 pairs per processor the ratios were 0.92× and 0.89× for that case, 1.18× for `mixed_indexed` and 1.51× and 1.50× for `mixed_vectors`. A separate 12-pair comparison changing the plugin-autoload environment variable shifted `mixed_late` from 0.94× to 1.45× and `mixed_vectors` from 1.52× to 1.00×. The individual gains cannot safely be added.

`whole-1216` moved 30 scripts to whole calls, reaching 151/159. Against `gather-entry-1216`, eight matched runs per changed script gave 231/240 faster processes and 208/240 faster jobs. All 30 process medians improved, as did 26 job medians. Geometric mean ratios were 1.440× for processes and 6.847× for jobs.

| Selected jobs | Earlier ms | Later ms |
|---|---:|---:|
| `gather_3` | 58.097 | 8.488 |
| `gather_8` | 28.120 | 4.822 |
| `scan_carry` | 45.420 | 0.169 |
| `scan_increment_forward` | 32.774 | 0.173 |
| `rotate_reverse` | 8.288 | 0.176 |
| `variant_neighbors_zip` | 37.116 | 2.665 |
| `view_strided` | 21.815 | 10.300 |
| `nbody_pairs` | 41.294 | 34.710 |
| `decimal_pi` | 81.109 | 80.428 |

Four short jobs regressed. The float event and format cases rose from 3.104 and 3.079 ms to 3.399 and 3.447 ms. Reported compile time rose by about 0.3 ms each. The range capture and handled cases rose from 1.832 and 0.666 ms to 1.873 and 0.690 ms.

### The remaining eight

`effects-final` reached 154 scripts. Across 11 scripts with 36 pairs each against `whole-1216`, jobs improved in 379/396 pairs and processes in 304/396. The three new callers were `deltablue` (7.268 to 7.123 ms), `escaping_windows` (2.119 to 0.446 ms) and `mixed_custom` (4.409 to 3.991 ms). The last process median increased from 35.461 to 35.513 ms.

`entry-1216` reached 157 and `caller-1216` reached 159. The following comparison pools 12 initial pairs and 24 confirmation pairs per script against `effects-final`. The entry and caller changes were measured together.

| Script | Work observed or guarded | Job ms before → after | Process ms before → after |
|---|---|---:|---:|
| `bpe_pairs` | 476,160 private pair increments | 9.038 → 3.505 | 39.466 → 33.654 |
| `nqueens` | Generator setup and indexed filters | 14.977 → 10.030 | 46.250 → 40.871 |
| `nqueens_9` | Same rules, 403,200 projections across both scripts | 132.767 → 88.927 | 165.998 → 121.950 |
| `richards` | 106,604 linked dispatch decisions, actions remain live | 18.301 → 17.869 | 52.149 → 51.128 |
| `scimark_mc` | Stateful range entry, 120,000 iterations | 4.093 → 4.041 | 37.008 → 37.024 |

Including three controls, 221/288 jobs and 204/288 processes improved. Job medians slipped by 0.019 ms on `view_strided` and 0.003 ms on `variant_neighbors_zip`. Only `tree` retained any region hits alongside its whole calls. Against stock Python the initial process comparison won 158/159 script medians. After the additional close-case runs, all 159 medians improved with 718/724 pair wins and a 2.151× geometric mean. The narrowest was `meteor` at 1.039×.

## Native work and representation costs

The separate `caller-1216/native-headroom-159.csv` comparison used the same executable with `--no-jit` and `--native`. Including follow-ups, 155/159 job medians and 154/159 process medians improved. The median job ratio was 6.948× and the median process ratio 1.821×. The estimated time outside the job was 31.726 ms at the median. Holding that cost fixed, halving every job would yield a modeled median process gain of only 1.089×. The slower jobs were `meteor`, `widgets`, `ref_sparse` and `ref_fallback`. The process list also included `barnes_hut`.

Temporary source rewrites with matching output suggested where to look next. Over ten runs the job ratios included 3.27× for `rolling_sum`, 3.95× for `window_span`, 4.07× for `mixed_three_items` and 15.77× for `nbody_pairs`. Several rewrites changed native hit counts. These probes measure alternative representations and do not establish compiler gains.

### Scalar reuse and bounded packing

`work-final` kept the caller build’s tracked work unchanged across all 159 scripts. Exact callback-free scalar reductions can reuse bounded integer prefixes or a private per-call memo keyed by source and normalized slice. Visible results retain separate boxing. Mixed numeric packing requires a width proof, a float first row and validation of the remaining elements. The previous failed position is checked early on retry, with full validation on success.

Against `caller-1216`, 12 pairs per script on 17 targeted cases gave 174/204 faster jobs and 165/204 faster processes. Geometric mean ratios were 3.540× and 1.345× respectively.

| Script | Earlier job ms | Later job ms |
|---|---:|---:|
| `rolling_sum` | 22.442 | 2.374 |
| `window_span` | 27.955 | 2.646 |
| `bytes_sum` | 21.965 | 2.396 |
| `bytes_max` | 25.463 | 2.588 |
| `all_ones` | 26.889 | 2.678 |
| `any_zeroes` | 23.459 | 2.623 |
| `sum_length` | 22.760 | 2.521 |
| `constant_slice` | 22.468 | 2.154 |
| `row_sum` | 21.960 | 4.380 |
| `mixed_three_items` | 43.108 | 9.409 |

The nine repeated reductions ranged from 5.01× to 10.57×. Bounded packing reached 32 calls on `mixed_three_items` for a 4.58× job ratio. Seven controls with 36 pairs each showed smaller changes. Four job medians improved and three slipped, including `float_windows` from 9.852 to 9.967 ms. Six process medians improved. The geometric mean ratios were 1.031× for jobs and 1.012× for processes.

Independent overlapping, reversed and scattered reductions gave 9.58×, 10.42× and 6.27× job ratios over 12 pairs. Their process ratios were 1.32×, 1.58× and 1.03×. A separate bounded formula reached 29 calls and 2.78× jobs. The first late guard miss trial cost about 22% extra job time. The final pinned 32-pair retest still showed overhead on unique queries (4.066 to 4.119 ms), tiny queries (0.546 to 0.568 ms) and repeated misses (28.253 to 28.806 ms). Across 18 isolated installed-call pairs the first two improved by about 2%, while the miss cost rose from 0.780 to 0.799 ms.

The final stock comparison took 12 pairs on the 17 targets, four on the remaining scripts and 24 more on the close case. All 159 process medians improved, with 794/796 pair wins, a median ratio of 2.112× and geometric mean of 2.241×. `meteor` was closest at 1.060×. A separate four-run profiling sample showed a process loss of 19.77 ms on that script, with 95% of samples in `solve`. Whole-call coverage alone gives little information about where time remains.

Saved debug test runs reported 857 passes for `whole-1216`, 866 for `effects-final`, 894 for `caller-1216` and 927 for `work-final`. Intermediate runs included failures, including three in `entry-1216`. The earlier layout-order run had 78 failures and 14 errors, including build-directory access errors. A stock gather-entry run had 13 setup errors importing `bench`. Separate slot and typed reruns reported 14 and 35 passes. These counts describe distinct runs and do not establish a clean full repository suite.

## Cross-function return demand

The comparisons below are reconstructed from saved runs. Job ratios use the launcher's reported work time. Process ratios include launching the interpreter. Both divide the comparison time by the candidate time, so values above 1 favor the candidate. Each section identifies its own baseline. The independent cases exercise individual mechanisms and do not estimate an application-wide speedup.

Against `work-final`, the `demand` build checked the active caller and the use of the returned list. It could answer a length, literal pair index or component request while still validating all input rows. Reusing a private list also required checking ownership and the identities of its pairs.

| Independent consumer | Job | Process | Recorded work |
|---|---:|---:|---|
| Length | 4.952× | 1.290× | 449 projected calls, no materialized pairs |
| Component | 10.878× | 1.751× | 450 projected calls, no materialized pairs |
| Indexed pair | 5.135× | 1.300× | 450 pairs materialized |
| Repeated private result | 5.853× | 1.597× | 449 reuses, 1,791,510 pair checks |
| Changing result | 2.002× | 1.164× | 920,899 pairs in verified prefixes |
| Escaping list | 1.196× | 1.095× | All 1,795,500 pairs materialized |

The escape control retained full construction. Its timing cannot be credited to projection. The length and changing cases each recorded 449 of 450 whole calls plus 56 region hits. Region hits receive no whole-call credit.

On the pinned `nbody_pairs` script, 18 samples per side put median job time at 39.128 → 6.008 ms (6.51×) and process time at 73.37 → 41.17 ms. The optimization covered one-argument pair producers, and repeated calls still checked a linear number of pairs.

Evidence in `.cache/demand/{results.log,quick.jsonl,quick.py,verified.log}`.

## Reusing checked inputs

The `deps` build compared saved inputs with current data before reusing a private pair result, a completed scalar reduction or one read-only packed argument. Each packed argument retained its own conversion requirements. A failed pair snapshot could fall back to checking pairs individually.

Against `demand`, the separate 18-sample `nbody_pairs` comparison measured 5.682 → 2.515 ms per job (2.26×) and 35.84 → 33.55 ms per process. The repeated private consumer gained 1.610× per job and 1.080× per process.

| Independent case | Job | Process |
|---|---:|---:|
| Stable windows | 24.911× | 1.843× |
| Sparse window changes | 8.257× | 1.755× |
| Frequent window changes | 1.021× | 1.058× |
| Nested rows | 4.544× | 1.218× |
| Integer / float zipped reductions | 2.690× / 2.709× | 1.066× / 1.061× |
| Integer / float packed inputs | 1.259× / 1.152× | 1.074× / 1.008× |
| One-column packed write | 1.099× | 1.029× |

Repeated invalidation could cost more than recomputing. A 24-pair retry measured 0.928× jobs and 0.996× processes on `deps_zip_write`, 0.981× and 0.995× on `demand_changing`, and 1.120× and 1.051× on `deps_pack_write`. The write cases exercised different paths.

Evidence in `.cache/deps/{results.log,retry.log,quick.jsonl,focus.log,verified.log}`. The focused suite recorded 178 passes.

## Optional list write tracking

The same `epochs` release ran with list generations disabled and enabled. On Windows an unchanged nonzero generation can validate a span with the expected length and pinned immutable leaves. Writes, reused allocations and untracked storage require structural checks.

The integer and float zipped products measured 1.447× and 1.267× per job, but only 1.017× and 1.014× per process. Wide shared rows measured 1.376× and 0.998× respectively, with 7,230,873 slots covered by generation checks. Stable windows measured 0.949× and 1.004×. The allocation probe ranged from 0.999× to 1.021× on six ordinary cases and measured 2.105× on the separate pool-overflow case. Small-list and end-to-end results gave little reason to enable tracking by default.

Evidence in `.cache/epochs/{timed.json,timed.log,alloc.py,alloc.log,parity-final.log}`.

## Incremental recomputation

The `delta` release ran against the compatible `epochs` build. The engine checked shape and noneditable dependencies, then reconverted changed slots or recomputed affected integer terms. Dense changes could exceed the repair budget. Floating-point reductions retained their evaluation order.

| Case | Job | Process |
|---|---:|---:|
| Sparse windows | 2.978× | 1.060× |
| Changing windows | 8.115× | 1.765× |
| Zipped write | 2.396× | 1.072× |
| Packed write | 1.080× | 0.999× |
| Overlapping edits | 3.310× | 1.031× |
| Dense edit control | 1.196× | 1.020× |
| Float edit control | 1.024× | 0.994× |

Changing windows recorded 93 repairs and 93 recomputed terms. Overlapping edits recorded 192 repairs, 576 changed slots and 384 recomputed terms. The dense and floating controls recorded no repairs. The fixed 159 scripts also had no repair coverage.

Evidence in `.cache/delta/{final.log,focused.log,watch.log,parity.log}`. The `.cache/rc` directory contains generated runtime artifacts, verdicts, self-tests and startup samples. Its saved values do not establish a paired comparison for this change.

## Dirty-page validation

The isolated `ranges/timed.json` comparison enabled list generations on both sides and switched dirty-page tracking on only for the candidate. A valid history for the same allocation let the runtime combine written-page masks and compare live slots on those pages. Missing generations or failed queries required a full check.

| Write pattern | Slots checked on dirty pages | Slots skipped | Job | Process |
|---|---:|---:|---:|---:|
| Clustered | 131,531 | 3,723,726 | 1.785× | 1.044× |
| Scattered | 784,478 | 3,070,779 | 1.427× | 1.036× |

Both cases made 257 repairs and recomputed 1,542 terms. Dense edits measured 1.002× jobs and 0.985× processes. The separate `baseline.log` comparison against disabled tracking gave 1.883× and 1.277× jobs on clustered and scattered writes. Those ratios include generation checks too. This remains opt-in and none of the 159 fixed scripts needed page checks.

Evidence in `.cache/ranges/{timed.log,timed.json,baseline.log,baseline.json,parity.log}`.

## December 17 helper calls

The `calls` build checked the accumulator loop, positional forwarding, current functions, observer state and builtin identities before folding a scalar helper's view into its caller. A body change invalidated cached dependencies. Observable effects and unsupported bindings stayed in Python.

| Case against compatible `ranges` | Job | Process | Folded calls | Reused helper calls |
|---|---:|---:|---:|---:|
| Global helper | 29.748× | 1.615× | 14,400 | 13,806 |
| Passed helper | 30.027× | 1.604× | 14,400 | 13,806 |
| Dense rewrite | 8.288× | 1.536× | 14,400 | 0 |
| Forwarded helper | 21.113× | 1.978× | 97,200 | 88,305 |

All four improved process time in 12 of 12 pairs. The dense case still folded calls when reuse failed. The inline control measured 1.016× jobs and 1.002× processes.

Evidence in `.cache/calls/{timed.log,watch.log,parity.log}`.

## Named slices and window indexing

The `named-calls` build recognized a private temporary holding a parameter slice and shared its view among scalar uses. Against `calls`, the named and named-linear cases measured 29.847× and 21.951× jobs, 1.497× and 1.997× processes. With window indexing included against the same baseline, they went from zero native hits to 120/120 and 90/90 completed calls. The combined ratios were 23.898× and 77.437× jobs, 1.531× and 1.903× processes.

A separate comparison against `named-calls` isolated the next step. Stable normalized bounds narrowed repairs for ordered starts in either direction. Linear expressions could update a changed sum while retaining the length under equal shapes.

| Case | Windows checked over 87 repairs | Job | Process |
|---|---:|---:|---:|
| Forward | 6,670 | 3.906× | 1.006× |
| Reverse | 6,670 | 3.140× | 1.124× |
| Linear | 6,670 | 4.070× | 1.036× |
| Named linear | 6,670 | 4.199× | 1.027× |
| Unordered control | 93,960 | 1.404× | 1.023× |

The unordered case still checked every candidate window. The combined run flagged a possible 3.63 ms process regression for `call_global`. The 24-pair control rerun measured 0.991× for that process and 0.980–1.003× across the four controls. A differential check compared 12,000 outcomes with 11,490 whole hits and 7,138 repairs. The fixed-suite parity log recorded no differences from the prior build and whole calls on all 159 scripts.

Evidence in `.cache/named-calls/timed.log` and `.cache/window-index/{timed.log,isolate.log,control.log,differential.py,differential.log,parity.log}`.

## Unordered window repairs

The December 17 comparison in `.cache/unordered/timed.json` used the previous `.cache/window-index` release. Each ratio divides the previous median by the new median. Job timings cover session work. Process timings include startup and exit.

After repeated sparse edits to a stable input, the engine sorts private copies of normalized window bounds. Prefix maxima allow irregular upper endpoints. Each qualifying contribution still counts, including duplicates. The permuted helper checked 8,700 candidate windows instead of 93,960 and updated 5,655 contributions. These counters describe algorithmic work, not hardware instructions.

| Sparse case | Job ratio | Process ratio |
|---|---:|---:|
| Inline | 3.495x | 1.032x |
| Duplicate windows | 3.961x | 1.072x |
| Extrema | 2.331x | 1.030x |
| Ragged endpoints | 1.538x | 1.027x |
| Multiple edits | 5.141x | 1.047x |
| Permuted helper | 2.575x | 1.010x |

Each sparse case won all 12 paired job comparisons. None of the short, dense, broad, changing-index, forward or reverse controls sorted. Their job ratios ranged from 0.944x to 1.155x. No fixed script used unordered indexing.

The differential and shape checks matched Python on 22,500 calls. The debug run passed 1,707 tests and skipped seven optional tests. The final write-tracking run passed 221, including the seven and a later callback-order check. Parity against the preceding build covered 159 fixtures and 168 function records. The 38 promotions in the report use an older pinned reference.

## Single-pass dependency validation

The release in `.cache/scan` followed the initial `.cache/validation` checks. The runtime compares groups of 16 object identities when the CPU and OS support AVX2. The same equality masks identify edits in order, including nested rows and dirty pages. Exact guards stop at a mismatch. Partial groups and unsupported hosts retain scalar checks. The edit cap still applies. The counter `dependency_vector_slots` covers full groups compared with pinned snapshots. Unwatched validation still scales with the span length.

Six process pairs per warm-call case gave a 1.82x geometric mean on the default runtime, with 51 of 51 cases improving. Optional write tracking measured 1.19x with 43 improvements. Twelve pairs per case gave the following broader results against the unordered-window build.

| Evidence in `.cache/scan` | Cases | Job ratio | Process ratio |
|---|---:|---:|---:|
| Release bundles, `timed.json` | 16 dependency cases | 1.235x | 0.985x |
| Matched bundles, `matched.json` | 16 dependency cases | 1.223x | 1.006x |
| Matched bundles, `matched.json` | 4 fixed scripts reaching vector checks | 1.018x | 1.005x |

The matched copies differed only in the extension and stamp. Clustered and scattered writes measured 1.790x and 1.635x on jobs. Stable windows and dense edits measured 0.971x and 0.985x. Only `changing_vectors`, `mixed_vectors`, `nbody_pairs` and `spectral` reached the vector path in the fixed suite. The process results do not establish a consistent gain.

The debug run passed 1,726 tests with seven optional skips. Write tracking passed 239 including those seven. Forcing scalar dispatch in an isolated copy passed 232. A further 20,000 differential calls matched Python. Parity covered all 159 source and output hashes, 168 function records and 114 focused checks against `.cache/unordered`.

## Shared validation and field writes

Shared validation requires both the same previous alias group and the same live sequence during a callback-free batch. The engine replays edits at every logical offset and discards the batch on invalidation. Equivalent read-only conversions can borrow one packed buffer for the current call. Live addresses do not establish identity across calls.

Warm calls measured 1.82x across 39 shared cases and 0.957x across 15 distinct controls. A separate-input prefilter in `.cache/share2` was discarded. Four of the 20 dependency cases shared validation. None of the 159 fixed scripts did. The 10-pair comparison in `.cache/share/matched.json` showed how much of the warm-call advantage survived at job and process scope.

| Input arrangement | Job ratio | Process ratio |
|---|---:|---:|
| Shared rows | 1.363x | 1.024x |
| Shared columns | 1.136x | 0.986x |
| Separate columns | 0.996x | 1.001x |
| Columns rejoining | 1.156x | 0.995x |
| Repeated rows | 1.919x | 1.026x |

The reproducer in `.cache/share/records/session.py` also exposed incorrect writes to borrowed records. Packed updates now require fresh direct floating-point arithmetic. Per-row markers identify stores that executed. The runtime guards inline destinations and stages boxed replacements before commit while holding the GIL. Copies, type changes and older plans without markers are declined. The two field-update probes at 4, 16, 48 and 64 records measured 0.83–1.17x against plain calls in `.cache/compose/objects.log`. This change addresses correctness.

## Checking mutable data dependencies

The stress driver exercised dot products, nested rows, selection, paired inputs and windows. Each ran 4,320 comparisons with Python, for 21,600 per run. It varied aliases, edited rows, changed lengths and introduced incompatible values including large integers and `None`. The default and write-tracking logs under `.cache/share` and the integrated `.cache/compose/stress.log` agree. These repeated runs reuse the same cases.

The integrated build matched `.cache/scan` on 159 source and output hashes, 168 function records and 114 focused checks. Its debug run passed 1,065 with seven optional skips and write tracking passed 279 including all seven. The affected stock checks passed after isolating the stock build, adding the benchmark path and moving temporary build files to D. See `.cache/share/stock-affected.log`.

The time-weighted audit in `.cache/compose/priorities.json` covered 159 unique programs and 314 sites. Two pairs of fresh native and plain session jobs per program informed prioritization. Keep uncovered work separate from sites under native callers, where a missing standalone hit can reflect work already completed by the caller. The independent `graphlib.TopologicalSorter` experiment recorded no native completions either through an import or with the same source visible directly.

## Library and method calls

The `.cache/boundary/final` native session followed observed calls into modules selected with repeated `--library-package` options. It reused script planners, tracked code weakly and released bindings at job end. No site or import hook changed. A site disabled after many calls could miss a later target switch.

The session measurements used three jobs per process and the last two for warm timing. Package rows compare selection off and on in the same build. Script and method rows compare with `.cache/compose/final`. See `.cache/boundary/final-times.json` and `api-times.json`.

| Case | Warm job ratio | Process ratio |
|---|---:|---:|
| SymPy and FontTools public APIs | 1.099x | 1.058x |
| Imported reduction | 6.346x | 2.835x |
| Script reduction | 5.833x | 2.510x |
| Linked queue getter | 2.993x | 1.703x |
| Effectful callback | 1.014x | 1.021x |
| Slots | 0.981x | 0.945x |
| Graphlib | 0.990x | 0.985x |

The public APIs reached 2,650 whole library calls per job. Their two internal helpers share a gather loop. Graphlib still recorded zero. Receiver updates share layout guards with packing. Simple getters share a decoder with field transfers, while retained action callbacks still execute. Existing slot support showed a small loss.

The release matched 159 source and output hashes, 168 function records and 114 focused checks. Debug passed 1,140 tests with seven optional skips. Write tracking passed 345 including the seven.

## Direct library planning

The `.cache/directlibs/release` native session prepares functions and eligible script callers at successful imports and simple definitions. Static planning follows transitive references, candidate methods and generator expressions. Explicit package selection can narrow entry discovery or enable a dynamic package. Unresolved bindings retain runtime discovery. Separate script and library budgets protect script coverage. A shared budget had lost 27,000 script hits in `widgets`.

Numeric helpers can cross namespaces under guards on the defining module, code, defaults and numeric globals. Strict integer and float variants avoid assuming one input layout before the first call. The runtime checks bindings at installation and invocation, respects monitoring and holds the GIL. This stage did not persistently rewrite libraries.

The previous native build used runtime discovery. The direct release measurements used six trials per configuration with three jobs per process. Warm milliseconds are medians of the mean of jobs two and three. See `.cache/directlibs/release-medians.json` and `repeated-medians.json`.

| Case | Previous warm ms | Direct warm ms | Warm ratio |
|---|---:|---:|---:|
| Two-module arithmetic | 80.991 | 3.318 | 24.41x |
| Changing dispatch | 68.722 | 39.395 | 1.74x |
| One generator reduction | 1.206 | 1.241 | 0.97x |
| 160 generator reductions | 83.046 | 4.454 | 18.65x |
| Public APIs | 237.036 | 241.452 | 0.98x |
| Graphlib | 172.025 | 177.321 | 0.97x |

Changing dispatch went from 260 to 520 whole library calls. All 2,650 public API helper calls were prepared directly without improving warm time over discovery. Small jobs could lose to setup. Graphlib had zero hits again. An inlined helper may contribute to the caller without a separate library hit.

Release parity matched 159 outputs and 168 tracked function records against the boundary build. All 114 focused checks passed. Debug passed 1,152 with seven optional skips and write tracking passed 345 including the seven.

## Persistent compilation across applications

The compiler shares eligible native plans across applications through the stencil and training caches. An executable digest describes the instructions, constants, nested bodies, private frame slot kinds and exception table. Source paths and line numbers can change. The shared cache records binding requirements, then resolves helpers, default values, globals and numeric types against the receiving process. An early experiment reused a scalar plan with SIMD enabled. The SIMD choice now participates in the key.

The Windows store protects grouped records with DPAPI. Paths for separate functions can share a file through hard links while remaining independently replaceable. A function can retain four dependency versions. Setting `RECOMPYLER_STENCIL_CACHE=0` disables the implicit shared store. Indexed C paths retain priority. Unsupported or missing entries can compile normally.

### Two application directories

`.cache/persist/measure.py` used eight fresh caches per case. It ran the source in A, then a second copy in B with shifted lines. It alternated whether a separate disabled-cache control came before or after the pair. Each launch ran three jobs and the harness required identical output. Times are in milliseconds. Later jobs use the median of each process's mean for its last two jobs. The final columns show first-job counters for the first sample. Saved records, restored installations and calls completing through a restored entry are distinct.

| Case | Cache | Compile | First | Later | Process | Saved | Reused | Cache hits | Native hits |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| clients | off | 3.873 | 8.736 | 4.554 | 89.163 | 0 | 0 | 0 | 1 |
| clients | cold | 5.042 | 15.236 | 4.228 | 97.553 | 1 | 0 | 0 | 1 |
| clients | warm | 3.659 | 10.206 | 5.623 | 93.224 | 0 | 1 | 1 | 1 |
| sum_expression | off | 4.728 | 7.035 | 1.385 | 83.534 | 0 | 0 | 0 | 1 |
| sum_expression | cold | 5.694 | 11.932 | 1.335 | 86.858 | 1 | 0 | 0 | 1 |
| sum_expression | warm | 4.150 | 7.057 | 1.136 | 81.625 | 0 | 1 | 1 | 1 |
| repeated | off | 5.497 | 13.911 | 7.507 | 109.184 | 0 | 0 | 0 | 160 |
| repeated | cold | 4.733 | 14.986 | 7.046 | 104.103 | 1 | 0 | 0 | 160 |
| repeated | warm | 3.497 | 10.660 | 6.903 | 101.989 | 0 | 1 | 160 | 160 |
| phases | off | 0.233 | 68.126 | 64.424 | 287.120 | 0 | 0 | 0 | 520 |
| phases | cold | 0.210 | 62.709 | 65.844 | 267.787 | 0 | 0 | 0 | 520 |
| phases | warm | 0.163 | 62.653 | 61.091 | 263.858 | 0 | 0 | 0 | 520 |
| many | off | 14.548 | 17.715 | 10.517 | 110.292 | 0 | 0 | 0 | 12 |
| many | cold | 16.693 | 27.877 | 0.973 | 99.781 | 12 | 0 | 0 | 12 |
| many | warm | 11.843 | 13.533 | 1.265 | 88.792 | 0 | 12 | 12 | 12 |

The twelve independent callers in the many case restored in B. Changing caller 7 from an addition of 7 to an addition of 700 reused eleven and wrote one new entry. Its output matched three calls to the bundled Python reference. See `.cache/persist/one-edit.json`. Saving a cold plan can cost more than the saved computation on small jobs.

### Trained objects and type changes

The first training cache required matching native keys, observations and types. Entries with unhandled globals or call targets took the regular compilation path. Five fresh workers in `.cache/persist/worker.log` produced the following results.

| Application | Reused | Compiled |
|---|---:|---:|
| First | 0 | 2 |
| Move | 2 | 0 |
| Edit one function | 1 | 1 |
| Switch to floats | 0 | 2 |
| Restore original input | 2 | 0 |

The portable run under `.cache/persist/release` passed 1,158 debug tests with seven optional skips, 345 on the tracking build including the seven, and 33 CLI checks. The 159 outputs and 168 native records matched the direct library build. All 114 focused checks passed.

## Transitive LLVM reuse

The next worker followed global references, call targets, method targets and helper feedback from the observed root. It retained alias relationships and handled cycles. Opaque globals remained live frame reads. Unsupported class shapes, unresolvable callees and foreign scopes still required compilation. The worker passed checked records into publication. Stencils and LLVM objects shared the protected storage implementation with separate keys.

The six-entry experiment covered a chain of calls, an indirect call, a changing global, a method, a string builtin and an independent control. It ran the original source, moved it, edited the common leaf and rolled back. The change affected the chain and the indirect caller. Worker time excludes process creation. Installation was measured separately.

Source `.cache/transitive/final-worker.json`. Each configuration has 6 runs. Entries show medians in ms. Hits count profile restores in the newer worker. The earlier build may expose fewer counters.

| Stage | Worker before / after | Process before / after | Install before / after | New hits | New writes |
|---|---:|---:|---:|---:|---:|
| Empty | 327.81 / 367.40 | 517.37 / 596.82 | 4.14 / 4.11 | 0.0 | 6.0 |
| Move | 297.39 / 45.47 | 505.93 / 252.69 | 4.30 / 3.63 | 6.0 | 0.0 |
| Edit helper | 299.21 / 175.24 | 512.20 / 374.98 | 4.05 / 4.04 | 4.0 | 2.0 |
| Rollback | 299.90 / 40.69 | 504.44 / 251.07 | 4.09 / 4.33 | 6.0 | 0.0 |

Foreground session results from `.cache/transitive/stencils.json`. Each case used 10 pairs. All times are medians in ms.

| Case | First job before / after | Compile before / after | Later jobs before / after | Process before / after |
|---|---:|---:|---:|---:|
| single | 4.155 / 3.961 | 0.077 / 0.072 | 0.706 / 0.681 | 59.131 / 58.266 |
| many | 7.975 / 8.300 | 0.368 / 0.376 | 0.620 / 0.620 | 67.599 / 64.001 |

Moving the source reused six entries. The helper edit rebuilt two, and rollback restored all six. The empty-cache worker took about 12% longer. Sharing the numeric binding checks did not give a consistent foreground gain. The `.cache/transitive/final` checks passed 1,160 debug tests with seven skips, 345 write-tracking tests and 33 CLI tests, with all 159 outputs, 168 native records and 114 focused checks preserved.

## Cold compilation and executable pages

Training now requests relocatable objects directly. LLVM still validates and optimizes the module. Offline compilation can skip MCJIT linking. Live code retains an execution engine. Both paths defer list adoption and restoration helpers until lowering needs them.

Source `.cache/coldentry/final-worker.json`. Each configuration has 6 runs. Entries show medians in ms. Hits count profile restores in the newer worker. The earlier build may expose fewer counters.

| Stage | Worker before / after | Process before / after | Install before / after | New hits | New writes |
|---|---:|---:|---:|---:|---:|
| Empty | 473.98 / 373.05 | 766.77 / 649.99 | 5.73 / 4.59 | 0.0 | 6.0 |
| Move | 60.55 / 47.69 | 327.48 / 302.21 | 4.25 / 4.64 | 6.0 | 0.0 |
| Edit helper | 196.86 / 148.78 | 475.66 / 391.75 | 5.27 / 4.69 | 4.0 | 2.0 |
| Rollback | 49.75 / 46.31 | 288.24 / 265.80 | 5.50 / 5.21 | 6.0 | 0.0 |

### Released stencil pages

Eligible Windows builds under the GIL can retain up to 64 idle pages of 4 KiB each. Each installation validates its stencil and relocations and compares the final length and bytes before claiming a released page. One live handle owns the page. The pool retains no Python bindings. `adapter.stencil_page_stats()` exposes reuse. These medians in microseconds cover installation and close per handle. Source `.cache/coldentry/page-times.json`.

| Simultaneous handles | Before | After |
|---|---:|---:|
| 1 | 10.723 | 5.267 |
| 24 | 10.850 | 4.860 |
| 96 | 10.287 | 7.009 |

Foreground session results from `.cache/coldentry/stencils-40.json`. Each case used 40 pairs. All times are medians in ms.

| Case | First job before / after | Compile before / after | Later jobs before / after | Process before / after |
|---|---:|---:|---:|---:|
| single | 3.798 / 3.965 | 0.068 / 0.056 | 0.647 / 0.633 | 55.579 / 54.979 |
| many | 7.623 / 8.055 | 0.357 / 0.343 | 0.579 / 0.534 | 59.357 / 61.099 |

The page test isolated installation. The broader experiment showed higher first-job medians and lower warm medians, with mixed process results. The release under `.cache/coldentry/final` passed 1,162 debug tests with seven skips after isolating a cold discovery test from prior cache contents, 345 tracking tests, 33 CLI tests, 108 tier tests and 20 IR tests. Output, native work and the 114 focused checks matched.

## LLVM reuse across package names

Offline training can reuse the result of an exact LLVM input when the serialized module, compiler identity, CPU, target features and optimization level match. Module-local relocation labels use relative names. Each receiving owner reconstructs descriptors and verifies aliasing and code identity. A profile miss can therefore still avoid backend emission. The worker records separate profile, local LLVM and shared LLVM hits.

### Renamed packages

Source `.cache/pipeline/release-packages.json`. Each configuration has 8 runs. Entries show medians in ms. Hits count profile restores in the newer worker. The earlier build may expose fewer counters.

| Stage | Worker before / after | Process before / after | Install before / after | New hits | New writes |
|---|---:|---:|---:|---:|---:|
| Empty | 262.72 / 241.59 | 462.11 / 441.00 | 4.34 / 4.35 | 0.0 | 6.0 |
| Move | 263.64 / 79.74 | 479.66 / 285.94 | 4.18 / 4.18 | 0.0 | 6.0 |
| Edit helper | 263.94 / 139.76 | 462.62 / 351.64 | 4.19 / 4.05 | 0.0 | 6.0 |
| Rollback | 249.80 / 74.84 | 445.44 / 280.28 | 4.38 / 4.11 | 0.0 | 6.0 |

The move avoided all six emissions. The changed helper required two. Rollback reused six. The worker still needed to lower the moved functions before it could compare the LLVM inputs.

### Stable module name

Source `.cache/pipeline/release-worker.json`. Each configuration has 8 runs. Entries show medians in ms. Hits count profile restores in the newer worker. The earlier build may expose fewer counters.

| Stage | Worker before / after | Process before / after | Install before / after | New hits | New writes |
|---|---:|---:|---:|---:|---:|
| Empty | 274.19 / 261.72 | 482.74 / 480.47 | 3.88 / 4.10 | 0.0 | 6.0 |
| Move | 43.08 / 38.55 | 238.24 / 248.92 | 3.76 / 3.38 | 6.0 | 0.0 |
| Edit helper | 135.93 / 125.35 | 331.35 / 337.60 | 4.54 / 4.09 | 4.0 | 2.0 |
| Rollback | 36.98 / 34.94 | 245.88 / 240.17 | 4.03 / 3.88 | 6.0 | 0.0 |

### Foreground protected reads

The protected reader consumes up to 32 KiB per chunk and still limits an entry to 1 MiB. Staged writes are available before publication. Readers validate the requested path and key even when grouped records share a file.

Foreground session results from `.cache/pipeline/release-stencils.json`. Each case used 40 pairs. All times are medians in ms.

| Case | First job before / after | Compile before / after | Later jobs before / after | Process before / after |
|---|---:|---:|---:|---:|
| single | 3.737 / 3.758 | 0.050 / 0.053 | 0.594 / 0.617 | 52.286 / 52.407 |
| many | 6.998 / 5.306 | 0.284 / 0.277 | 0.453 / 0.449 | 53.655 / 51.618 |

The timing build preceded the damaged-pack repair. A missing or changed input now triggers fresh feedback for previously trained modules even if a foreground stencil remains valid. The packaged Python isolated checks exercised both naming schemes and archive CRCs. The verified build passed 1,185 debug tests with seven skips, 316 tracking tests including those seven, 91 CLI tests and 108 tier tests. Its 159 outputs, 168 native records and 114 checks matched the preceding release.

## Shared object storage and portable lowering

The next comparison used `.cache/pipeline/portable` as the baseline and `.cache/objectpool/portable` as the candidate. Ordinary root renames can share a lowering digest. Special names, recursive references and nested identities retain their distinctions. The trainer requires a live module whose dictionary owns the function. It represents local references relative to the owner, then resolves them in the receiving package. Binding checks still use executable identities. Each entry must satisfy the symbol, alias, descriptor, code and offset checks.

The v2 store separates ordered profile metadata (`.rpo`), exact LLVM input references (`.rpk`) and relocatable objects (`.rpi`). The object key is the SHA-256 of its bytes. Readers verify the protected record, per-key identity and object digest. Publication stages objects before indexes. A bad reference can miss and rebuild. The image builder shares preparation for matching object and symbol sets and reuses identical serialized images within a module. Applications still have independent mappings and dispatch state.

### Renamed roots and packages

Source `.cache/objectpool/portable-packages.json`. Each configuration has 10 runs. Entries show medians in ms. Hits count profile restores in the newer worker. The earlier build may expose fewer counters.

| Stage | Worker before / after | Process before / after | Install before / after | New hits | New writes |
|---|---:|---:|---:|---:|---:|
| Empty | 220.67 / 223.76 | 362.23 / 369.82 | 4.02 / 4.15 | 0.0 | 6.0 |
| Move | 63.11 / 28.93 | 205.09 / 165.99 | 3.26 / 3.05 | 6.0 | 0.0 |
| Edit helper | 123.47 / 102.63 | 270.20 / 239.94 | 3.93 / 4.04 | 4.0 | 2.0 |
| Rollback | 61.58 / 23.66 | 202.25 / 161.12 | 3.66 / 3.48 | 6.0 | 0.0 |

### Stable module control

Source `.cache/objectpool/portable-worker.json`. Each configuration has 10 runs. Entries show medians in ms. Hits count profile restores in the newer worker. The earlier build may expose fewer counters.

| Stage | Worker before / after | Process before / after | Install before / after | New hits | New writes |
|---|---:|---:|---:|---:|---:|
| Empty | 222.31 / 224.27 | 368.15 / 376.38 | 4.18 / 4.28 | 0.0 | 6.0 |
| Move | 27.80 / 29.48 | 165.46 / 168.54 | 3.27 / 3.31 | 6.0 | 0.0 |
| Edit helper | 104.29 / 103.91 | 249.23 / 241.72 | 4.17 / 3.95 | 4.0 | 2.0 |
| Rollback | 24.72 / 23.52 | 167.69 / 158.02 | 3.63 / 3.49 | 6.0 | 0.0 |

In both cases the candidate lowered and emitted six, zero, two and zero objects in sequence. The stable-name move cost an extra 1.68 ms in the worker. The empty-cache path also had overhead.

### Storage after four applications

The harness added logical file sizes once per file identity so shared hard links counted once. These sizes exclude filesystem allocation, directory overhead and unrelated cache generations. The combined column includes the shared store and four independent application packs.

| Scenario | Shared bytes before / after | Module pack bytes before / after | Combined reduction |
|---|---:|---:|---:|
| Different package names | 184,356 / 50,772 | 135,136 / 135,112 | 41.8% |
| Stable module name | 91,480 / 50,772 | 135,304 / 135,184 | 18.0% |

The shared payload reduction was 72.5% across package names and 44.5% with stable names. The new store held eight objects, eight LLVM input references and eight profiles in six protected groups. More paths can increase directory overhead. In the stable case the old store had 16 paths across four groups. In the renamed case it had 32 paths across six groups. Old cache directories were left in place.

The [integration test](../tests/test_typed_run_cli.py) runs four applications with different package and function names. In the portable run each warm launch reported 4,000 hits on its own imported module. The changed constant created a new set of three records. The rename and rollback left existing shared files untouched. Cold launches of these short scripts reported zero accelerated calls and took 1.8-2.0 ms inside the runner. Warm launches took 8.0-9.5 ms. This is a reuse and correctness test, with a warm startup cost that exceeds the saved work on this tiny workload. See `realapps.py` and `real.log`.

The debug allocator selection passed 1,188 tests and 20 subtests, with one existing warning and seven optional skips. The dirty-page runtime passed 317 tests including those seven. All 108 typed tier tests passed. The initial 91 CLI tests and the new package integration test passed in separate runs. The full portable archive passed module isolation, all eight worker stages and CRC verification of 1,663 entries. The audit preserved all 159 script outputs and 168 native function records and passed 114 focused checks. Evidence is in `vsuite.log`, `watch.log`, `tier.log`, `cli.log`, `realtest.log`, `isolated.log` and `audit.log` under `.cache/objectpool`.

## Warm publication and startup

On December 17 the Windows portable build in `.cache/warmfront/final` was compared with `.cache/objectpool/portable`. All times below are medians in milliseconds unless otherwise indicated. The first warm process opens the newly published generation. A repeat process starts independently after that generation has been read.

### Shared profile reads

Four processes per build each measured twelve warm publications per configuration in alternating ABBA and BAAB order on one logical CPU. The table uses the median of process medians. The harness counted reads of both protected record types, checked every trained hit and ran the resulting native functions. In these cases each distinct profile produced one distinct object.

| Functions | Profiles | Reads per file type before / after | Previous ms | Current ms |
|---:|---:|---:|---:|---:|
| 1 | 1 | 1 / 1 | 2.23 | 2.26 |
| 8 | 8 | 8 / 8 | 7.20 | 7.27 |
| 24 | 1 | 24 / 1 | 9.82 | 5.05 |
| 96 | 8 | 96 / 8 | 46.74 | 17.45 |

For 96 functions sharing eight profiles the worker spent 62.7% less time publishing the module. With unique profiles the small changes were unfavorable and close to noise. The [read reuse test](../tests/test_training_read_reuse.py) also covers distinct profiles sharing one object. Truncating a profile between module publications needed one shared LLVM lookup. Truncating the object needed one emission. Each recovered to 16 trained hits out of 16 on the next run. See `index/same.py`, `index/damage.py` and `index/final.log` under `.cache/warmfront`.

### Warm binding

The loader reuses the validated main pack for future definitions, subject to live function checks. For exact-string dictionaries the fork can establish key safety from the current dictionary table kind. General tables still undergo a scan to prevent user comparisons. In 17 fresh-process samples on the intermediate build the extra main pack read fell from 39.3 microseconds to zero. Median main delivery fell from 370.6 to 327.8 microseconds. Library-only delivery was close at 335.5 and 326.8 microseconds.

With 2,069 module entries and 256 pending imports the median opening cost fell from 1,429 to 17 microseconds over 23 trials. This synthetic test excludes file I/O and application execution. See `bind/probe.py`, `bind/binders.py` and [the watcher tests](../tests/test_warm_snapshot.py).

### First launch after publication

The first read of a new manifest took several milliseconds even with an 800 ms delay. The worker now checks the staged bytes before publication. This adds a background read and prevents a damaged staged manifest from replacing the previous generation. The reader still checks stamps and validates native code. The launcher also embeds the cache and library planner, defers discovery and avoids setting up a recipe store when no layout needs restoration. A dependency edit reactivates discovery. See [the manifest tests](../tests/test_worker_manifest.py) and [the launcher test](../tests/test_warm_launch_imports.py).

Ten alternating pairs on fresh caches with one imported function and 4,000 calls measured **24.20 to 20.38 ms** for the first warm process. The runner measured 6.20 to 2.95 ms internally. Cold process time was 25.04 to 25.39 ms. Time from cold exit to publication was 238.72 to 207.66 ms including scheduling, compilation and polling. See `first.log`, `fresh.py` and `fresh.log`.

A second experiment used the four package and function renames from the storage test. Each build ran four complete sequences in ABBA and BAAB order, with a new cache per sequence. All outputs matched Python and every warm process reported 4,000 native hits. Only the changed constant produced new shared files after the initial publication. See `applications.py` and `applications.log`.

| Four-application sequence | Previous process | Current process | Previous runner | Current runner |
|---|---:|---:|---:|---:|
| Cold | 25.42 | 24.81 | 2.00 | 2.10 |
| First warm | 25.27 | 20.76 | 6.40 | 2.95 |
| Repeat warm | 19.44 | 18.82 | 2.10 | 2.25 |

### Repeated launch cost

The following measurements include process startup and shutdown with statistics disabled. The harness alternated launch order for 24 measured rounds after two warmups on one logical CPU. The control invoked the earlier bundle's Python directly. Separate runs with statistics enabled checked the native call counts. See `compare.py`, `compare.log` and `launch-paired.json`.

| Workload | Bundled Python | Previous launcher | Current launcher |
|---|---:|---:|---:|
| Package, 4,000 calls | 19.97 | 20.51 | 20.35 |
| Main, 4,000 calls | 18.57 | 19.11 | 18.46 |
| Package, 400,000 calls | 49.57 | 46.42 | 45.62 |
| Main, 400,000 calls | 47.29 | 44.62 | 43.56 |
| Package, 24 functions with 4,000 calls each | 26.03 | 26.84 | 26.23 |

The tiny imported workload still trailed Python by 0.38 ms. Treat sub-millisecond differences cautiously. Cache reuse had its clearest effect on publication and first access. These tests do not establish faster native arithmetic.

### Verification

The final release matched 159 script outputs, 168 native-function records from the previous release and 114 focused checks. The debug selection passed 1,197 tests and 20 subtests with seven optional skips and one existing deprecation warning. The write-tracking runtime passed 317 including the seven. The typed tier passed 108 and the CLI passed 93. These selections overlap. Both module naming schemes emitted six, zero, two and zero new objects through cold, move, edit and rollback. The isolated runtime loaded local LLVM and NumPy and checked all 1,663 archive entries. The checks and traces are under `.cache/warmfront/final-*.log` and `.cache/warmfront/final-parity`.

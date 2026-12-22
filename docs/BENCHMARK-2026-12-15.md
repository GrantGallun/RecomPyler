# RecomPyler performance across programs, December 15, 2026

Windows x64 on one machine, with stock CPython 3.14.4 as the output reference. The stock comparison uses `parity-c` with the native work from `complete-g` as its baseline. The original `flow-1215` comparison through `910ad208` used `shared-views-1215` as its previous build. Speedup ratios divide baseline time by RecomPyler time.

## All 159 scripts beat stock CPython on median process time

On the Windows x64 `parity-c` build, all 159 scripts finished faster at the median and won a majority of eight alternating pairs each. RecomPyler won 1,251 of 1,272 pairs. It won every pair on 144 scripts. The median per-script speedup was 1.705× and the geometric mean was 1.869×. The smallest lead was 1.039× on `meteor`. The two narrowest wins each went 5–3 and may change on another run.

| Script | Stock median (ms) | RecomPyler median (ms) | Speedup | Wins |
|---|---:|---:|---:|---:|
| meteor | 155.98 | 150.09 | 1.039× | 5/8 |
| mixed_three_items | 107.40 | 99.85 | 1.076× | 5/8 |
| tree | 128.08 | 116.42 | 1.100× | 6/8 |
| barnes_hut | 92.25 | 83.77 | 1.101× | 7/8 |
| widgets | 99.79 | 88.92 | 1.122× | 7/8 |
| pidigits | 127.88 | 105.86 | 1.208× | 8/8 |
| scimark_mc | 117.39 | 55.98 | 2.097× | 8/8 |

The comparison timed fresh processes running stock `python script.py` and `recompyler.exe session --native --stats --repeat 1 script.py`. It included startup, compilation, execution, diagnostics and shutdown, with CPython's JIT off, hash seed 0 and bytecode writes disabled on both sides. Each script used eight adjacent pairs in alternating order. The ratio divides the two medians without a tolerance band. This measures the installed stock distribution and the portable launcher on this machine. Differences in imports, site packages, OS caching and load can move the result.

The independent coverage run reproduced the `complete-g` source and stdout hashes, 121 whole-call cases, 38 region-only cases and all 91 work checks. All 168 covered function entries retained exactly the same whole-call, region and stream-step counts. Each timed native launch also had to match the expected totals for whole calls and regions. See [COVERAGE-SEARCH.md](COVERAGE-SEARCH.md) for the `--check-parity` command and [native-work-159.json](../tools/kernel_lab/native-work-159.json) for the pinned baseline.

Two changes contributed. The portable launcher embeds bytecode for session and compiler imports while keeping lazy loading and the existing custom-path and optimization exceptions. For large integer floor division, two leading numerator digits and the aligned divisor prefix can prove the quotient without allocating full-width division temporaries. Ambiguous prefixes, including exact multiples, use the CPython slot. In a separate 12-pair run `pidigits` won every pair with all 19,425 native completions. The arithmetic test covers 3,240 signed pairs plus division by zero. The patched interpreter passed 824 targeted tests, including an import check with the portable launcher.

### Same-runtime control

A second test compared the same portable launcher in `session --native` and `session --no-jit`. The two-pair screen of 159 scripts flagged five slower job medians. A separate 12-pair check of 12 scripts included all five. Each of the 12 still beat stock CPython end to end. The job timer excludes process startup and includes discovery, compilation, guards and fallback. These results explain why faster total launches alone do not establish that each native optimization pays for itself.

| Script | Native job (ms) | No-JIT job (ms) | Median setup (ms) | Native job losses |
|---|---:|---:|---:|---:|
| meteor | 91.137 | 87.555 | 5.20 | 9/12 |
| widgets | 32.544 | 31.364 | 2.83 | 8/12 |
| ref_fallback | 0.961 | 0.776 | 0.04 | 10/12 |
| ref_sparse | 2.534 | 2.521 | 0.03 | 6/12 |
| barnes_hut | 23.575 | 23.575 | 3.71 | 6/12 |
| mixed_three_items | 54.555 | 57.836 | 4.42 | 2/12 |
| pidigits | 60.130 | 88.370 | 2.17 | 0/12 |
| scimark_mc | 5.931 | 56.025 | 1.85 | 0/12 |

Only `meteor` and `ref_fallback` crossed the existing job slowdown threshold of at least 75% losses with a median paired penalty of at least 5% and 0.1 ms. In `meteor`, the 107 native calls cover only 439 steps in two setup transformations. The recursive search still runs in Python. In `ref_fallback`, 48 four-item sums leave little work to amortize discovery and entry. In `widgets` and `barnes_hut`, subtracting measured setup inside each pair put the median residual below zero by 0.96 and 3.58 ms respectively. That residual still includes the rest of the Python job.

The local run directory is `.cache/parity-1215`. It contains `stock-parity-159.csv` with raw timings, `validated.json` with the stock measurements and independent work checks, `c-paired.json` for the two-pair screen, and `c-repeat.json` for the 12-pair control.

## All 159 scripts reached native execution

On the Windows x64 `complete-g` build, **121 scripts completed at least one whole native call, 38 ran native regions only, and zero had no hits**. This is script reach. It gives no guarantee that an entire script, every Python opcode or every invocation ran natively. Python still handles unsupported branches, objects and exceptions.

The screen ran in four groups against the same 159 sources as `walk-b`. All source and stdout SHA-256 hashes matched. Every previously covered function retained at least its prior whole-call and region counts. The build passed 91 work checks (19 entry, 13 mixed, 17 reference, 25 consumer and 17 flow) and 821 targeted tests on the patched interpreter. The five new cases also recorded native hits on ordinary first and repeat launches. Timing data below came from separate runs.

| Unchanged driver | Verified work | Where Python still participates |
|---|---|---|
| barnes_hut | 44,011 whole force calculations out of 71,228 calls | Recursive descent, empty nodes, self interactions and unsupported guard paths |
| tree | 50,000 native split regions and 15,535 empty returns | The original constructor and traversal still execute in Python. Singleton regions eliminated another 34,466 empty calls. |
| decimal_pi | 10,000 loop regions, 185,000 iterations | Construction and first iteration. The native loop invokes the C Decimal operations under the current context. |
| ref_fallback | 48 complete sums, 192 input positions | The running sum promotes to arbitrary precision. Custom arithmetic falls back to the Python operator. |
| ref_sparse | 48 complete projections, 96 lookups | Each requested integer hit its first hash bucket. A collision or unsupported equality falls back to Python. |

The last two cases retained their inputs and historical labels. The expected count changed from zero to 48 for each. Separate regression tests exercise actual misses, custom arithmetic, key collisions, callback counts and exception behavior. The audit also fixes a scope estimate for recursive methods. Using the 960 outer force calls as the denominator for 44,011 nested completions would have incorrectly credited the entire subtree. It now uses all observed calls in that situation, with no credit for children.

### Fresh sessions

Each row uses 16 alternating pairs of `session --native` and `session --no-jit` on the same bundled runtime. Times are medians in milliseconds. The job includes setup. Process time includes startup. The two wins columns count pairs in which the native route was faster. A ratio of medians can differ from the direction of the paired majority.

| Driver | Plain job | Native job | Job wins | Setup | Plain process | Native process | Process wins |
|---|---:|---:|---:|---:|---:|---:|---:|
| decimal_pi | 100.71 | 89.46 | 13/16 | 0.035 | 138.32 | 124.84 | 15/16 |
| tree | 46.11 | 47.64 | 8/16 | 0.021 | 88.79 | 94.85 | 5/16 |
| barnes_hut | 23.97 | 25.70 | 5/16 | 4.733 | 63.49 | 66.85 | 4/16 |
| ref_fallback | 0.637 | 0.754 | 6/16 | 0.029 | 38.49 | 40.48 | 6/16 |
| ref_sparse | 1.763 | 1.954 | 3/16 | 0.026 | 39.40 | 43.39 | 9/16 |

### Installed paths

A separate diagnostic alternated 16 pairs on the patched interpreter with installation outside the timer. It verified the result after each run. Different amounts of work are intentional here. These numbers isolate the affected operations and are not fresh-session speedups.

| Timed workload | Plain ms | Native ms | Native wins |
|---|---:|---:|---:|
| Sum of 1,000 Decimal pi calculations at precision 19 | 12.12 | 11.00 | 16/16 |
| Build the 50,000-element tree, traversal outside the timer | 15.20 | 13.30 | 11/16 |
| Barnes-Hut, original eight advances and energy calculation | 20.20 | 18.04 | 11/16 |
| Integer sum, 10,000 calls | 1.74 | 1.42 | 16/16 |
| Sparse gather, 10,000 calls | 1.52 | 1.23 | 13/16 |

Decimal improved at both scales. Barnes-Hut saved a median paired 2.17 ms after subtracting measured setup, less than the setup itself. The two reference jobs make just 48 calls each, so the isolated savings amount to roughly one or two microseconds at that scale. The extra session cost is larger. Tree construction improved in isolation, while the original job also includes three full generator traversals. The next performance targets are first-use compiler setup, session monitoring on short scripts and generator traversal.

See [COVERAGE-SEARCH.md](COVERAGE-SEARCH.md) for rerun commands. The sections below describe earlier builds.

## Linked records and the Richards scheduler

The `walk-b` launcher reached **154/159 scripts (96.9%)** with native execution. There were 117 scripts with whole calls and 37 with regions only. Compared with `state-f`, only Richards gained native work. All 159 source and stdout hashes matched. There were no errors. All 86 work checks passed. The patched interpreter passed 811 targeted tests plus a separate two-launch regression test.

After the first Python iteration, the native region checked **106,603 predicates in 65,790 entries**. A true result follows a link. A false result returns to the original Python action. The check guards each receiver's type, method binding and code, instance shadowing, ordinary fields, boolean operands and optional global debug flag. A short-circuited operand stays unread. A last reference, pending event or unsupported object returns control to Python. The unchanged driver verified 9,297 holds and 23,246 queued packets.

| Timing in ms | Plain bundled Python | Previous build | New build | New wins vs plain |
|---|---:|---:|---:|---:|
| Session job including setup | 25.49 | 30.49 | 20.02 | 13/16 |
| Session process including startup | 60.25 | 75.37 | 57.90 | 9/16 |
| Ordinary launch after training | 55.82 | 63.29 | 50.57 | 16/18 |

Session medians come from alternating pairs. Ordinary launches used 18 rotating rounds and separate cache directories, checked stdout each time and excluded training. The session process result remains mixed. Ordinary launches won 17/18 against the previous build. In the first implementation, a three-millisecond planner probe visited a setup loop that wrote global object fields. Filtering that wrapper brought session setup to 0.052 ms. The ordinary launcher also exposed a separate problem. Inactive monitoring storage was blocking execution. Checking actual event subscriptions restored the native path while preserving callbacks.

### Next application drivers

The five cases without a completion are `barnes_hut`, `tree`, `decimal_pi`, `ref_fallback` and `ref_sparse`. The last two are deliberate fallback checks.

A diagnostic copy of Barnes-Hut counted 71,228 calls to `calculate_force`. The calls ended at 44,011 leaves, 3,428 distance approximations, 6,002 empty nodes and 220 self interactions. The other 17,567 calls recursed. In a separate 20-run probe, timing around the existing loops measured median force calculation and application of 20.65 ms out of 24.10 ms total. Tree construction took 2.06 ms and updating particle positions took 0.16 ms. Every run matched the original final energy in hexadecimal. These are phase timings, not potential speedups. A useful next target is a guarded numeric path for the nonrecursive force results, with the original Python traversal handling the other calls.

## Stateful calls inside loops

The `state-e` screen reached **153 of 159 scripts** with at least one native completion. There were 117 with whole calls, 36 with regions only and six without hits. All 159 source and stdout hashes matched the `stream-b` screen. Only `scimark_mc` and `deltablue` gained native completions. All 85 work checks passed. The final `state-f` build, which skips inactive layouts in the optional tuner, repeated the screen with identical output hashes and native work counts. All 805 targeted tests passed on the patched interpreter. The timings below are from `state-e`. These counts measure reach across scripts. A region can cover a small part of one script.

### Paired session measurements

Each row uses 16 alternating pairs of fresh processes running the same bundled interpreter with and without native entry. Times are medians in milliseconds. The job includes discovery and setup. The process also includes startup. The coverage screen ran separately.

| Driver | Plain job | Prior native job | New native job | Job wins vs plain | Plain process | New process | Process wins |
|---|---:|---:|---:|---:|---:|---:|---:|
| scimark_mc | 50.39 | 53.70 | 6.38 | 16/16 | 85.93 | 48.67 | 16/16 |
| deltablue | 10.82 | 14.78 | 7.81 | 16/16 | 45.97 | 45.96 | 10/16 |

SciMark constructs its random generator in Python. After one sample the stencil executes 119,999 iterations, each with two calls on the same receiver. It keeps the two indices in typed slots, updates a private copy of the double buffer and commits the result on success. Guard failures leave the original state for Python. Setup took 2.90 ms. On `state-f`, a separate check at 17, 19, 222, 1,701, 65,537 and 120,000 samples matched all six Python float results bit for bit over 187,490 native iterations. The earlier cache recorded many calls without eliminating the repeated Python dispatch in the sampling loop.

DeltaBlue executes the first action in Python. The new list region applies the next guarded field transfers in order and stops before an unsupported action. It moved 50,000 values in 500 regions, preserving references between records. Skipping discovery on wrappers and reserving a few late probes for short method loops brought measured setup to 0.08 ms. The job improved consistently. Full session launch was effectively tied.

### Ordinary launches and cache tuning

These are separate end-to-end results from 24 rotating rounds after training, using the bundled Python executable as the direct baseline. Each launch checked stdout. The layouts-only column restores the loop regions without loading the trained function pack. It is an explicit tuning candidate.

| Driver | Direct Python ms | Default run ms | Default wins | Layouts alone ms | Layouts wins vs Python | Runner passthrough ms |
|---|---:|---:|---:|---:|---:|---:|
| scimark_mc | 82.86 | 44.83 | 24/24 | n/a | n/a | n/a |
| deltablue | 45.90 | 48.21 | 11/24 | 44.51 | 15/24 | 48.24 |

DeltaBlue's default cache still lost on median. A diagnostic run recorded 18,610 hits, 545 deoptimizations, 28 retirements and 500 layout hits. Keeping only the layouts won 20/24 against the full cache and 20/24 against runner passthrough. This isolates the cost of the trained function pack as a whole. It does not assign that cost to a particular guard. A separate live `tune` invocation selected layouts for its final trial, then saw mixed results against passthrough and retained the previous route. Automatic launches do not replay scripts for calibration.

### Remaining work at state-f

The four uncovered application drivers are `richards`, `tree`, `barnes_hut` and `decimal_pi`. The other two cases, `ref_fallback` and `ref_sparse`, exercise fallback behavior. Keep all six in the denominator.

For Richards a local source experiment replaced the two task predicates with their bodies, separately and together. Each variant ran in its own fresh namespace per round on the bundled fork. All 96 runs returned true with 9,297 holds and 23,246 queued packets. In 24 rotating rounds, inlining the scheduling predicate saved a median paired 2.53 ms, the waiting predicate 1.63 ms and both 3.69 ms (22 wins). Those are diagnostic savings before compiler setup and runtime guards. The unchanged driver still had zero native completions at this point. The linked walk above implements the scheduling predicate.

## Original audit of the ten scripts with no native execution

The `stream-b` portable build reached **151/159 scripts** with a whole call or region. That includes 117 with whole calls and 34 with region-only execution. Eight had no completions. Compared with `methods-g`, two scripts gained regions and no existing function lost a completion. All 159 source and stdout hashes matched. All 83 work checks passed. This measures the reach of the compiler across this test set. It does not estimate what fraction of each script runs natively.

The `methods-g` build ran each of the ten cases in eight alternating pairs with `session --native` and `session --no-jit`. The table gives median paired job cost above the plain interpreter and median compiler setup in milliseconds. The two medians need not add up with the residual. Profiling and compiler replay ran in separate processes. A replay site is the first observed obstacle for that function. Removing it alone may leave other barriers.

| Script | Added ms | Setup ms | Cause and next useful work |
|---|---:|---:|---|
| mixed_custom | 9.54 | 3.17 | A subclass overrides multiplication five items from the end. The prior entry rejected the input and Python redid the numeric prefix. Fixed with partial execution below. |
| escaping_windows | 2.08 | 2.31 | The list stores slices and later mutates both a slice and the source. An internal view cannot replace those copies. Now materialized below. |
| scimark_mc | 2.92 | 2.48 | MonteCarlo declines at the Random constructor. Initialization also declines at the seed store. Leave construction in Python and target the sampling loop. The 240,000 nextDouble calls update two indices and a shared double array. |
| barnes_hut | 3.92 | 3.34 | calculate_force stops at total_mass and insert at boundary. The hot method then reads nested particle fields and recurses over child nodes. Start with checked numeric leaf calculations and retain the existing recursive traversal. |
| richards | 2.90 | 2.69 | schedule and Richards.run both stop at taskWorkArea. The scheduler then dispatches to different task types. Guard the current global binding and specialize the side-effect-free task-state predicates first. |
| deltablue | 2.26 | 2.65 | The driver declines at Planner and propagation at OrderedCollection. Plan.execute is a more valuable target. It repeatedly dispatches to constraints and EqualityConstraint.execute alone ran 51,000 times. A fast copy needs to honor input/output selection and aliasing. |
| tree | 1.39 | 2.09 | The builder stops at its recursive global tree call. Traversal dominates, with 150,003 generator entries or resumptions. Accelerating just construction would miss repeated yield-from work. |
| decimal_pi | 1.92 | 1.94 | pi_decimal stops at the decimal module binding. Nearly all work uses Decimal operations. A useful entry must preserve context precision, rounding, flags and traps on all 10,000 calls. |
| ref_fallback | 2.92 | 3.05 | The checked integer sum accepts None and ordinary integers. A direct probe with 2**61 completed. Replacing a term with 2**90 forced fallback even without None. Keep this as an overflow check until exact big-integer continuation pays. |
| ref_sparse | 2.67 | 2.37 | Two dictionary reads from 8,192 general-key entries. The bounded key validation guard admitted 16 entries and declined 17 with the same two reads. Retain this check against scanning the whole table or invoking custom equality during speculation. |

### What changed in stream-b

The two new regions have different correctness requirements. A numeric reduction over two zipped lists or tuples preserves ordered integer and floating arithmetic. On an unsupported pair, it installs the running total and live iterator positions in the original frame. Python executes the custom operator once and sees subsequent mutations of either input. The custom case completes 32 prefixes of 32,763 pairs each, with zero whole-function credit. Ordinary numeric inputs can finish in one native call.

The slice path starts after Python executes the first append. It advances the live iterator, appends a real copy for every checked slice, and returns to the loop's event check when collection or an interrupt is pending. If a bound needs Python, the frame resumes with the consumed index. The audit verifies 25,599 materialized windows and no shared storage credit.

Fourteen fresh pairs per build measured the following medians in milliseconds. Plain means the revised bundled interpreter with JIT disabled. The last two columns include launch overhead.

| Script | Plain job | Earlier native job | Revised native job | Job wins vs plain | Plain process | Revised process | Process wins vs plain |
|---|---:|---:|---:|---:|---:|---:|---:|
| mixed_custom | 36.06 | 41.78 | 5.20 | 14/14 | 67.20 | 39.27 | 14/14 |
| escaping_windows | 2.61 | 4.59 | 2.17 | 13/14 | 33.49 | 37.54 | 2/14 |
| mixed_fallback | 35.71 | 32.30 | 4.88 | 14/14 | 68.33 | 37.74 | 14/14 |
| mixed_uniform | 27.73 | 8.76 | 5.30 | 14/14 | 58.59 | 42.27 | 14/14 |

The slice path still loses as a standalone process. Its paired job saving of 0.51 ms was smaller than the added cost outside the job. The full process lost a paired median of 3.51 ms. For short scripts, measure native startup and module loading separately before making a launch policy decision.

For ordinary `run`, each build used its own cache, an initial invocation and a check for training to finish. Across 18 rotating rounds, the mixed custom case took 66.81 ms on the bundled Python interpreter, 68.67 ms on the prior launcher and 34.08 ms on the new one. It won all 18 rounds against both baselines. The slice case took 31.26, 31.37 and 31.84 ms respectively, winning 6/18 against plain. The two new paths reported Tier 0 execution on repeat launches. Both still need interpreter startup.

## Stateful reductions and dictionary updates

The single-pair coverage sweep moved from 147/159 to 149/159 scripts with a native completion. The original `audit-h` build had 116 with a whole call, 31 region only and 12 with no hit. The revised build has 117, 32 and 10 respectively. All 159 source and output hashes matched the earlier sweep. All 83 explicit checks of native work passed, including two new checks for the exact functions and item counts below. A hit can cover only part of a script. This suite includes synthetic variants and intentional Python fallback controls.

| Change | Earlier execution | Revised execution |
|---|---|---|
| Float | No completion | One whole `maximize` call over 99,999 input items |
| BPE pair-counting excerpt | No completion | 15,359 completed inner loops, 30,718 views and 476,129 pair updates |
| Word score | Five whole calls | Five whole calls with fewer dictionary operations |

No other script changed coverage level. The six real drivers still at zero are Richards, DeltaBlue, decimal pi, tree, SciMark Monte Carlo and Barnes–Hut. The other misses are `ref_fallback`, `ref_sparse`, `mixed_custom` and `escaping_windows`. The BPE excerpt uses the pyperformance loop with repeated inputs. It excludes tokenization and vocabulary training.

### Paired timings

After the first screen, all 27 cases that lost either job or process time and the float driver ran eight additional pairs on `methods-e`. Seven flagged cases had no completed work. Setup alone was close to the job penalty for sparse references, reference fallback, escaping windows and DeltaBlue. Mixed custom operators, tree and Richards had another 8.39, 5.51 and 4.97 ms of median paired overhead after the setup timer. The two flagged cases with completed work were word score and pidigits. The former lost six of eight jobs and the latter lost six of eight launches. Widgets and Meteor had positive median paired job costs of 0.99 and 1.07 ms, with five and four losses respectively. SciMark had no completion and lost four jobs. These three remain unproven against the plain interpreter.

The timed `methods-f` build includes the counter rewrite. Sixteen fresh pairs per case used the bundled interpreter in `session --no-jit` and `session --native`. Job medians include discovery and compilation. Process medians include launching the interpreter. Win counts use adjacent pairs. The full sweep is used for coverage only.

| Workload | Plain job, ms | Native job, ms | Job wins | Plain process, ms | Native process, ms | Process wins |
|---|---:|---:|---:|---:|---:|---:|
| BPE pair counting | 59.11 | 9.89 | 16/16 | 96.66 | 46.66 | 15/16 |
| Float | 47.93 | 40.58 | 11/16 | 90.04 | 85.30 | 8/16 |
| Word score | 12.65 | 11.05 | 14/16 | 51.55 | 46.76 | 8/16 |
| Pidigits | 86.16 | 93.20 | 5/16 | 123.67 | 146.85 | 6/16 |

- **BPE.** The earlier indexed scan rejected the zip iterator. The new consumer verifies two slice views and coalesces updates to existing pair keys. Python still creates missing keys. On the prior 14-pair comparison the job fell from 53.76 ms on `audit-h` to 9.79 ms on `methods-e` against 50.47 ms plain.
- **Float.** The new fold checks the live method, keeps the accumulator in native fields and preserves the selected objects on ties and NaNs. On 100,000 pre-normalized points, resetting the receiver between calls, the median fell from 6.69 to 0.30 ms in 30 alternating pairs with 30 wins. The driver still allocates and normalizes points in Python. Two earlier 14-pair job series won 11 and 7 pairs. The complete launch remains variable.
- **Word score.** The membership test and the read both looked up the same key. The compiler now checks that both branches increment or initialize the same dictionary key with the same integer constant, then uses the existing checked increment helper. A later failure resumes after the committed store. In 30 rotating rounds on prebuilt inputs, five calls took 9.80 ms plain, 7.18 ms with the earlier native sequence and 5.54 ms with the rewrite. The final version won 27/30 against the earlier native sequence. In the independent 16-pair job comparison the preceding build took 12.73 ms and the revision won 14/16 against it.
- **Pidigits.** The 12,950 calls to `extract` and 6,475 calls to `compose` still dispatch arbitrary-precision operations through CPython's integer slots. Each helper also retains its temporary results. The final screen lost 11 of 16 jobs, below the 12-loss threshold for an automatic flag. This remains a performance concern.

In 24 rotating rounds with identical 1,500-digit results and installation outside the timer, pidigits took 70.17 ms with neither function installed, 71.80 ms with only `extract`, 71.86 ms with only `compose`, and 71.54 ms with both. Both installed won just 4/24. The loss persists after removing startup. A useful next experiment is to share unpacking of the same four operands across consecutive projections and cut temporary ownership transfers. Keep arbitrary-precision arithmetic and verify all digits. Measure a preinstalled pair again before changing admission.

Ordinary `run` was checked separately on `methods-e` after a first launch and cache training, rotating the bundled interpreter, `audit-h` and `methods-e` over 12 rounds. Float used the warm cache and measured 87.77, 88.51 and 74.94 ms respectively, winning 9/12 against the plain runtime. The BPE excerpt used Tier 0 and measured 75.87, 96.26 and 42.01 ms, winning 12/12 against plain. These are full launches. The older cache-bypass experiments later in this document use a different baseline.

### Additional exactness check

A cross product of finite values, signed zero, infinities and NaNs with different payloads exposed 12 distinct bit mismatches in arithmetic updates. `methods-g` declines the entire fold before any writes if an addition or subtraction produces a nonfinite result. All 324 comparisons then matched bit for bit. Field selection still preserves the chosen original object, including NaNs. The float benchmark uses only field selection. A final four-part coverage run of all 159 cases on `methods-g` reproduced the source and output hashes, per-function completion counts, stream steps and slice-view counts from `methods-f`. All 83 work checks passed. Timings from this concurrent run are excluded.

## Paired native-session audit after the cache fixes

The `profit-f` and `audit-h` portable builds ran the same 159 scripts. All source and stdout hashes matched across builds and against the stock output checks. The revised build passed 81 explicit work-count checks across five groups. The cases include synthetic variants and intentional fallback controls. One completed function qualifies a case for the first row even when other functions run in Python.

| Highest level reached per script | Earlier | Revised |
|---|---:|---:|
| At least one whole native call | 103 | 116 |
| Native regions only | 43 | 31 |
| No native completion | 13 | 12 |
| Errors | 0 | 0 |

Twelve indexed sums and distinct counts moved from regional execution to whole calls. One floating-point sum moved from zero completions to a whole call. No case moved down a level. Overall 147/159 scripts reached some native code and 116/159 reached a whole native call. Neither fraction measures the percentage of Python instructions eliminated.

### Measuring where native work pays

The auditor now accepts `--paired`. Each pair starts the same portable launcher twice, alternating `session --no-jit` and `session --native`. Separate profiling and counter runs stay outside the timed jobs. Job time includes discovery, compilation, execution and cleanup. Process time also includes launching the interpreter. This differs from the ordinary warm `run` cache experiment below.

Median job times in milliseconds from six fresh pairs per build follow. The plain column uses the revised bundled interpreter. Wins compare the revised job with its paired plain job.

| Workload | Plain | Earlier native | Revised native | Wins |
|---|---:|---:|---:|---:|
| Weighted rows | 69.40 | 17.12 | 3.78 | 6/6 |
| Indexed sum over range | 48.50 | 6.74 | 3.19 | 6/6 |
| Indexed sum over list comprehension | 36.11 | 9.36 | 3.13 | 6/6 |
| Distinct count over list indices | 61.45 | 10.27 | 4.89 | 6/6 |
| Weighted sliced indices | 109.45 | 18.74 | 5.99 | 6/6 |
| Distinct sliced indices | 139.57 | 24.86 | 6.80 | 6/6 |
| List comprehension over sliced indices | 72.38 | 15.85 | 6.07 | 6/6 |
| Floating-point windows | 94.51 | 90.60 | 9.96 | 6/6 |
| N-body pairs | 79.85 | 102.25 | 54.02 | 5/6 |
| Direct pair loop | 28.87 | 43.30 | 25.69 | 4/6 |
| Named slice pair loop | 28.99 | 42.67 | 36.53 | 1/6 |

- **Indexed reductions.** The previous path entered at each backedge, rechecked the index source and boxed a partial result. The whole-function path reuses a checked index view and the same integer fold. It publishes counters only on success. Iterators, late guard misses, overflows and altered builtins retain Python execution or the earlier regional fallback.
- **Floating-point slices.** Exact float lists and tuples can now feed the compensated summation used by CPython 3.14. Each window is rounded before the outer update. Tests compare result bits including cancellation, infinities, signed zero and NaNs. Mixed rows and custom slicing retain fallback.
- **Pair creation.** The old path called PyTuple_New for every pair, tracking even integer-only tuples with the garbage collector. PyTuple_Pack follows the interpreter's tracking decision for explicit pairs. Exact lists with spare capacity can take the already-owned reference directly. Zip retains its own construction semantics. The timings measure these changes together.
- **Timing uncertainty.** The named loop lost five of six initial job pairs. In 14 additional pairs it won nine, measuring 26.37 ms against 29.48 ms. The direct loop won eleven, measuring 24.17 ms against 31.38 ms. The named case still constructs an observable slice for its local. Widgets won eight of fourteen with a paired median saving of 1.71 ms. These are variable results. The release-to-release process screen also flagged extra work without a confirmed launch gain for the range sum, comprehension sum and sliced distinct count despite faster jobs.

### What remains slow

The first 159-case pass used one pair per script to find candidates. All 26 scripts with a loss on either job or process time received six fresh pairs. A flag requires a median paired loss of at least 0.1 ms and 5% of the plain median, with at least three quarters of pairs losing. Nine scripts triggered a repeatable loss in this follow-up. All nine recorded zero completions. This does not prove parity on the other scripts.

| Workload | Paired job cost added, ms | Median setup, ms | Flagged timing |
|---|---:|---:|---|
| Mixed custom operator | 9.83 | 3.51 | Job |
| DeltaBlue | 9.36 | 3.47 | Job and process |
| Float | 8.22 | 3.28 | Process |
| Richards | 6.31 | 4.13 | Job |
| Barnes-Hut | 5.62 | 3.46 | Job and process |
| BPE pairs | 5.03 | 0.04 | Job |
| Reference fallback | 2.67 | 2.86 | Job |
| Sparse references | 2.57 | 2.32 | Job and process |
| Escaping windows | 2.42 | 2.38 | Job |

The setup timer covers plan discovery and installation. It accounts for most of the median cost in the last three controls. It cannot explain all the other losses. In six paired second jobs, DeltaBlue setup dropped to 0.26 ms and Richards to 0.22 ms, with zero completions in both. The session still spends time monitoring calls and retrying ineligible shapes. Reuse negative structural decisions while rechecking dynamic bindings.

BPE has a different problem. The scan matcher sees an indexed increment and attaches a range/list loop to a zip/Counter update. The runtime rejects that iterator. A separate 12-pair experiment with just the installed adapter recorded zero hits and a paired median penalty of 2.01 ms, with eight losses. The matcher needs a producer check. A faster implementation would need to preserve tuple keys, Counter missing-key behavior and observable updates.

The other zero-completion cases are decimal pi, tree traversal and SciMark Monte Carlo. Their profiles point to module globals, recursive iteration, constructors and stateful method calls. Among the 31 regional cases, the largest reusable groups are tuple projections, scans and pair collection. Proving that projections do not escape would let the compiler feed downstream consumers directly. Mutating or escaping values must preserve identity and ordering.

See `docs/COVERAGE-SEARCH.md` for the paired commands. The full suite uses the 159-case command there with the revised launcher, `--paired` and no previous launcher. The earlier warm-cache findings below apply to a different entry path.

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

### Follow-up on the three repeat losses

I compared the earlier `outer-1215` build and `profit-f` against stock Python 3.14.4 and the bundled interpreter. Each of 20 rounds launched all four in rotated order, with a separate trained cache per build and script. I timed the driver body in each process after imports and definitions, checked stdout against stock Python and ran entry diagnostics separately. The table gives median body times. These include Python fallback and runtime overhead. They do not isolate machine instructions.

| Driver | Stock ms | Bundled ms | Earlier ms | Revised ms | Revised wins over earlier |
|---|---:|---:|---:|---:|---:|
| SciMark Monte Carlo | 51.84 | 54.36 | 69.26 | 52.37 | 17/20 |
| Widgets | 19.05 | 16.97 | 35.07 | 17.85 | 20/20 |
| Meteor | 72.07 | 81.38 | 108.85 | 75.12 | 16/20 |

The earlier cache kept dispatching even after every entry on a function had retired. The revised adapter closes those installations and keeps counters for diagnostics. The automatic compiler also skips short backedges dominated by Python calls, generic iteration or list projections. SciMark counted 25 hits and 55 deoptimizations, with both entries retired. Meteor counted 25 hits and 113 deoptimizations. The improvements here come largely from returning work to the interpreter. Neither driver has demonstrated a faster native implementation of its main loop.

Widgets restored a read-only Tier-0 field scan at its recorded caller and completed 27,000 native calls. A separate test used the same 18 lists of derived widgets, calling the predicate 5,000 times per list per batch. Over 15 batches, reusing the field offset under a CPython type version reduced the median time per call including loop overhead from 154.1 to 96.0 ns. The bundled interpreter measured 155.2 ns in the latter run. Lookup still checks instance storage and reads the current field value.

The uninstrumented launch panel below used `tools/kernel_lab/bench_field.py --pairs 12 --cache-pairs 10 --cases scimark_mc widgets meteor richards scimark_fft` with a fresh cache and the revised launcher. Normal repeat and cache trials are separate samples. Each reports median process milliseconds. The bypass switch applies only to a warm LLVM cache. Widgets used Tier-0 alone, so the harness skipped that trial. The large variation between rounds limits the conclusions for small differences.

| Driver | Stock | Bundled | Repeat | Wins vs stock | Cached trial | Bypass trial | Wins vs bypass |
|---|---:|---:|---:|---:|---:|---:|---:|
| SciMark Monte Carlo | 110.02 | 84.11 | 98.56 | 8/12 | 88.54 | 86.31 | 6/10 |
| Widgets | 81.54 | 59.64 | 59.17 | 11/12 | — | — | — |
| Meteor | 124.04 | 115.28 | 121.37 | 7/12 | 110.33 | 125.87 | 7/10 |
| Richards | 71.06 | 67.52 | 77.58 | 4/12 | 81.34 | 68.43 | 4/10 |
| SciMark FFT | 110.55 | 86.54 | 45.77 | 12/12 | 67.68 | 100.52 | 10/10 |

Richards still completed 41,960 native entries. A separate 12-round comparison rotated normal execution, bypass, three individual method exclusions and their combination. The median timed body was 35.50 ms normally, 25.05 ms on bypass and 30.18 ms with `Packet.append_to`, `Task.hold` and `IdleTask.fn` excluded together. Bypass won 11/12 rounds against normal execution. Excluding the three methods won only 6/12 despite reducing hits to 2,553. These exclusions were temporary. The evidence supports a workload-level slowdown but does not reliably isolate it to those methods.

The revised build passed 467 targeted tests, including retirement diagnostics, live descriptor replacement, changed field values, shadowed reducers and warm-cache delivery. The five-driver panel does not establish universal parity or full native coverage.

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

## Mixed arithmetic, tuple arguments and generator predicates

The [coverage audit](COVERAGE-SEARCH.md#measure-whole-calls-and-regional-execution-separately) compared the Windows x64 session launchers in `scope-final-1215` and `coverage-final-1215`. Both ran the same 159 local drivers. The audit compared stdout with stock Python, counted native completions separately and reported no execution errors.

| Execution within one driver | Previous | New |
|---|---:|---:|
| At least one whole function completed natively | 63 | 69 |
| Only loop regions completed natively | 77 | 77 |
| No native completions | 19 | 13 |
| Any native completion | 140 | 146 |

This measures reach across drivers. It does not measure the fraction of all instructions executed natively. For example, the widgets job still runs its sorting code in Python. The audit now requires a positive hit count before assigning whole-function time, avoiding tiny positive estimates caused by floating-point subtraction.

All 81 explicit checks passed across 19 entry cases, 13 mixed numeric cases, 17 reference cases, 17 slice expressions and 15 slice consumers. Five of the 13 drivers without hits are controls for custom arithmetic, large integers in a nullable sum, sparse dictionary access, slices that escape and floating-point window sums. The other eight are Richards, DeltaBlue, Decimal pi, recursive tree traversal, SciMark Monte Carlo, Barnes-Hut, point normalization and BPE pair counting.

Six drivers gained native execution. Both mixed-column reductions completed 32 of 32 calls. Each compound object predicate completed 48 of 48 calls. The big-integer pi generator kept its Python control flow while native code completed 12,950 calls to `extract` and 6,475 to `compose`. Constructor discovery reached all 27,000 calls to the widgets predicate. These paths use CPython objects and built-in operations within native code.

The storage tests also exposed a rejected installation after a temporary list had been completely replaced by scalar slots. The installer now accepts an empty owner list only when the scalarized code has no remaining backing-store operations. Code identity checks for the caller and its helpers remain active.

### Nonfinite arithmetic and differential checks

The follow-up `coverage-checked-1215` build returns to Python on the first nonfinite result of boxed arithmetic. A randomized check produced two NaN sign-bit differences when reusing warmed code, both in calls that fell back. Repeated stock execution also exhibited a difference. With separate fresh code objects for the baseline and accelerated run, all 5,500 operator cases matched, including float and complex bit patterns and exception messages. Of these, 732 completed natively. A separate matrix of 256 compound predicates on 70 inputs each matched Python in all 17,920 evaluations.

### Timings on the checked build

The table shows median process time in milliseconds over 11 pairs against `scope-final-1215`. A win means the checked build finished the pair sooner. Times include startup. The packaged launcher now precompiles `typing` along with its other startup modules, so changes in process time can include import costs.

| Driver | Previous (ms) | Checked (ms) | Faster pairs | Native calls in checked build |
|---|---:|---:|---:|---:|
| Two mixed columns | 108.04 | 68.30 | 9/11 | 32 |
| Three mixed columns | 97.45 | 78.91 | 8/11 | 32 |
| Filtered any | 91.72 | 53.94 | 10/11 | 48 |
| Filtered all | 74.42 | 51.57 | 10/11 | 48 |
| Pi digits | 129.52 | 113.30 | 7/11 | 19,425 |
| Widgets | 65.40 | 84.19 | 3/11 | 27,000 |
| Uniform control | 41.95 | 42.03 | 4/11 | 32 |
| Custom arithmetic control | 105.27 | 85.22 | 7/11 | 0 |

The decrease for custom arithmetic despite zero native calls illustrates the timing noise on this machine. In a separate 31-pair run, widgets took 68.19 ms previously and 67.07 ms on the checked build, with only 12 faster pairs. The job itself took 27.38 and 27.94 ms respectively. Pi digits also showed a smaller difference inside the job (81.19 to 79.60 ms). Count both as coverage gains without a confirmed speedup.

### Validation

The full rerun on `coverage-checked-1215` matched all 159 output hashes and execution categories from `coverage-final-1215`. All 81 explicit checks passed again. Against `scope-final-1215`, six cases gained whole-function execution and none dropped to a lower category. The checked launcher and patched Python passed 1,199 targeted tests. Stock Python passed 96 copy-and-patch tests separately. The experimental T1 pack generated locally for the patched interpreter missed native call assertions on three arithmetic cases. That pack is excluded from the build. These results do not certify the experimental tier on the fork.

### What stopped the eight remaining workloads

A replay with `--explain` on the checked build recorded the following first declines. An early decline can hide other unsupported operations in the same function.

| Workload | Observation |
|---|---|
| Richards | The scheduler stopped at a global load. The compiler also declined `Task.runTask` when tested directly. |
| DeltaBlue | The session skipped the constraint and plan execution methods. Direct compilation declined them too. |
| Decimal pi | The compiler stopped at a global load in `pi_decimal` before reaching the arithmetic loop. |
| Tree traversal | Construction stopped at a global load. The compiler declined the iterator generator. |
| SciMark Monte Carlo | The compiler declined the constructor call in `MonteCarlo` and the stateful `Random.nextDouble` method. |
| Barnes-Hut | Both recursive methods failed the loop eligibility check. That check recognizes a global self-call but misses recursion through a method. |
| Point normalization | List construction in the benchmark failed the element type check. Direct compilation also declined `Point.normalize`. |
| BPE pair counting | The launcher installed a plan for `count`, but the invocation recorded zero completions. The replay did not identify the runtime guard. |

A separate comparison computed the same sum of squares from 150 down to 1 ten times per form. A recursive free function completed all ten top-level calls natively. The same recursion through `self.score(n - 1)` completed none and failed the loop eligibility check. The iterative function and method each completed ten native loop regions. Adding more probes alone would leave this gap in place. The recursive call helpers currently require integer arguments and a guarded global function. A method also needs a check that attribute lookup still selects that implementation on the receiver.

## Whole-function entry for reductions and recursive methods

The next release build, `outer-1215`, reuses the existing formula for integer range reductions and the existing guards for slice consumers. See [whole functions with a loop fallback](COVERAGE-SEARCH.md#whole-functions-with-a-loop-fallback) for admission criteria and the counter definitions.

### Differential checks

Across 180 generated slice functions and 180 inputs each, all 32,400 results matched Python, including exceptions. Of those calls, 17,404 completed at function entry. Across 192 generated range functions and 80 inputs each, all 15,360 results matched and 8,576 calls used native entry. These checks include empty ranges, reversed bounds, negative strides, custom and mixed inputs, exceptional cases and fallback. Targeted tests also cover the signed 32-bit range endpoints, sums beyond 64 bits, late fallback after a sequence of valid rows, generator side effects, and changes to method lookup.

### Pair counting diagnosis

A separate replay of BPE pair counting identified the earlier zero-hit plan. The slice reduction installer declines it. The indexed gather installer accepts the indexed increment as a potential integer scan, but the scan requires a range iterator and a list target. The actual inner iterator is a zip and the target is a Counter indexed by tuples of bytes. Extending discovery alone cannot make that plan execute.

### Results on the same 159 drivers

All 159 drivers produced the expected output in both builds. All 81 checks passed, including the new requirements for whole-function hits and exact view and element counts. Eight range variants, 13 slice and loop variants and 13 consumer cases moved from regional execution to whole-function execution. No driver lost ground.

| Best observed execution | Checked build | Outer build |
|---|---:|---:|
| At least one native whole call | 69 | 103 |
| Only native loop regions | 77 | 43 |
| No native completion | 13 | 13 |

Whole-call reach rose from 43.4% to 64.8%. Any native reach stayed at 91.8%. These percentages weight each driver equally, including variants of the same computation. A native hit can still depend on CPython's object runtime. None of the eight application gaps gained a native completion.

Of the 43 regional cases, 25 involve indexed reductions and gathers (including weighted rows and the view variants), seven involve scans or rotations, four collect pairs or neighbors, four have setup or return operations outside the supported range form, two are N-queens searches and one builds N-body pairs.

### Timing inputs

The two extra timing scripts below are separate from the coverage denominator. Each runs in its own process. The slice timing inputs are the unchanged drivers `rolling_sum`, `window_span`, `tuple_copy`, `prefix_len`, `variant_windowsum_named` and `variant_windowdot_strided`.

```python
class Calculator:
    def square_sum(self, n):
        if n < 1:
            return 0
        return n*n + self.square_sum(n-1)
obj = Calculator()
print(sum(obj.square_sum(40 + i%40) for i in range(25000)))
```

```python
def calc(a, b, d):
    value = 9
    for i in range(a,b,d):
        value += i*i + 3*i - 5
    return value

print(sum(calc(-100,1200+i%3,2) for i in range(3000)))
```

### Paired results for whole-function entry

Median elapsed time in milliseconds over 11 pairs on Windows x64. The process columns include startup. Wins count pairs in which the new process finished sooner.

| Workload | Previous process | New process | Wins | Previous job | New job |
|---|---:|---:|---:|---:|---:|
| Recursive method | 139.03 | 112.00 | 11 | 86.49 | 60.04 |
| Polynomial range | 53.06 | 53.01 | 5 | 4.39 | 4.47 |
| Named window sum | 76.06 | 62.50 | 11 | 25.31 | 13.47 |
| Strided window dot product | 68.76 | 61.85 | 9 | 21.38 | 13.66 |
| Rolling sum | 100.59 | 99.14 | 10 | 48.87 | 46.25 |
| Window span | 108.59 | 103.86 | 8 | 58.51 | 53.21 |
| Prefix length | 64.78 | 54.79 | 11 | 13.91 | 4.92 |
| Tuple copy followed by indexing | 98.28 | 51.40 | 11 | 48.82 | 3.61 |

The recursive method completed 25,000 calls and the polynomial range completed 3,000. Each slice driver completed one whole call. The audit flagged the range, rolling sum and window span as extra work without a confirmed performance gain. The range implementation already used the same closed form at the backedge. The biggest difference came from reading an element directly when a temporary tuple could not escape.

The final targeted run passed 1,237 tests on the patched interpreter and packaged build. The separate experimental copy-and-patch tier was outside this run.

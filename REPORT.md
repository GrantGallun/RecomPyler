Worker N's automatic script cache results are in [REPORT-N.md](REPORT-N.md).

Worker M's textwrap results are in [REPORT-M.md](REPORT-M.md).

Worker L's warm-cache results are in [REPORT-L.md](REPORT-L.md).

# Worker D difflib performance

Branch `codex/difflib` starts at `1e77cdb5`. The commit titled
“Keep eligible dictionary loops in the typed tier” contains the lowering,
regressions, and this report.

## Steady-state result

The workload constructs `difflib.SequenceMatcher(None, words[:600],
words[100:700])` and calls `.ratio()` for each observation. The input uses
random seed 3, words of length 2 through 9, and the alphabet `abcdefgh`.
Every cohort checks the exact ratio `0.8333333333333334`. CPython and typed
samples use the same 3.14.4 PGO fork at `cpython-rp-toll/PCbuild/amd64/python.exe`,
logical CPU 14, and the production typed installer. Compilation and
installation occur outside the timed region. Each cohort alternates the
order of ten pairs of 160 complete calls after warm-up, with traces off.
Each row reports medians of complete calls and the median difference within
pairs.

| Comparison | Control (ms) | Candidate (ms) | Paired change (ms) |
| --- | ---: | ---: | ---: |
| CPython and final typed tier | 0.14195 | 0.12875 | -0.01327 |
| Original typed tier and dictionary retirement plus empty map creation | 0.16420 | 0.12914 | -0.03538 |
| Final typed tier with dictionary-item iteration disabled and enabled | 0.13097 | 0.12785 | -0.00311 |

All ten final typed samples beat their CPython partners. The typed median
is 9.3% lower. The matching-loop change produced the largest whole-call
saving. The dictionary-item iteration counterfactual differs only in
iterator lowering and retains the final lookup and retirement guards.
The two savings come from separate cohorts and are not added.

## Where the time went

- `find_longest_match` exited 511 times at offset 246, where replacing
  `j2lenget` releases the old bound C method and can release its dictionary.
  The old assembly branches from the reference guard into a shared tail
  that materializes the Python frame. The candidate continues after the
  store and creates the empty map at offset 248 with `PyDict_New`. Offset
  188 also creates an empty map. The final trace shows zero exits in the
  matching function on this input and six syncs at its existing call and
  attribute sites.
- `__chain_b` entered the generic iterator path 569 times at offset 532.
  The old path writes locals and the native iterator state back before
  `PyIter_Next` and reloads the frame after it. The new assembly has an
  exact-type branch and checks for the dict and recycled tuple references.
  Its direct `PyIter_Next` path skips frame synchronization. The final trace
  has zero syncs at 532 and one sync at offset 4. The function still exits
  at the owned `COPY` at 28 and set `GET_ITER` at 622.
- The dictionary lookup guard keeps custom resident key comparisons on the
  path that publishes the frame. The collision regression verifies that an
  `__eq__` callback observes the same loop index as in CPython. The
  iterator fallback preserves CPython's errors on size and key mutations
  and the order of finalizers for removed values. Bound C methods with
  weakref callbacks retain the interpreter store, so the callback sees the
  replacement local. The lookup guard caps the physical table span, including
  tombstones. Explicit calls to an unbound method descriptor keep the generic
  path when the bound receiver slot is empty.

The exact native objects, optimized LLVM IR, disassembly, live body
addresses and PIDs, specialized Python bytecode, raw batches, and sync
and exit counts are in `.cache/worker-d`. The native target was
`x86_64-pc-windows-msvc`, LLVM `opt=3`. WPR rejected system CPU profiling
with `0xc5585011`. AMD uProf 6.0 collected separate 1 ms timer samples for
100,000 calls in each mode. Across each profiled process,
`PyEval_EvalFrameDefault` had 5.937 s of sampled CPU time in CPython and
1.694 s in the typed run. The typed run had 0.371 s in `PyDict_Next`, which
scans keys and values for the safety guards. uProf also sampled 10.359 s in
the LLVM DLL during typed compilation. These profiles include setup and the
report does not resolve anonymous JIT instructions to named functions. The
paired cohorts above measure warmed throughput. Hardware PMCs and IBS were
unavailable on this host.

## Verification

Both gates ran `tests/test_typed_tier.py` with `-p no:cacheprovider` and
separate scratch base directories. The PGO fork passed 87 tests. Stock
CPython 3.14.4 passed 79 tests with 8 fork-only skips.

The acceptance pairs and native traces are saved as `reviewed-time.log`,
`reviewed-iterator.log`, and `reviewed-count.log` in `.cache/worker-d`. The
uProf reports are in `uprof-interpreted/report.csv` and
`uprof-typed/report.csv` under the same directory.

## Scope

The comparison covers the specified warmed complete ratio call. It
leaves guarded fallback for dictionaries whose contents, watchers, or
references can execute Python. The broader workload census and cold
compilation and first-call costs are outside these measurements.

---

# Worker B generator report

Branch `codex/generators` started at `7b5e2ffc`. The commit titled
“Compile typed generator starts and resumes” contains the implementation,
regression tests, and this report.

## Implementation

`compile_typed(function, generators=True)` can register the original start
and resume offsets of synchronous generators on the fork. It also discovers
nested generators and generator expressions without invoking the factory or
creating substitute closure cells. Nested entries verify the executing
frame's code, globals and builtins. Each invocation uses its live cells.

Before yielding, the native body publishes boxed locals, the real operand
stack and the original bytecode position. The fork finishes the suspension
with its yield or yield-from action. A resumed frame's stack tags are checked
before ownership changes. Captured arguments stay in their cells. Exact
list and tuple iteration advances the real iterator so changes made between
resumes are visible. The fork routes injected exceptions and close through
the interpreter. Unproved delegation targets and non-None delegate sends
also continue in the interpreter.

## Coverage

The census scanned Python functions and methods in the six standard-library
modules used by the everyday probe, including generator code among their
nested constants. Registration was checked for each distinct generator code
object. A registered offset can still leave to the interpreter when its
guards fail.

| Module | Generator code objects registered / found | Offsets |
| --- | ---: | ---: |
| `base64` | 0 / 0 | 0 |
| `colorsys` | 0 / 0 | 0 |
| `difflib` | 19 / 19 | 70 |
| `json.encoder` | 3 / 3 | 38 |
| `statistics` | 15 / 15 | 30 |
| `textwrap` | 1 / 1 | 2 |
| **Total** | **38 / 38** | **140** |

The JSON offsets cover `_iterencode_list` (12), `_iterencode_dict` (16) and
`_iterencode` (10). The inspected `base64` version uses eager comprehensions
for its Base85 helpers.

## Time account

Release x64 fork, CPython 3.14.4. JSON used the seeded 400-item `doc` from
`claude-probes/everyday.py`. The float workload was
`sum(x * 1.5 for x in values)` over 20,000 seeded floats. In each cohort ten
pairs alternated the order of baseline and native registration. Each sample
averaged eight complete calls. LLVM preparation and handle installation
were outside the steady-state samples. Counts and optimized IR were
collected separately from timing. All results matched the interpreter.

| Workload | Interpreter median | Native median | Median paired change | Start-only paired change |
| --- | ---: | ---: | ---: | ---: |
| `json.dumps(doc, indent=2)` with the normal encoder | 0.178 ms | 0.175 ms | -0.002 ms | |
| Same call with `c_make_encoder = None` | 1.306 ms | 2.843 ms | +1.412 ms | +0.296 ms |
| Float generator expression | 0.456 ms | 0.685 ms | +0.223 ms | +0.059 ms |

- **Normal JSON.** The checkout's C encoder accepts indentation. The timed
  path made zero generator entries and the paired difference is within
  noise. The unused native preparation took 17.08 s. The first measured
  calls after preparation were 0.423 ms and 0.353 ms.
- **Pure-Python JSON.** The 803 starts and 38,018 resumes show how often
  these short regions cross the native boundary. The adapter completed
  5,698 native yields. Python generator delegation continues in the
  interpreter at `SEND`, adding handoffs in the recursive chunk path. The start-only variant saved about 1.115 ms of the full
  variant's 1.412 ms penalty. That difference includes resume dispatch,
  frame materialization, guard exits and bytecode work displaced by the
  native region. Preparation took 16.45 s. The first measured calls were
  1.439 ms and 2.450 ms.
- **Float expression.** Each call made one native start, 20,000 native
  resumes and 20,000 native yields. The interpreter handles the final
  iterator exhaustion. The 0.223 ms paired
  loss is about 11 ns per item net. Exact sequence stepping removed the
  hot `PyIter_Next` call and its frame sync. In development it reduced the
  paired penalty from 0.287 ms to 0.185 ms. The optimized code still boxes
  one new float per item. The start-only variant spent 0.059 ms even with
  the resume bodies absent. Preparation took 0.127 s. The first measured
  calls were 0.555 ms and 1.136 ms.

Generator installation is opt-in. The two workloads that execute generator
bodies lose when the full entry set is active, and start-only registration
also loses. This work does not enable generator entries in the default
typed tier. Coroutine and async generator compilation, delegated Python
generator SEND bodies, and consumer fusion are outside this change.

The local replay scripts and raw logs are under `.cache` in this worktree.
With `PYTHONPATH=src`, run the fork interpreter on
`.cache/gen-bench.py time json`, `.cache/gen-bench.py time json pure split`,
or `.cache/gen-bench.py time sum split` under the workspace timing lock.
`.cache/gen-coverage.py` reproduces the registration census.

## Verification

The required `tests/test_typed_tier.py` gate passed on both interpreters.
The fork passed all 82 tests. Stock CPython passed the 75 ordinary tests
and skipped seven fork-only tests. The stock run used a separate scratch
build of the native extensions with matching stock headers and build
signature.
# Worker C · difflib and textwrap

Branch `codex/profile` starts at `7b5e2ffc`. The commit **Prune typed loop
entries cut off by forced exits** records unsyncable generic ops as forced
interpreter exits and rechecks reachability before registering a loop entry.
A regression test exercises a borrowed stack prefix across a generic subscript,
including an exact result, an `IndexError`, and the order and count of custom
`__getitem__` calls.

## Whole-call timing

The difflib case constructs a `SequenceMatcher` for two overlapping 600-word
lists and computes its ratio. The textwrap case fills 3,000 seeded words at
width 40. CPython is the provided 3.14.4 fork with no native entries installed.
Each shown comparison uses ten alternating pairs, four warm-ups and 160
operations per sample, and logical CPU 14. Counters were off. The table shows
the two sample medians and the median of paired differences. The two workloads
used separate fresh processes. Unpinned runs and a CPU 15 textwrap run
had substantial drift. The CPU 14 repeat supplies the headline numbers.

| Workload | Typed version | CPython (ms) | Typed (ms) | Paired overhead (ms) |
|---|---|---:|---:|---:|
| difflib | Original | 0.14402 | 0.19727 | +0.05314 |
| difflib | With pruning | 0.14458 | 0.19426 | +0.04918 |
| difflib | Pruning and borrowed guards | 0.14483 | 0.18561 | +0.04022 |
| textwrap | Original | 1.52704 | 1.62411 | +0.09943 |
| textwrap | With pruning | 1.52512 | 1.56040 | +0.03262 |
| textwrap | Pruning and borrowed guards | 1.51976 | 1.52372 | +0.00344 |

Direct original-versus-pruned pairs saved **0.00419 ms per difflib call** and
**0.07752 ms per textwrap call**. The borrowed-guards rows use the existing
adapter switch for Worker A's general guard change. Separate ten-pair runs
toggling only that switch saved **0.00736 ms** and **0.03332 ms** respectively.
The combination puts textwrap within 0.00344 ms of CPython. Difflib retains
0.04022 ms of paired overhead.

## Where the time goes

| Function | Steady-state native trace on the original compiler | Whole-call counterfactual with the original compiler |
|---|---|---|
| `SequenceMatcher.__chain_b` | 1 start, 601 backedge body calls, 569 syncs at dictionary-item iteration, plus one start sync. The first loop exhausted its budget after 32 exits at the empty list for `setdefault`. | Removing the function's native entries saved 0.01570 ms in the three-pair isolation run. This also removes its generic dictionary iterator path. |
| `SequenceMatcher.find_longest_match` | 1 start, 512 backedge body calls, 88 unmatched dispatches, 512 exits, 6 syncs. `STORE_FAST j2lenget` accounts for 511 exits. | Excluding just this function saved 0.04623 ms. Keeping its start and excluding only its backedges saved 0.05019 ms in separate three-pair runs. |
| Other difflib functions | 7 starts, 1 backedge body call, 1 unmatched dispatch and 8 syncs in total. | Excluding only `get_matching_blocks` produced a -0.00155 ms native-minus-interpreted difference in the development pairs. |
| `TextWrapper._wrap_chunks` | 1 start, 6,438 backedge body calls, 5 syncs. The first fill spends the loop budgets at `chunks[-1]` and `STORE_FAST cur_line`. The steady fill has just the start exit, with both hot loop budgets at zero. | Excluding just this function saved 0.17874 ms. Keeping its start and excluding only its backedges saved 0.12305 ms in separate three-pair runs. |
| `TextWrapper._split` | 1 start, 1 backedge body call, 1 exit, 4 syncs. Its comprehension runs through the native loop rather than reentering for each element. | Excluding only this function made the full call 0.01483 ms slower in the isolation run. A direct exact-string truth check gave no whole-call gain. |
| Other textwrap functions | 6 starts and 29 syncs in total. | These calls contribute at most 0.00010 ms at the 15.37 ns reference start toll. |

The counterfactuals change which parts of the full operation execute native
code. Their effects overlap.

In difflib, the optimized loop code shows release checks around replacing the
old bound `dict.get` method and a shared deopt tail that writes stack and locals
back. CPython can perform that store and continue with the freshly allocated
map. The warm Python bytecode uses range and list iterator specializations,
list subscripting, and descriptor calls in the matching loop. The first loop
in `__chain_b` also uses specialized descriptor and append calls. The generic
empty-list lowering forced an exit with the borrowed method still on the
stack. Pruning removes 600 body calls at that backedge per steady operation.
Those calls become unmatched dispatches. The 569 dictionary-iteration syncs
and 511 matching-loop store exits remain. The latter split into 38 exits from
the entry at offset 412 and 473 from offset 482.

In textwrap, the warm `_wrap_chunks` bytecode repeatedly uses list truth and
length specializations. Its negative subscript at offset 686 is generic
because the index is -1. The LLVM lowering exits with a borrowed `len` on the
stack. The optimized assembly for the old hot loop has the entry-budget
check and continuation writes even when the budget is zero. Pruning removes
all 6,438 matched backedges from the measured call. The alternate entry at
offset 1148 remains available for other inputs, so the same 6,438 backedges
reach the adapter and decline. The whole workload has 38 syncs before
and after pruning. Difflib has 584 steady-state syncs before and after.

## Remaining entry cost

The original steady workload counts were 1,123 matched body calls and 89
unmatched dispatches for difflib and 6,447 matched body calls for textwrap.
Pruning leaves 523 matched calls plus 689 unmatched dispatches in difflib,
and 9 matched calls plus 6,438 unmatched dispatches in textwrap. Worker A's
15.37 ns legacy `ident` toll gives a scale of 0.0173 ms and 0.0991 ms
respectively for the original matched counts. The estimate uses a leaf
start as a reference. Backedge guards and unmatched rejects have different
paths. Nine and eight starts respectively bound the direct-start savings
at about 0.00013 ms and 0.00012 ms if every start gets A's 14.38 ns reduction.

The remaining textwrap opportunity is an offset-specific decline before
fork dispatch on unregistered backedges, plus a way to retire registered
backedges when their runtime budget is spent. Skipping the whole function's
backedge registration on the original compiler while preserving its start
saved 0.12305 ms in the development cohort. Pruning plus borrowed guards
captures most of that opportunity on the measured input. Worker A's direct
leaf start addresses a different entry event.

Difflib's remaining 0.04022 ms includes repeated useful work followed by
511 state-materializing exits at the bound-method rebind. Disabling just
the `find_longest_match` backedges on the original compiler saved 0.05019 ms.
The entire 15.37 ns reference toll across that function's 512 matched
backedges is about 0.00787 ms. A cheaper backedge adapter recovers part of
the cost. Avoiding the repeated frame restoration requires addressing the
release guard and the interpreter-only map build that follows it.

Three candidate changes were reverted after whole-call probes. The negative
index fast path, direct string truth, and exact-string list retirement
produced paired native-minus-original medians of +0.11148 ms, +0.06134 ms,
and +0.05229 ms in textwrap development runs. The list change eliminated the
`cur_line` release exits in its focused probe.

## Verification and working files

The required typed-tier tests and the added regression passed on both the
fork and stock 3.14.4, **76 tests each**. The stock run used stock-built
extensions in a scratch source mirror. The fork-built extensions initially
rejected stock vectorcall entry installation. The stock mirror, fork worktree,
and timing variant contained byte-identical `typed.py`. A scratch oracle
also matched 34 cases covering both workloads, Unicode, input sizes,
and exception type and arguments.

Probes and data remain local under `scratch-profile/`. `entry_account.py`
collects paired time and per-entry counts, and `profile_workloads.py` creates
the traced LLVM and CPython disassembly under `assembly/`. The
uninstrumented hot-entry objects, LLVM IR, assembly, and live addresses
are in `steady-objects/` and `steady-objects.log`.
Each reported timing cohort used the workspace timing lock. Acquisitions and
releases are in `COORD/messages.log`.

# Worker E statistics performance

The `codex/stats` commit “Specialize exact float ratio returns” contains the
compiler changes, regressions, and this report. The companion
`rp/entry-toll-2` commit `8adb6a2`, “Filter native backedges and preserve error offsets,”
contains the fork changes. The ratio specialization requires that fork's
cached-instruction error handling. Older forks continue through the general
adapter.

## Steady-state variance

The fixture is `statistics.variance` on 20,000 floats from the seeded
`claude-probes/everyday.py` workload. Each pair used the same pinned CPU 14,
input, and Release x64 fork interpreter, with compilation and warm-up
outside the measurement. The interpreted partner had no native installs.
Every pair checked the exact result. The all-functions run installed all
eligible ordinary statistics functions. The reachable-functions and hint
cohorts alternated order across ten fresh processes. All reported timing
cohorts used `TIMING.lock`.

| Comparison | Control (ms/call) | Candidate (ms/call) | Paired change (ms) |
| --- | ---: | ---: | ---: |
| Interpreted versus all eligible statistics functions typed, ten pairs | 10.68251 | 8.72954 | -1.96661 |
| Interpreted versus reachable statistics functions typed, ten fresh pairs | 10.63934 | 8.68933 | -1.95851 |
| Only `_ss` typed, generic adapter versus backedge hint, ten fresh pairs | 11.14059 | 10.76940 | -0.35816 |
| Interpreted versus only `_ss` typed with hint, ten pairs | 10.63854 | 10.59433 | -0.05129 |

All ten all-functions pairs improved. The typed median was 18.3% lower.
The isolated `_ss` comparison held the LLVM entries and interpreter build
fixed. The hint removed 20,000 unmatched inner backedge dispatches while
preserving one native outer backedge at byte offset 406 and one start.
The inner loop's dictionary accumulation executes in CPython on this input.

## Per-call attribution

On the original PGO fork, the development variance comparisons added
0.866 ms with all eligible functions typed, 0.616 ms with only
`_exact_ratio` typed, and 0.213 ms with only `_ss` typed. These are
separate paired interventions. The candidate fork was built in Release,
so absolute times across these builds have different denominators.

Both original `ratio_try` and `_exact_ratio` entered the C adapter. Both
had zero native deopts and zero frame syncs on 200,000 floats. The optimized
assembly shows frame-local ownership transfer, repeated generic attribute
and call guards, and continuation publication on the hot path. The real
function also checks the unbound `msg` slot from its cold handler. In five
paired original-PGO batches, the added toll was 13.34 ns/call for
`ratio_try` and 17.17 ns/call for `_exact_ratio`. Omitting only `msg` from
the original compiler's frame lowering, with the same function code object,
saved 0.76 ns/call. The rest of the 3.82 ns gap was unresolved in this
cohort. The smaller wrapper's near-zero toll from the brief did not
reproduce under these conditions.

On the final Release fork, the standalone ratio probe took 258.64 ns/call
interpreted and 158.26 ns/call typed, a paired saving of 100.36 ns. A control
with the same guarded direct entry calling CPython's original C method
took 258.38 ns/call against its 258.72 ns interpreted partner. The direct
entry alone was near parity. The integer calculation removes the builtin's `frexp` call and
per-bit doubling loop and preserves its numerator constructor and
denominator shift allocation sizes. All 20,000 fixture values met the
exact-float and denominator bounds. The matched path leaves frame locals
in place and publishes the original return PC. The interpreter handles
subtypes, special values, out-of-range ratios, active allocation tracers,
custom allocators, and calls near the C recursion limit. If an event becomes
pending during allocation, CPython processes it with the completed result
on the real value stack at the call instruction.

## Verification

The fork's native-dispatch and owned-call suites passed 43 tests. The
compiler suites passed 88 tests on the Release fork and 76 on stock
CPython 3.14.4, with 12 fork-only skips on stock. The standard-library
statistics suite passed all 400 tests with `_ss` and `_exact_ratio` installed.
A separate oracle matched 43,500 float ratios and 36 variance or population
variance outcomes, including nonfinite values, subnormals, Decimal,
Fraction, overriding float subclasses, supplied means, iterators, and
exception type and arguments. The direct-entry tests cover fallback,
argument identity, and traced allocation locations. The new fork test
checks exact dispatch counts on a function with two backedges.

Raw paired timings, the counterfactual scripts, and optimized assembly
are in `scratch-stats/`. Reach outside the statistics fixture was not
measured in this worktree.

## Worker G

The typed tier can cache relocatable native objects across processes on the fork. [Worker G report](REPORT-G.md)

## Worker H

The typed cache loads native images on first use without importing the
compiler. [Worker H report](REPORT-H.md)

## Worker J

Training fills the typed cache from live feedback and warm delivery registers
entries as their modules are imported. [Worker J report](REPORT-J.md)

## Worker K

Worker K moved the trained warm loader and first-use relocation into the
fork adapter and measured eight fresh-process cohorts. [Worker K report](REPORT-K.md)

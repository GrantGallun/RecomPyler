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

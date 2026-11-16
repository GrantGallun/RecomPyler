# S81 fork runtime experiments

These are explicit fork-only options, both off by default. No stock installer,
shared opcode lowering or CPython DLL changed. Integration3dec6a5f changed the
stock executor/installation tools; the timed fork body/provider source is the
same final source. Local providers were rebuilt after that git merge.

`prepare_function(fn,specialize=True)` consumes the canonical structure-selection
and adaptive attribute plans, plus the existing owned readonly-loop proof.
Generic misses execute at the original site and PC. The prepared runtime owns
its primitive caches independently of the source function/code. This is the
CPython specialized-instruction strategy plus PyPy-style borrowed loop values,
with original real frames retained. It is not a second emitter or frontend.

`borrow_guards=True` borrows only source function/code weakref targets during the
GIL-held callback-free entry check. The active frame is their lifetime support.
Borrowed values do not survive the body call, and handle/executable owner pinning
remains unchanged. The local implementation audit is RUNTIME-REVIEW.md; independent peer review
is requested on merge, so this remains an experimental opt-in.15tests first
failed on unknown options;79affected passed, then108final affected passed after
integration, including an added executed-cache/source-death regression.

Two separate atomic development timing holds used3rotated fresh-process rounds
each;3x100000warmups, minimum of5x100000samples per helper/depth, counters off with
separate counted-native probes. Foreign correctness processes were active in
both holds. The second is the one required disturbed repeat, not an acceptance
cohort with machine exclusivity. All helper results preserved exact identity.
PyPy uses the original helper AST bodies with portable Cell/Program holders;
CPython/fork use actual heap._find and heap._Program.canon. The spike is the
existing claude-spike-native-floor C implementation built against the fork.

Repeat medians in ns/call, including the calling loop:

| case | stock off | stock on | generic fork | specialized | specialized+borrow | spike | warm PyPy |
|---|---:|---:|---:|---:|---:|---:|---:|
|find0|26.83|18.51|55.15|38.22|34.92|20.34|0.60|
|canon0|44.85|24.96|72.61|48.30|45.27|27.42|1.58|
|find4|53.24|47.52|221.11|41.98|43.39|26.17|14.17|
|canon4|124.74|118.53|325.52|91.52|73.99|52.90|49.32|
|find64|595.56|333.93|2693.66|96.94|97.47|198.68|63.17|
|canon64|1565.49|1125.11|4094.68|687.36|578.89|387.60|376.54|
|identity|20.43|15.73|39.56|36.62|40.28|20.89|2.04|

The specialized path beats stock JIT-on in all6pairs for find4 and canon4,
with initial/repeat median paired ratios0.830/0.883 and0.673/0.687 respectively.
Against the generic fork, repeat ratios are about0.190and0.281: the new facade
now reaches the already reviewed fast bodies instead of always choosing generic.
Adding borrowed guards to specialization helps canon4: median paired combined/
specialized is0.821initial/0.812repeat. Its find4 change is unresolved; no blanket
claim is made for borrowing on other bodies. Borrowing without specialization
also remains unresolved as a general speed rule. The combined path wins against
stock JIT-on on the traversals, but depth0 and identity remain slower. There is
no automatic installation or new measured default pool. Warm PyPy still wins.
Reach is2actual compiler helpers at3depths each, with identity as a negative
control. No49-workload reach or whole-application speed claim is made. The raw
receipts contain all paired samples, counted entries and source hashes.

The accepted CPython binary remains57d676b, PGO and27modules/5176tests PASS
(181skips), JIT-on optimizer/opcache79PASS, uninstalled bench2geo0.971
(baseline1.005), typed1M squares35.72/stock51.65/PyPy2.67ms. No retiming of
an unchanged interpreter is needed for these clone-only opt-in adapters.
The final bounded differentials and full warm commit gate are recorded below
when complete. No new downloads, global installations, system changes or push.

Tagged numeric values are the next candidate; TAGGED-PLAN.md is a concrete
handover request. Existing numeric stack tags are not valid Python object-slot
values. New tags must stay in SSA and materialize at observation/error/yield
boundaries. S91 limits shared lowerer edits to its async flag, so this subsequent
numeric hook is not implemented without its separate ownership handover.


Reproduce the local comparator with the fork interpreter and
`fork-study/build_spike.py`, then run `run_runtime.py <receipt.json> <stock>
<fork> <pypy>`. The comparator builder stages a relative source copy only inside
the ignored runtime-spike folder. The first manual build used an absolute
reference path and setuptools unexpectedly placed3temporary obj/lib/exp files
beside that reference; those exact newly created files were removed. No reference
source was edited. The failed wrong-working-directory adapter build also created
only empty directories, which were verified and removed nonrecursively.

Final frozen gate: {'passed': 4119, 'failed': 0, 'errors': 0, 'skipped': 0, 'xfailed': 5, 'deselected': 272, 'subtests passed': 129},245files/24bounded chunks,585.588s with2below-normal workers,0failures/errors. Bounded differentials:164000generator cases/530087steps/469205native calls plus130000async cases/910359steps/168193native calls,0mismatches. Fresh precommit CPython slice:27modules/5176run/181skip,0failures. Both flags remain explicit/experimental pending the single independent peer review; default installed0. Tagged numeric handover remains a decision in REQUESTS.

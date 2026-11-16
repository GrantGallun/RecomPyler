# Fork native-frame backend

The explicit fork backend uses canonical `builder.build` and `lower_llvm.lower`
real-frame slices. It installs through `PyUnstable_RPCode_SetNative` in the owned
CPython fork; it does not change the stock installer. The source function,
argument binder, code object, generator/coroutine object and observable frame
remain CPython objects. It needs the release GIL-enabled 3.14.4 fork with JIT off.

Build the existing local providers with the fork, then run
`python tools/build_ir_fork_entry.py`. Use
`from recompyler.ir.fork_entry import prepare_function, install_function, stats`.
`prepare_function(fn)` never invokes the source. `install_function(fn)` explicitly
forces isolated correctness/measurement installation. Retain the returned handle;
`handle.close()` detaches it. Nothing is deployed automatically. `count=True`
enables diagnostics; counters are off by default. Ordinary OSR is opt-in through
`include_osr=True`; `start=False` admits only backedge dispatch. It runs from the
original loop target without replaying the effect prefix.

Every original RESUME gets its own LLVM owner. The adapter consumes the canonical
saved stack and continuation PC, then performs in-tree native RETURN/YIELD
bookkeeping. SEND/delegation remains with CPython; the next original RESUME can
enter LLVM again. Throw/close/error handling and new observers return to the
original interpreter at the original PC, retaining traceback/frame ownership.
Weak source references and executable-only keepalives permit immediate source
collection and safe close/replacement while a native body is active.

Verification before the peer integration merge:49 affected tests pass. A bounded
60-second differential run compared124,000 cases/401,279 protocol steps against
stock, with355,125 counted native calls and0 mismatches. This consumes the fork's
committed `rp/fuzz_native.py` oracle rather than copying it. The single scoped
adapter review found no concrete wrong result, crash or build error. A zero
observer pointer initially returned NULL without an exception; its literal RED
now passes with a ValueError before publication. Finalizer/tracing assertions
were corrected only after stock/plain-fork/native-fork agreed; `oracle_cases.py`
retains that independent comparison.

Async coroutine and async-generator later-RESUME lowering currently fails the
canonical first-prefix-only guard. Two literal REDs in `test_async_resume.py`
are outside the accepted tests directory until owner17 lands or hands over the
requested `allow_async_resume=False` contract. No fabricated code flags, duplicate
frontend, source copying or shared emitter edits are used to bypass that guard.
S81 step4 remains incomplete while it is outstanding. Independent legal first-
RESUME checks pass2/2 after the peer merge: native wrapped async yield plus
aclose/finally, and coroutine SEND handoff with no prefix replay. These use
the unmodified canonical first-slice contract; they do not claim later native
async resume.

The first locked development cohort used3 rotated fresh-process rounds,
3 warmups, then the minimum of5 samples. Counters were off during timing;
separate counted probes demonstrated actual LLVM entries. Exact int results
matched across stock JIT-off/on, fork JIT-off/on, fork IR, typed demo and warm PyPy.
Other runs had correctness workers alive. These three portable workloads use
the generic IR lowering, without the canonical optional structure specialization.

| workload | stock off ms | stock on ms | fork off ms | fork on ms | fork IR ms | typed demo ms | PyPy ms |
|---|---:|---:|---:|---:|---:|---:|---:|
|200000 identity calls|6.471|4.950|6.132|4.820|12.846|n/a|0.108|
|100000 arithmetic iterations|4.089|3.092|4.245|3.196|11.969|n/a|0.057|
|100000 squares yields|7.040|7.390|6.787|6.868|17.858|4.878|0.409|

Median paired IR/stock-off ratios:2.056,3.084,2.617. IR/stock-on ratios:
2.634,3.872,2.557. This is a measured failure of profitability, not an accepted
speedup or automatic installation. The typed demo remains a separate specialization
bound; warm PyPy is substantially faster. The initial raw receipt is retained in
`fork-study/bench-entry-initial.json`; the harness reproduces the cohort
under the shared TIMING.lock protocol. The larger accepted typed-demo benchmark
is recorded in `cpython-rp/rp/NATIVE.md`.

The integrated warm fast gate on local integration6cec9efa passed4,058 tests,
129 subtests,5 expected failures and267 slow deselections;0 failures/errors.
After the initial3-worker memory failures, the same complete240-file fast
suite ran in21 serial fresh-process batches with persistent per-clone caches,
below normal,1 correctness worker,1,066.433s. The isolated cached-bitcode
case passed2/2. Foreign snapshot Git processes were consuming about69GiB;
none were touched and no system settings were changed.

The post-merge bounded differential retry passes190,000 cases/613,863 steps
with543,275 counted native calls and0 mismatches. The first retry could not
initialize the stock worker DLL under the same memory pressure; it produced
no correctness verdict. The successful run followed the completed gate.
Async handover remains pending.
The proposed async edit is concrete in async-opt-in-proposed.diff, unapplied.
The shared lowerer and stock entry remain unchanged.

The one required disturbed development repeat completed under a separate
atomic lock after owned correctness workers exited; five foreign test-related
Python processes were visible. Median paired IR/stock-off ratios: 1.841, 2.808, 2.330.
IR/stock-on ratios: 2.479, 3.253, 2.262. This confirms failure
of profitability, with no default installation. Raw receipt is retained in
bench-entry-repeat.json. No further timing repeat, review or fuzz is required
without new source changes or a concrete failure.


| repeat workload | stock off ms | stock on ms | fork off ms | fork on ms | fork IR ms | typed demo ms | PyPy ms |
|---|---:|---:|---:|---:|---:|---:|---:|
|200000 identity calls|3.789|2.851|3.680|2.739|7.037|n/a|0.065|
|100000 arithmetic iterations|2.267|1.940|2.307|1.897|6.312|n/a|0.030|
|100000 squares yields|4.108|4.125|3.842|3.948|9.491|2.922|0.276|

S81 steps1-3 stay accepted at fork57d676b: JIT-capable/default-off PGO
build passes; CPython27-module slice5,176PASS/181skip plus JIT-on79PASS;
uninstalled bench2 geomean0.971 (baseline1.005). Accepted1M typed-demo
repeat35.72ms versus stock51.65/forkplain45.93/PyPy2.67. This backend
commit is the verified ordinary/generator portion of step4, not complete
async integration or step5. Later async RESUME needs the S79 ownership
handover or explicit user override; four prepared protocol regressions
remain outside the accepted test set until that concrete opt-in is applied.


S91 supersedes the pending async handover above. The exact proposed flag was
applied after12 literal failures/1 default-refusal pass. The accepted test file
is tests/test_ir_fork_async.py: exact bool/no truthiness, existing-frame/fork
requirements, stock defaults, coroutine await/send/throw/finally, repeated awaits,
asyncgen wrapped yields/asend/aclose and mixed await/yield. One counter assertion
was corrected: canonical SEND returns to CPython, so the coroutine result may be
interpreted even though its later RESUME was counted native. No opcode or SEND
lowering changed. Independent stock checks retain first-prefix admission and
reject later resumes both by default and with the fork-only flag.
Postintegrationb80ab9b3 and local provider rebuild:63 affected fast tests pass;
all19 async entry/lowering tests pass including JIT-on subprocess cases. A new
60-second differential compares178000async cases/1246477protocol steps with
229856counted native calls and0mismatches, including send/throw/close/asend/
athrow/aclose, original frame locals/line, exception/finally order and exact
numeric types/values. The unchanged PGO fork passes27CPython modules/5176tests
(181skips). The complete warm fast gate is pending. Wave17's S91 owner review
is due on merge; the previous backend review is not repeated.

S91 final complete warm fast gate: {'passed': 4095, 'failed': 0, 'errors': 0, 'skipped': 0, 'xfailed': 5, 'deselected': 269, 'subtests passed': 129},244files/21serial batches,794.688s,0failures/errors. No source changed during the gate. S81step4 coroutine/asyncgen resume integration is complete; SEND remains CPython delegation at each native boundary. The next experiments consume canonical reviewed specializations only.

# wave16-inplace status report

**Run still open at the S37 steering boundary; this is a recovery/status report, not DONE or acceptance of Steps 2?4.**

The last complete ten-pair whole-call kernel comparison is checkpoint49, carried forward explicitly under S37.3. These are the recorded depth/control and integrated sources from that cohort, not a new Step2 result:

| Kernel | Depth/control ms | Integrated ms | Change |
|---|---:|---:|---:|
| barnes_hut | 32.50365 | 33.33150 | +2.547% |
| fannkuch | 12.81935 | 12.79390 | -0.199% |
| scimark | 1.38415 | 1.40535 | +1.532% |
| raytrace | 2.83640 | 2.83450 | -0.067% |

Source: [checkpoint49 paired analysis](inplace/step0-final-ten-v1/paired-analysis.json). Barnes +2.5% and FFT +1.5% remain the named Step4 lifetime/allocation guard targets. Fannkuch and raytrace paired changes were unresolved. No current direct-access whole-call or deployed-region result exists; the six-region current captured / verified / deployed counts and the 33-program twenty-iteration selection have not been remeasured. The historical selection baseline is 2/33 programs and is not relabelled as current deployment.

## Recovery and accepted steps

- Protective WIP commit `066589e4` preserves the entire prior uncommitted tree. The interrupted checkpoint60 union is excluded and its directory is not reused.
- Accepted Step0 commit `fd154095`: fresh union 1257 tests/131 subtests, one three-pair native-shape remeasure. Barnes differences -2.1540/-0.0084/-1.6204 ms consistently recover over half the earlier regression, so native shapes stay by S37.2. FFT differences +0.0341/+0.0126/+0.0008 ms remain adverse. No further guard variant or remeasure.
- Step0 startup evidence remains checkpoint43: integrated/coverage 0.97480 chaos and 0.95574 Richards, 20 AOT calls each, no regeneration, as S37 directs.
- Step1 commit `8128c4da`: complete per-region bound, named other components, warm/cold separation, observer-on/off exact behavior, and dominance checks. See [the full component tables](inplace/bounds/STEP1-BOUND.md). Trivial complete call 7.673212 us versus Python 0.055112 us.

## Component status

| Component / scope | Before | After Steps2?4 | Status |
|---|---:|---:|---|
| Barnes warm load | 93.62625 us/call | not measured | live direct access inactive |
| Barnes warm writeback | 32.09075 us/call | not measured | journal inactive |
| raytrace warm load | 117.375 us/call | not measured | live direct access inactive |
| raytrace warm writeback | 439.575 us/call | not measured | journal inactive |
| transform_point first lookup | 3504 us (later 3.6?4.2) | not measured | preparation target |
| create_gc_cycles result conversion | 9040.75 us/instrumented attempt | not measured | new-output allocation/observation target |
| Trivial complete compiled call | 7.673212 us | not measured | target below Python 0.055112 us |

The held-out largest comparable buckets are create_gc_cycles result 9040.75 us, Task.qpkt lookup 2701.8125 us and DeviceTask.fn lookup 1033.85 us. Input direct access does not remove creation of a new output graph. Cold raytrace lookup and FFT observer bookkeeping are not removable production-cost estimates. Before values come from their explicitly separate frozen contexts; they cannot be added to independently timed complete calls.

## Step2 foundation, still open

The implementation now includes primitive effect summaries, recursive union fixed points, canonical aliases, conservative topology invalidation, backward numeric identity demand, and a conservative bridge from real compiler types. A shared no-NRT LLVM adapter actually invokes native code through owned test buffers, returns checked/static error statuses before Python boxing, preserves F/I aliasing, retains linked environments, and rejects unaudited intrinsics/dynamic globals. Global constructor escape facts are weak on class and init dependencies.

One independent review supplied fail-first topology, identity-cycle, constructor, primitive-ownership and environment counterexamples. Final focused result: 169 passed, including existing R7/R8/escape controls and the unchanged monitor file. The full union attempt is excluded: 1304 passed/131 subtests passed, one existing monitor timing-ratio assertion failed (library 0.001462103 s versus required 5*self 0.002405220 s). Its later focused pass does not replace a passing full union, and the full attempt predates the final metadata validation. No full-suite pass on the final foundation is claimed. This does not establish a live object certificate. See [review and limits](inplace/step2-foundation-review.md).

Still required: typed checked-op/source/CFG identity binding through R8 and calls; complete weak persistent descriptors; installed-header fresh C walk and strong-pin lifecycle; direct load lowering; token-aware original box materialization; actual native/cleanup accounting; saved-AOT capsules and no-Numba restoration. No direct counters, reach, half-bound achievement or performance gain are claimed. Step3 cannot publish speculative stores without that callback-free native interval and token-aware journal. Step4 has not been implemented or accepted.

At checkpoints67?68 the run requests costed scope/order steering under S37.4 rather than extending a no-gain subproblem indefinitely. [The request](inplace/STEP2-STEERING-REQUEST.md) names measured test cost and remaining implementation. Union verification and preservation continue independently while direction is pending. A final report must replace these pending fields and add DONE only when the authorized closure is actually reached.

## Remaining steps and named soundness work

Step3 is open, not rejected. The typed undo journal needs slot identity and alias-canonical first-store records; original references must survive until commit, restoration must run before Python error/replay, and unrelated pins must be released before observable allocation. Overflow, bounds, exception, allocation and recursion exits must exercise real partial stores. Without the Step2 C interval and identity/token lowering, a Python finally block would allow observers to see speculative state and cannot implement this contract. No such substitute was installed.

Step4 source inspection finds that `_Gen.call` reads `top[2]` only on checked recursive edges, while `Region.attempt` scans every Python frame on every call. A complete acyclic graph can therefore justify removing that scan; its source proof and regression cases still need implementation/review/timing under the chosen order. Other controls must follow actual emitted uses, not a blanket zeroing-removal assumption. The prepared runtime cache is already accepted startup work and does not prove that per-context Task.qpkt preparation has disappeared.

For create_gc_cycles, native output allocation needs source-ordered observation/safepoints and an exact continuation after visible progress. Bulk graph reconstruction at the end changes allocation/GC observation and cannot be relabelled direct output. The detailed route and counterexamples are in `inplace/task2-preparation/future-step4.md`; no source-ordered allocation or continuation engine has been built. The 9 ms result bucket remains an explicit target, not an achieved saving.

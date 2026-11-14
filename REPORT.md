# wave16-inplace status report

**The private flat candidate f8a2177f cuts measured spectral_norm 20-loop time from 0.557s to 0.345s and FFT from 0.0288s to 0.0249s. Default deployment is unchanged.**

| New target,20 loops | Current Lifted s | Flat s | Measured change |
|---|---:|---:|---:|
| spectral_norm | 0.5567295 | 0.3445062 | -38.1% |
| FFT | 0.0287759 | 0.0249037 | -13.5% |

One alternating three-pair development cohort with overlapping peer workloads; exact104,000/2,000 boundary traces and zero fallback. Native argument-shape selection removes most Python shape work; complete calls are 3.25/3.19us for the spectral parts and10.14/10.72us for FFT transform/inverse, below their Python calls. The synthetic one-item entry remains3.17us versus0.056us Python. Full suite2668passed/131subtests/2expected xfails; ten-minute shared fuzz159270checked/0wrong. [Full result](inplace/S56-FLAT-RESULT.md), [raw output](inplace/s56-native-shape-three-pair.txt), [known gaps](KNOWN-GAPS.md).

Private JIT only: default/AOT routing, fields, list-reference stores and4b remain open. Default-route report after preceding f28c7bb2:243native/773declined/0wrong/0crash matrix;194captured/60verified complete-native functions of375. Last accepted deployment remains2/33programs; [count report](inplace/S56-DEFAULT-COUNTS.md). Array members are next, with original Array2D helpers still refused by shared source binding and assigned S57.

## Historical default-route comparison

The last complete ten-pair whole-call kernel comparison is checkpoint49, carried forward explicitly under S37.3. These are the recorded depth/control and integrated sources from that cohort, not a new Step2 result:

| Kernel | Depth/control ms | Integrated ms | Change |
|---|---:|---:|---:|
| barnes_hut | 32.50365 | 33.33150 | +2.547% |
| fannkuch | 12.81935 | 12.79390 | -0.199% |
| scimark | 1.38415 | 1.40535 | +1.532% |
| raytrace | 2.83640 | 2.83450 | -0.067% |

Source: [checkpoint49 paired analysis](inplace/step0-final-ten-v1/paired-analysis.json). Barnes +2.5% and FFT +1.5% remain the named Step4 lifetime/allocation guard targets. Fannkuch and raytrace paired changes were unresolved. Default Region direct access remains inactive; the private flat result above is separate. The complete partial-Step4a33-program normal20-loop selection reports2022captured/100verified/2deployed regions and2/33programs deploying, unchanged from2baseline;40savedAOT completions pass independent audits and exact behavior checks. This is current selection evidence, not final direct-access acceptance. See [complete receipt](inplace/s43-selection-full33-v1/complete.json) and [summary](inplace/S43-SELECTION.json).

## Resume verification after S49

The accepted native integer-set capability90567278 is merged as4b777eaf. Its source-sealed union completed2457tests/131subtests with2expected xfails; the unchanged source/test/helper manifests were reverified on resume.

The revised numeric contract requires exact builtin int/float/complex type/value, including float bits, and exempts numeric-box identity only. The original sixteen int/float value cases pass on frozen0ef65037 and merged source, strengthened to require an actual successful CPUDispatcher call on every first/warm call and no fallback. Source/test/helper seals and independent review are in [resume review](inplace/S49-RESUME-REVIEW.md) and [native baseline receipt](inplace/correctness/s49-native-baseline-v2/gate.json).

A new independent-review witness exposed incorrect mixed numeric/dict-or-set identity: `0 is {1:2}` compiled asTrue by comparing the payload to arena handle0. The precise typed correction emits the proven type result after evaluating operands; numeric-vs-numeric identity observations remain declined. Expanded fail-first gate16failed/37passed becomes69focused passes including exact numeric values, BOOL/None/subclass identity, MIXED/special floats, effects/exceptions and chains. Complex controls verify interface type/component bits, with no native-complex claim. Full changed-source union passes2526tests/131subtests with2expected xfails; source/tests/harness seals are unchanged. The five-line correction has independent final review and is accepted as a correctness fix, with no performance claim.

Direct-access preparation is rebased in [S46 resume preparation](inplace/S46-RESUME-PREPARATION.md). Its new ordinary local-class witnesses distinguish persistent cache retention after successful compilation from a reached `__class__` closure's initial eligibility refusal. One separate actual-executable lifetime control passes for a simple reader, without certifying every native owner graph. None of these results is a direct-call, journal or performance gain. S46's fresh ten-region pass and its one required disturbed repeat both complete,160successful observed calls. The descriptive component ranges and every named other phase are in [S46 bound](inplace/S46-TEN-BOUND.md); observer overhead, dispatcher/boxing and peer correctness disturbance remain explicit.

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

## S41 fixed-cost progress (checkpoints69?74)

The earlier fixed-cost snapshot has one complete three-pair development comparison, with exact results/types, zero fallback, real compiled dispatchers and a separate untimed three-entry dispatch audit in each child. Source/helper manifests and all child-receipt hashes remain unchanged. This snapshot predates retained alternating-variant lookup and is not final acceptance.

| Complete warmed call | Before us | Initial rules us | Change | Python us (after) |
|---|---:|---:|---:|---:|
| One field read/comparison | 7.059526 | 5.806244 | -17.8% | 0.029102 |
| Scalar arithmetic | 4.710888 | 1.964356 | -58.3% | 0.024444 |

Evidence: [development receipt](inplace/logs/s41-fixed-development-v1.receipt.json), [raw pairs/source manifests](inplace/s41-fixed-development-v1/complete.json). Both miss the well-under1us target and remain much slower than Python. No kernel recovery or new deployment count is claimed.

Rules remove graph loading for primitive-only acyclic checked graphs, frame scans for acyclic graphs, unloader/writeback for proven readonly primitive results, and RNG export when no generated operation uses it. Missing proof stays conservative in authenticated prepared restoration. The reviewed retained-variant rule reuses already retained Programs with fresh load and live guards, current dictionary membership, bounded weak references, and ordinary resolver behavior for overrides or misses. It does not remove first-ever preparation or output-graph reconstruction.

The initial full union passes1329tests/131subtests. Retained-variant focused compatibility passes152tests; identity/checked-overflow controls pass12tests. The final exact-source union passes1342tests/131subtests; its fresh four-kernel build completes in165.469s with source/artifact manifests pinned. Independent review and fail-first evidence: [review](inplace/S41-REVIEW.md), [design](inplace/S41-FIXED-COSTS.md). Invalid/incomplete directories are excluded and never reused.

S41.6 is answered: the unchanged monitor assertion passes alone three times on accepted Step0 and three times on current source. Under the steering rule, the earlier failure is pre-existing timing sensitivity; no assertion/threshold changed. The final current-source union passes1342tests/131subtests; source/tests/harness manifests remain unchanged. Final whole-Step4 trivial/six-region/four-kernel/33-program acceptance remains pending.

## S43 native-entry direction and partial Step4a

S43 requests one remaining scalar/field component pass and a genuine C vectorcall entry if the floor is Python wrapper work. [The one pass](inplace/S43-BOUND.md) finds ordinary scalar2.295726us and field6.087000us in its own diagnostic context; scalar attempt1.957836us, helper1.709802us, dispatcher-call envelope0.378582us and guards-only0.128622us are separate descriptive envelopes. All128 observed calls in each case reconcile exact native status0/JIT/outer completions. Scope overhead is retained and cannot be added/subtracted from ordinary latency.

The native public callable, raw JIT/AOT entry and independent C completion audit require more than about3hours of implementation. S43.5 therefore directs a commit of the reviewed current fixed-cost rules as **partial Step4a**, followed by unchanged33-program deployment selection before building **Step4b native entry**. This accepts the bounded current mechanisms; it does not accept the whole Step4 or waive its sub1us/kernel/deployment criteria. Field input conversion is explicitly Step2 underS43.4. Accepted partial Step4a commit is0ef65037. Both smoke rows complete, and the full33cohort finishes with2programs/2regions deploying: chaos and richards_super,20AOT each. S46 therefore reorders Steps2/3 beforeStep4b: even subtracting5us from all98verified-but-not-deployed complete calls predicts no extra region faster than Python. This subtraction is a model, not a measured direct-access gain; the ten named larger object-graph regions must receive a component bound and complete-call acceptance.

## Step2 foundation, still open

The implementation now includes primitive effect summaries, recursive union fixed points, canonical aliases, conservative topology invalidation, backward numeric identity demand, and a conservative bridge from real compiler types. A shared no-NRT LLVM adapter actually invokes native code through owned test buffers, returns checked/static error statuses before Python boxing, preserves F/I aliasing, retains linked environments, and rejects unaudited intrinsics/dynamic globals. Global constructor escape facts are weak on class and init dependencies.

One independent review supplied fail-first topology, identity-cycle, constructor, primitive-ownership and environment counterexamples. Final focused result: 169 passed, including existing R7/R8/escape controls and the unchanged monitor file. The full union attempt is excluded: 1304 passed/131 subtests passed, one existing monitor timing-ratio assertion failed (library 0.001462103 s versus required 5*self 0.002405220 s). Its later focused pass does not replace a passing full union, and the full attempt predates the final metadata validation. No full-suite pass on the final foundation is claimed. This does not establish a live object certificate. See [review and limits](inplace/step2-foundation-review.md).

Still required: typed checked-op/source/CFG identity binding through R8 and calls; complete weak persistent descriptors; installed-header fresh C walk and strong-pin lifecycle; direct load lowering; token-aware original box materialization; actual native/cleanup accounting; saved-AOT capsules and no-Numba restoration. No direct counters, reach, half-bound achievement or performance gain are claimed. Step3 cannot publish speculative stores without that callback-free native interval and token-aware journal. Step4 has reviewed fixed-cost rules and a measured initial gain, with acceptance still pending as described above.

At checkpoints67?68 the run requests costed scope/order steering under S37.4 rather than extending a no-gain subproblem indefinitely. [The request](inplace/STEP2-STEERING-REQUEST.md) names measured test cost and remaining implementation. Union verification and preservation continue independently while direction is pending. A final report must replace these pending fields and add DONE only when the authorized closure is actually reached.

## Remaining steps and named soundness work

Step3 is open, not rejected. The typed undo journal needs slot identity and alias-canonical first-store records; original references must survive until commit, restoration must run before Python error/replay, and unrelated pins must be released before observable allocation. Overflow, bounds, exception, allocation and recursion exits must exercise real partial stores. Without the Step2 C interval and identity/token lowering, a Python finally block would allow observers to see speculative state and cannot implement this contract. No such substitute was installed.

Step4 source inspection finds that `_Gen.call` reads `top[2]` only on checked recursive edges, while `Region.attempt` scans every Python frame on every call. A complete acyclic graph can therefore justify removing that scan; its source proof and regression cases still need implementation/review/timing under the chosen order. Other controls must follow actual emitted uses, not a blanket zeroing-removal assumption. The prepared runtime cache is already accepted startup work and does not prove that per-context Task.qpkt preparation has disappeared.

For create_gc_cycles, native output allocation needs source-ordered observation/safepoints and an exact continuation after visible progress. Bulk graph reconstruction at the end changes allocation/GC observation and cannot be relabelled direct output. The detailed route and counterexamples are in `inplace/task2-preparation/future-step4.md`; no source-ordered allocation or continuation engine has been built. The 9 ms result bucket remains an explicit target, not an achieved saving.

## S46 continuation and open counterexamples

The required90567278 integration and union are complete. The complete ten-region diagnostic is S46-TEN-BOUND.md; the subsequent S55 cost table supersedes any conversion-only implementation projection. Step2/3 acceptance adds allten complete-call times and one33-program selection against2regions/2programs; final ten-pair four-kernel recovery remains.

[Reviewed native-entry preparation](inplace/S43-NATIVE-ENTRY-PLAN.md) is parked for afterSteps2/3. The fail-first identity file exposes12failures/3passes on4a, including returned numeric input/constant boxes and a mixed-origin branch; callable controls expose2expected missing-entry failures/12passes including raw adapter controls. They are preserved in inplace/step4b-preparation with the locked red receipts, excluded from passing-suite claims, and remain open correctness obligations for identity/token handling and final acceptance. No native C-entry product code has been written.

## Completed S46 capability integration

Accepted90567278 and ancestry are merged as4b777eaf after the2457-test/131-subtest union and independent review. Its effective runtime changes are lift.py/profiler.py and set regressions; no direct path activated. The later reviewed identity correction939570e4 passes2526tests. The current provenance integration passes2577tests/131subtests with2expected xfails on frozen source/tests/harness and an11-file immutable corpus; all seals independently verify.


## Completed shared provenance integration

Accepted shared source analysis0b8ffc2d is integrated for Steps2/3 consumption. The module supplies conservative original-source owner/escape facts and returns unknown where proof is absent; it activates no direct path. Its51focused tests and122corpus queries (17proved/105refused in peer acceptance) are verified separately from product execution. Current integration union:2577passed,131subtests,2expected xfails; source/tests/harness and the selected11-file corpus all retain their frozen hashes. Physical cell roots, layout validity, observer-safe journals and R8 transfer certificates remain consumer work. See inplace/S46-RESUME-PREPARATION.md.


## S55 design budget and unresolved work

The [per-region budget](inplace/S55-ENTRY-BUDGET.md) estimates the conversion-only design after granting zero load/write-back and excluding observer bookkeeping while retaining every other observed component. None of ten estimates is below its prior Python time: Task.qpkt127.63?162.19us against59.54us, HandlerTask.fn122.37?129.19us against12.81us. These are conservative provisional estimates with retained timers, not measured savings or a lower-bound proof. No cost is invented for the unbuilt C runtime.

The [revised direct design](inplace/S46-DIRECT-DESIGN.md) specifies demand-based first-touch guards, shallow variant selection and returned-owner mapping instead of full reachable-graph entry work. Existing Task.qpkt/Task.runTask samples try1to4loads/guards; the single-attempt DeviceTask.fn still has9us of lookup, so repeated variants do not explain all of other. S55.3 requires a steering request with this table before product edits; the request asks to bound the demand-based entry/result-owner prototype and revise projections before activation. Step4b alone cannot remove the remaining large controls.

Shared provenance consumption exposes a concrete prerequisite: eight original method bodies fail source binding on the accepted layer. The actual Task.qpkt comparison differs only in CPython3.14 CO_METHOD; six executed positive method queries fail and a central-owner request is in root REQUESTS.md. Current corpus collectors do not execute class-method metadata automatically, so the separate red tests are the executed evidence. This does not invalidate conservative layer refusal or authorize a private solver.

S53 adds exact array.array d member buffer export/pin/release and scimark SOR20-loop acceptance after object-field work. Reused installed-Numba borrowing passes; seven product prerequisites remain red and the Python resize-callback control passes. No product buffer or native-rollback success is claimed. S54's future interpreter calls require commit/release before callbacks and fresh first-touch validation after; effectful post-call misses need continuation deopt, never replay of committed effects.

Direct execution, journal/rollback, buffer runtime/SOR acceptance, Step4b, ten-region retiming, the next33-program selection and final ten-pair kernel acceptance all remain open. No new deployment or kernel speedup is reported.

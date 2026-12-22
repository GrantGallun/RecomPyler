# RecomPyler native execution goal

Expand the set of Python applications that run entirely in native code after planning. Optimize both new and already-supported paths across application and local package boundaries. Preserve strict Python behavior, independent application state, checked cache reuse and one-shot fallback. Share mechanisms across the engine. Never match benchmark names, fixed input sizes or expected outputs.

## Starting evidence

The initial build in `.cache/expand/final` ran 26 of 159 applications entirely in the worker after planning and matched 477 outputs, 168 function records and 114 checks. The other 133 used Python children. Native hits inside a child count separately. The independent package tests cover cases absent from that corpus. Read the newest checkpoint in `../RecomPyler-CLI-Handoff.md`, the relevant parts of `RULES.md` and `docs/ARCHITECTURE.md`, and the current working tree before editing.

## Work queue

1. Prove immutable sequence ownership, aliasing and lifetime through construction, local storage, calls and consumption. Start by evaluating a fresh tuple built from a range. Exercise both mutation attempts and valid reads. Include variants outside the corpus.
2. Extend safe generator consumption and reduction using the same representation and guards. Test lazy evaluation, order, exceptions, captured variables and partial consumption against CPython.
3. Handle interleaved module setup and definitions where binding and effect analysis permits. Exercise rebinding, initialization order, argument failures and cross-package invalidation.
4. Reassess remaining declines and already-native costs from evidence after each change. Choose work based on general applicability, measured benefit and correctness. Reorder this queue when evidence warrants it.

## Completion and resumption

Each run should implement and verify a coherent increment or record the concrete reason it cannot proceed. Use parallel agents for independent work. The lead makes integration decisions and runs the build once. Avoid concurrent writers or builds. Preserve unrelated edits, existing baselines and source fixtures. Use a fresh sibling directory under `.cache` for each candidate and separate caches for baseline and candidate. Never build over a verified release.

Before advancing the baseline, run targeted differential tests with independent variants and negative cases, both launch modes, package and isolation tests, and the full application and function audits. Verify actual results, route membership and all checks. A printed failure may not set an error exit code. Recheck changes to existing behavior against CPython. Keep cold startup, warm resident timing and fallback timing separate. Record the latest verified build, evidence, rejected hypotheses, work in progress and next concrete step in the handoff.

Finish this goal once immutable sequence handling, generator consumption and interleaved setup each have a verified reusable implementation or a documented specific limitation supported by experiments, and the integrated release passes the correctness checks. Report remaining unsupported cases and measured gains honestly. A fully native application count is a diagnostic, never a reason to weaken semantics.

## Completed checkpoint

The three implementation areas passed the [integrated release checks](NATIVE-SEQUENCES-2026-12-17.md). The baseline is now `.cache/immutable/final` with 38 resident applications. See the latest handoff for remaining limitations.

## Closed scopes and scans

The [follow-up release](NATIVE-SCOPES-2026-12-17.md) completed closed scope handling, typed products, borrowed windows, package re-exports and signed numeric scans. Use `.cache/traversal/final` and the 59 resident routes in `.cache/traversal/all_apps.json` for new comparisons. The reusable audit is `tools/kernel_lab/verify_native_release.py`. The next investigation is observable setup and identity-preserving representation for mixed results.

## Stable setup and native results

The [terminal sequence release](NATIVE-TERMINAL-2026-12-17.md) added setup forwarding, reverse iteration and owned numeric sequence output. It reached 64 resident applications in `.cache/terminal`.

## Helper returns and mixed containers

The [ownership release](NATIVE-OWNERSHIP-2026-12-17.md) extended helper returns to local consumers and fixed mixed containers, including shallow copies, known identities and linked helpers. It also corrected pending assignment values. The same 64 of 159 applications stayed resident in `.cache/owned`. In a separate set of 134 programs exercising these semantics, 70 reused native code, up from one.

## Loop lifetimes and first requests

The [loop lifetime release](NATIVE-LIFETIME-2026-12-17.md) under `.cache/lifetime` admitted named loop results and aliases whose reads finish before storage reuse. The pinned set retained all 64 resident applications. Independent loop probes rose from one to 40 of 110. Private planner imports and relocatable bytecode reduced first-request time, with a separate opt-in mode for pipe-only jobs.

## Live owners and shared proofs

The [live owner release](NATIVE-GENERATIONS-2026-12-17.md) is `.cache/shared`. The ownership control is `.cache/distinct`. A shared control-flow solver checks assignment and stale bindings. The engine can preserve multiple live generations and guard conditional reads. Fixed signatures, helper bindings, stream inputs and checked integer powers now have shared implementations. Keep [diagnostic programs](../tools/kernel_lab/semantic_routes.py) separate from the fixed application comparison. Continue measuring which programs are screened out, declined, installed and actually faster at each request size.

## Boolean values and cold publication

The [Boolean release](NATIVE-BOOLEANS-2026-12-17.md) in `.cache/boolean` fixes observable truth conversions and late eager exceptions, shares the capture solver and reuses verified files during a cold retry. Correct reuse rose from 22 to 156 of 206 independent Boolean programs.

## Application entry and stream ownership

The [application release](NATIVE-APPLICATION-2026-12-17.md) in `.cache/admission` accepts the same 42 of 72 generated computations in three driver contexts. It also preserves iterator ownership across rebindings and prevents replay in the hosted path. The fixed application set remains at 64 of 159. Fifteen more applications reach common lowering. Investigate where unsupported nested sequence representations and effects still block otherwise valid producers and consumers. Keep comparing stage transitions, cold costs and correct reuse separately.

## Nested sequence representations and first requests

The [nested release](NATIVE-NESTED-2026-12-17.md) in `.cache/nested` reuses the same 35 of 50 nested computations in all three contexts. Shared capture analysis accepts more interleaved definitions, and early declines can skip compiler loading. The fixed application set now reaches 65 of 159 with all prior resident programs retained. Next measure where dynamic ownership, row type changes and empty reductions require Python. Keep first-request timings separate from isolated planner savings and steady reuse.

## Row mutation, heterogeneous fields and startup

The [rows release](NATIVE-ROWS-2026-12-18.md) in `.cache/rows` retains 65 of 159 resident applications and reuses 91 of 207 generated mutation and field programs. Loop, helper and comprehension paths share checked row projections. The binder and linker share lexical scope analysis. Startup can skip warning machinery in a clean bundled interpreter. Next investigate row resizing with surviving aliases, runtime field selection and the work before Python entry. Preserve ownership, error order and the distinction between one request and steady reuse.

## Dynamic rows, runtime field selection and planner imports

The [dynamic release](NATIVE-DYNAMIC-2026-12-18.md) in `.cache/dynamic` retains 65 of 159 resident applications. The new generated suites gained 493 reusable programs with no losses. First-request savings were 0.825% overall with an interval spanning zero and 1.409% on applications with native reuse. The planner now shares syntax replacement and loads private parser helpers. Next separate worker readiness from startup before Python entry. Investigate a representation that avoids moving the entire suffix for frequent interior row edits and preserves snapshots and active aliases.

## Whole-program execution and startup

The [programs release](NATIVE-PROGRAMS-2026-12-18.md) in `.cache/programs` keeps 87 of 159 applications resident, including the previous 65. All 22 additions gained on repeated requests. Across 636 paired first requests with fresh workers and empty caches, the median paired savings were 0.019 ms with an interval spanning zero. The newly admitted group cost 2.53 ms more on the first request. Use a full panel including fallback when comparing execution cost. Keep programs that never reach reuse separate from compiled programs that become faster on later calls.

## Application setup and object handling

The [owners release](NATIVE-OWNERS-2026-12-18.md) in `.cache/owners` retains 87 of 159 panel programs. Independent object reuse increased from 30 to 104 of 191 with all 1,146 requests matching CPython. Standard-library precompilation improved startup on ten import examples. The full-panel first-request interval still crosses zero. Separate work before Python entry from module loading and planning when assessing the next change. Keep process containment and source validation intact. Measure unseen third-party applications independently of generated coverage.

## Ordered effects and worker startup

The [ordered release](NATIVE-ORDERED-2026-12-18.md) in `.cache/ordered` preserves every previous resident payload and admits 109 of 158 independent effects applications, up from 32. On the 77 additions, time through the second response improved in all 154 pairs. The first response cost an extra 2.24 ms at the paired median. The fixed panel stayed at 87 of 159. All nine third-party applications still ran through Python.

The worker now avoids a redundant source lookup on a provable cold miss. The dispatch step saved 0.241 ms in isolation. The full-panel first-request interval still includes zero. The [startup profiler](../tools/kernel_lab/profile_native_startup.py) separates Windows child launch, Python DLL load and interpreter startup. Preserve the hidden console by default. Measure the pipe-only option separately for applications that can accept the different console behavior. Next, track the common causes of late lowering failure and avoid unnecessary planning work when representation constraints already rule out a plan.

## Representation selection and early admission

The [layouts release](NATIVE-LAYOUTS-2026-12-18.md) in `.cache/layouts/final` preserves all 87 resident payloads on the 159-program panel. AST compilations fell from 294 to 166 and failed lowerings from 29 to 19. The full-panel first-request interval still includes zero. Independent numeric list reuse rose from 71 to 187 out of 234. On the 116 gains, cumulative savings through two responses were 26.85 ms at the paired median. All nine external applications still used Python.

Keep layout hints separate from write validation. Use the [planning profiler](../tools/kernel_lab/profile_native_planning.py) with `--require-retention` to check lost plans, then verify actual reuse independently. Next, investigate runtime selection between owners in heterogeneous rows and writes through helper arguments. Track time spent on successful plans that never reach reuse.

## Runtime owner selection and helper mutation

Use the [dispatch release](NATIVE-DISPATCH-2026-12-18.md) in `.cache/dispatch/final`. Fixed-panel reuse rose from 87 to 98 of 159 with all 87 old payloads unchanged. A separate owner matrix rose from 25 to 161 of 178. None of the nine external applications became resident. The full-panel first-response interval crosses zero. The common owner binding and write summaries improved coverage, while planner size grew by 463 normalized lines.

Check both plan and request retention with the [planning profiler](../tools/kernel_lab/profile_native_planning.py). Next, investigate helper arguments that cross conditional expressions, mixed reductions with CPython's exact arithmetic order and direct selection of fixed mixed fields. Keep exact output, error behavior and alias identity. Separate truly unused compilation from valid plans whose inputs did not reach reuse.

## Conditional arguments and mixed arithmetic

Use the [precise release](NATIVE-PRECISION-2026-12-19.md) in `.cache/precise/final`. Forward argument facts through branches and nested projections, preserve owner identity and distinguish Windows C long operands from the running subtotal. The frozen precision study rose from 70 to 160 of 180 reusable programs with all previously reused calls retained. The selection study rose from 197 to 209 of 234. The fixed panel stayed at 98 of 159. The nine external programs all used Python. The first request showed no improvement and the planner grew by 208 normalized lines.

Use `tools/kernel_lab/verify_native_release.py --serial` and run one job at a time for low memory use. Next investigate whether shared consumer requirements can replace repeated scans for fixed uses and avoid extra accumulator slots on proven homogeneous streams. Keep the Windows wide-operand probe and compare actual worker reuse on unchanged inputs.

## First requests and partial application coverage

Use [entry](NATIVE-ENTRY-2026-12-19.md) under `.cache/entry/final`. The 159-program panel retained 98 identical native plans. One of the nine original external applications newly reported 2,400 completed native calls. All nine still require Python. The import-focused first-request study saved 1.80 ms at the paired median. No general first-request improvement was established. Next separate startup, monitoring and useful native execution costs on real applications. Keep the serial verification option and measure worker residency and native completions independently.

## Foreground costs and native results in Python

Use the [foreground release](NATIVE-FOREGROUND-2026-12-19.md) as the next baseline. Preserve the 98 resident programs and track completed native calls separately. The nine external applications required 525 recorded monitoring events, down from 686. One application went from 2,400 to 14,250 reported native completions. The aggregate external first response was 2.9% slower. Investigate how a cold installer can distinguish work likely to recur from a one-shot computation. Include recipe publication costs and verify repeat calls with changed inputs. Keep source identities, fixture sizes and timing results out of compiler decisions.

## Fresh-process performance and cache publication

Use [callguard](NATIVE-CALL-COST-2026-12-19.md) under `.cache/callguard/final`. The default CLI across nine external programs measured 1.066x cold and 1.125x cached against stock, while the bundled interpreter alone measured 1.202x. On the twelve compute workloads the repeat process speedup was 3.44x. The new one-use policy saved 2.54 ms on small first responses and left the fixed first-request panel effectively flat. The 98 resident programs retained their plans.

Use [the process profiler](../tools/kernel_lab/profile_native_process.py) with ordinary launches as the primary comparison. Measure the time from process start to user code, identify which setup costs can be avoided, and charge background publication separately. Share evidence of useful work across training and foreground admission. Preserve retries for changing arguments. Verify output in a fresh process after the trainer exits, including expanded calls with non-tuple iterables. Run one job at a time and split large LLVM test selections across processes.

## Ordinary launch admission

Use [shortcalls](NATIVE-SHORT-CALLS-2026-12-19.md) under `.cache/shortcalls/final`. The same first-call and wrapper checks now run before synthetic training feedback in ordinary automatic launches. Three short inputs won 69 of 72 cold process pairs. Time before the first timestamp showed no clear improvement. All 98 resident plans were identical. The nine external applications measured 1.007× cold and 1.023× cached against callguard, still slower than stock in aggregate. Next isolate synthetic feedback on repeated and medium-sized loops. Compare the value of the trained entry against its actual publication cost and keep larger later calls eligible.

## Training a complete set of entries

Use [tripbatch](NATIVE-TRIP-BATCH-2026-12-19.md) under `.cache/tripbatch/final`. Synthetic feedback now stays separate until exit. A job can defer when every candidate has a small observed range and no real hot locations require training. The three short inputs won 36 of 36 cold pairs, and all larger controls retained training. The fixed 98 resident plans are unchanged. No external application used this deferral. Next compare restored stencils and trained entries in mixed applications. Check how much actual work moves into callers, how much returns to Python and whether preserving useful entries improves the entire process.

## Keeping native helpers across process boundaries

Use [warmrestore](NATIVE-WARM-RESTORE-2026-12-19.md) under `.cache/warmrestore/final`. The trained pack previously retired its only entry in an external application. Restoring two guarded helpers retained 14,250 completions, and the larger input saved 8.62 ms at the paired median. No broad improvement was established. Next account for the remaining 44.36 seconds of post-exit work across the nine-program replay. Identify the cost and value of individual trained entries and their dependencies. Use the process profiler's `--recipes-only` comparison and separate entry statistics.

## Shared typed frame operations

Use [frameword](NATIVE-FRAME-WORD-2026-12-19.md) under `.cache/frameword/final`. Sharing boxing and local replacement reduced post-exit waiting by 13.54 seconds across 108 launches. Both the external panel and the compute panel showed little change in foreground performance against warmrestore. Next investigate the loss of complete native loop execution when a mixed trained pack replaces a successful stencil. The graph control with shared recipes saved 21.69 ms through exit and its variant saved 12.42 ms, while triggering new background jobs. Keep trained helpers, guarded fallback and late promotion. Use the same tests on unmodified compute and external panels.

## Imported callers and nested list feedback

Use [rowfeed](NATIVE-ROW-FEEDBACK-2026-12-19.md) under `.cache/rowfeed/final`. Through exit the matched compute panel measured 3.441× stock, 3.471× bundled Python and 1.075× frameword. The graph loop accounted for most of that change. The nine external programs still trailed stock. Next isolate repeat discovery for single completed stencils, including recipes loaded from shared storage, and measure the remaining Python work in container loops. Continue to count residency separately. The same 98 of 159 programs were resident.

## Completed list traversals and trained callers

Use [listexit](NATIVE-LIST-EXTENTS-2026-12-19.md) under `.cache/listexit/final`. The matched compute panel measured 3.537× stock, 3.568× bundled Python and 1.017× rowfeed. Nine external programs measured 0.883× stock cold and 0.959× prepared. The prior release comparison was inconclusive. The same 98 of 159 programs remained resident. The single-call discovery shortcut remains open pending a design that preserves future promotion.

Next isolate direct and indirect callback costs in trained functions that repeatedly construct objects and call Python. Omitting one recursive builder saved 8.66 ms at the paired median without changing total native completions. Reproduce independently and compare against opening a pack with no registered entries and bypassing it entirely. Keep these diagnostics out of admission policy. Preserve both plain controls, descendant waits and independent residency checks.

## Automatic session lifetime and scalar identity

Use [pickref](NATIVE-SCALAR-SELECTION-2026-12-19.md) under `.cache/pickref/final`. It includes the [session lifetime change](NATIVE-WARM-CLOSE-2026-12-19.md) and preserves operand identity in the tested selection paths. Preserve warmclose for attribution and scalarpick for its failing branch cases. The matched 12 workloads measured 3.568× stock, 3.599× bundled Python and 1.033× warmclose through exit over two orders. The warmclose difference was inconsistent. Nine external programs measured 0.892× stock cold and 0.990× prepared. The same 98 of 159 programs remained resident.

Investigate the 293–315 ms of extra post-exit waiting in the scalar variants. Replaying without a separately emitted unused helper saved 28–52 ms of worker time on four inputs. Require evidence that a caller actually covers the calls, protect later direct use and test changed dispatch before changing training. Revisit the tree case where prepared times rose against warmclose. Separately review the historical standalone list and rotation experiments against a stable checkpoint. No changes from the parallel branch are included here.

## Shared callback and frame operations

Use [singleop](NATIVE-GENERIC-CALLS-2026-12-19.md) under `.cache/singleop/final` for the next compiler comparison. Retain pickref as the foreground control. The same 98 of 159 applications are resident. The 12 matched compute programs measured 3.451× stock, 3.475× bundled Python and 0.984× pickref through exit. Nine external programs measured 0.895× stock cold and 0.944× prepared. Waiting after 108 cold exits fell from 80.58 to 74.71 seconds. A compiler-only trial of shared callable checks remains unverified in execution. Check its effect on actual calls and fallback before choosing a policy. The worker's fixed import costs and unnecessary independent emission remain open.

## Shared call checks and callback correctness

Use [callshape](NATIVE-CALL-CHECKS-2026-12-19.md) under `.cache/callshape/final` for the next comparison. It fixes lost frame writes during comparison and weak-reference callbacks and prevents duplicate equality calls during defaultdict reads. The same 98/159 applications remain resident. The matched compute panel measured 3.482× stock, 3.504× bundled Python and 1.008× singleop. External process results against stock were 0.851× fresh and 0.979× prepared. After-exit waits declined 12.3% against singleop. Three of four independent caller variants lost prepared time against singleop.

Next share the positive evidence check before launching an empty compiler worker. Guard later promotion and synthesized observations. Review the saved private method, full-slice copy and checked prefix store together for standalone plans. Recheck Python callable overhead before changing any callback safety decision.

## Training evidence before scheduling

Use [entryproof](NATIVE-TRAINING-EVIDENCE-2026-12-19.md) in `.cache/entryproof/final` for the next comparison. The worker now shares adaptive evidence with the trained publisher and emitter. Six independent empty or mixed programs saved 129.65–147.32 ms of post-exit waiting, winning 48/48 pairs versus callshape. The compute panel measured 3.418× stock, 3.446× bundled Python and 0.992× callshape through exit. Nine external programs measured 0.885× stock cold and 0.975× prepared. No broad foreground gain. The same 98/159 applications are resident.

Next reduce Python child launches by sharing private list operations under verified receiver ownership and bounds. Measure the remaining coordinator cost separately. Preserve the later-promotion and dependency-only invalidation controls.

## Private list candidate

[The focused checks](NATIVE-PRIVATE-PREFIX-2026-12-19.md) reached interpreter-free execution of two previously declined permutation programs in a native-only test executable. Sharing ownership and private-list mutation also covered aliasing, resizing and allocation failure. Entryproof remains the release baseline. Verify cold startup, exception replay, hosted installation, timing and the serial audit with a new full build before updating the residency count.

The same [candidate](NATIVE-PRIVATE-PREFIX-2026-12-19.md) now also exchanges adjacent slices after proving a complete partition. The native-only runner matched both archived rotations. Offline acceptance is 102/159. Continue to report 98/159 verified residents pending a fresh build and audit.

A [reduced frozen launcher](NATIVE-PRIVATE-PREFIX-2026-12-19.md) now verifies fresh preparation, interpreter-free cache hits and Python replay. The four new programs passed in both modes. Keep the release count unchanged until the full distribution passes the serial audit and process comparisons.

December 20. The [paired diagnostic runtime](NATIVE-PRIVATE-PREFIX-2026-12-19.md) passed 38 launcher and 22 hosted tests with a freshly built provider and adapter. A Python driver with an intentional failed read restored a private list recipe on both later launches in each CLI mode. All four new standalone plans still matched the archived outputs. The release baseline remains entryproof pending production builds, audits and process timings.

## Inlined loop returns and repeated predicates

[The December 20 comparison](NATIVE-INLINE-RETURNS-2026-12-20.md) found a wrong answer in Entryproof when an inlined helper returns a generator-based any or all. Use stock Python for affected scripts until production verification. The corrected reduced build matched six independent exit cases and 100 numeric comparisons. The planner retained all 102 previously accepted recipes and added two. All 68 selected launcher and 22 hosted list tests passed. The 104 plans are offline evidence. Entryproof remains the comparison release with 98 audited residents, subject to this correctness warning.

## Periodic output and independent reductions

[December 20 diagnostic checks](NATIVE-PERIODIC-OUTPUT-2026-12-20.md) preserved all 104 prior recipes and added two of 159 inputs. The new analysis feeds ordinary output captures, the compiler guards disjoint zero-seeded loops separately and the allocator shares list effect definitions. All eight additions since Entryproof matched archived stdout through child, native and reused worker requests. The 106 accepted plans remain offline evidence. Production release verification and timing are outstanding, including the Entryproof correctness warning above.

## Integer tuple consumers and literal choices

[December 20 diagnostic checks](NATIVE-TUPLE-CONSUMERS-2026-12-20.md) added four pair streams and nine indexed totals. The source scan accepts 119/159, preserving all 106 previous recipes. All 13 additions matched in fresh and executable-only runs. A private worker matched all 21 additions since Entryproof through child, native and two reused requests. All 342 focused tests passed. This remains a diagnostic build. Keep the Entryproof correctness warning in force until production verification.

## Exact totals over repeated rows

The [December 20 diagnostic build](NATIVE-ROW-PERIODS-2026-12-20.md) preserves 119 of 159 accepted programs and changes nine recipes. All 64 independent comparisons matched stock. The tightened proof passed 46 affected tests and reproduced the same 119 recipes as the measured candidate. Verify the six inlined returns first on the production build. Measure short and single-period inputs alongside large repeats, then compare whole processes and resident coverage under the serial release protocol.

## Fresh array inputs

The [December 20 array checks](NATIVE-ARRAY-SEEDS-2026-12-20.md) added one native program, taking offline acceptance to 120/159 with all 119 prior recipes unchanged. The private worker matched all 22 additions since Entryproof. All 125 independent comparisons matched stock. Keep the Entryproof warning and production verification requirements in force.

## Slices in private rows

The [December 20 diagnostic candidate](NATIVE-SLICE-ROWS-2026-12-20.md) adds escaping_windows, with 121/159 accepted offline and all previous payloads unchanged. All 23 additions since Entryproof matched in a private worker. The 395 focused checks and 121 independent slice comparisons passed. Production verification and timing remain pending. Verify the known inlined predicate return failure first.

## Private reference scans

The [December 20 reference candidate](NATIVE-PRIVATE-REFERENCES-2026-12-20.md) adds seven pinned programs through the ordinary numeric compiler. Offline acceptance reached 128/159 with all 121 previous payloads unchanged. All 30 additions since Entryproof matched in a private worker. Fresh and prepared runs matched stock on 80 independent sources. Production verification remains open, starting with the known Entryproof predicate return issue.

## Private record projections

The [December 20 projection candidate](NATIVE-RECORD-PROJECTIONS-2026-12-20.md) accepts 135/159 offline with all 128 earlier recipes unchanged. Seven new programs matched fresh and standalone. A private worker matched all 37 additions since Entryproof. The report records diagnostic limits and outstanding production checks, including the inlined predicate return regression.

## Long numeric columns and scalar constants

The [December 20 diagnostic build](NATIVE-LITERAL-COLUMNS-2026-12-20.md) preserves all 135 accepted recipes across the 159 pinned programs. Ten additional independent long columns and six scalar expressions now run natively. All 148 focused tests passed. No production timing or residency claim. Check the Entryproof predicate return regression first on the next production build.

## Closed callbacks and output growth

The [December 20 diagnostic build](NATIVE-CALLBACKS-2026-12-20.md) accepts 136/159 offline with 135 unchanged recipes. The added program matched fresh and standalone. The private worker matched all 38 additions since Entryproof. All 219 selected tests passed. Production timing and residency remain open. Check the Entryproof predicate return regression first.

## Repeated reference inputs

The [December 20 diagnostic build](NATIVE-REPEATED-REFERENCES-2026-12-20.md) accepts 138/159 offline. Two more programs ran natively. Fourteen older payloads changed and all sixteen affected programs matched twice. The private worker matched all 40 additions since Entryproof. Keep the production predicate check first and verify whole processes under representative load.

## Collected numeric cycles

The [December 20 candidate](NATIVE-COLLECTED-CYCLES-2026-12-20.md) accepts 139/159 offline. All 41 additions since Entryproof and eleven rewritten plans matched in the reused worker. Keep the production predicate check first. Resume remaining checks and time whole processes when memory permits.

## Numeric columns and slot allocation

The [December 20 diagnostic](NATIVE-COLUMN-LAYOUT-2026-12-20.md) preserves 139/159 pinned plans. Ten independent programs gained native plans. All 226 selected tests passed on their final runs. The first indexed mismatch is unresolved. Repeat the predicate and indexed checks during production validation. The pending 204 checks and 120 comparisons for the previous candidate also passed.

## Terminal buffer observations

The [December 20 diagnostic](NATIVE-BUFFER-OUTPUT-2026-12-20.md) preserves all 139 source-only recipes and adds four guarded native paths. All 56 selected worker programs matched. Across 96 process comparisons all hashes matched. Resource limits distort elapsed time. Retest the indexed route and Entryproof predicate returns first in production.

## Single unsuccessful dispatch

[December 20 diagnostics](NATIVE-SINGLE-MISS-2026-12-20.md) removed background compilation from three indexed fallbacks without suppressing training after repeated misses or later success. The 72 process outputs matched. Five higher-tier assertions failed on both reduced builds. Confirm promotion and dispatch overhead in the complete runtime.

## Production recovery and private slice exchange

Use [spanmove](NATIVE-SLICE-EXCHANGE-2026-12-20.md) under `.cache/spanmove/final` as the next comparison. Both full builds reached 143/159 worker residents with all 168 function records and 114 checks intact. The five higher-tier promotion checks and previously incorrect predicate returns passed in production. The private exchange helper recovered the two repeat-launch regressions seen among the 45 additions. Retain daypack for attribution and Entryproof for the pre-expansion baseline.

Continue to measure ordinary launches separately from explicit native mode. The nine external programs on daypack trailed bundled Python in aggregate, with 35.15 s of post-exit waiting over 54 first launches. Check first-call setup costs on small direct sequence iterations and repeated unsuccessful dispatches, retaining the ability to promote on changed inputs. Keep lookup guards and worker route evidence separate from function completions.

The [full comparison and direct iteration probe](NATIVE-SLICE-EXCHANGE-2026-12-20.md) measured 2.09× stock fresh and 6.78× repeat in explicit native mode. All 45 new residents beat Entryproof on repeat. Investigate the six direct list and tuple warm-cache retirements, then attribute the 31.98 s of combined post-exit waits for deltablue, barnes_hut and meteor.

## Direct iteration recovery

Use [seqkeep](NATIVE-NUMERIC-ITERATION-2026-12-20.md) as the next baseline. The six direct warm retirements are fixed. Four of five targeted workloads recovered native completions. All 143 worker residents, 168 function records and 114 checks were retained. Default launches on nine external programs remain slower than bundled Python in aggregate. Attribute the cost of exit training to actual repeat completions for tree.py, _cpp_embed_headers.py, yaml.py and psro.py alongside the three costly explicit-native fallbacks. Preserve the useful-work checks for repeated calls, real backedges and changing input sizes.

## Shared callback state

Use [framestate](NATIVE-CALLBACK-FRAME-2026-12-20.md) as the current comparison. The typed path shares frame publication and reload across callback sites. Seven expensive ordinary programs spent 17.5% less total time waiting after exit with identical repeat entry counters. Foreground changes were small. Seventeen of 63 emitted bodies had no repeat completions on this input. Check repeated exit positions and work before each exit. Do not infer uselessness from generic call counts, retirements or the absence of a full return alone. For interpreter removal, check which existing pair accumulation and byte representation proofs can carry over to private data in the worker.

## Guarded integer payloads

Use [limbpair](NATIVE-WIDE-SCANS-2026-12-20.md) as the next baseline. The release retains all 143 worker residents and adds ref_fallback. All 168 function records and 114 checks matched. Fifteen applications still require children. Investigate reusable byte-pair counting and ordered output with provider checks. Fresh planning cost remains significant. Keep the ordinary callback investigation separate from worker residency.

## Private counts and ordinary exit attribution

Use [Countguard](NATIVE-PRIVATE-COUNTS-2026-12-20.md) as the next baseline. The serial audit retained all 144 prior worker residents and added bpe_pairs. All 168 function records and 114 checks matched. Fourteen programs still use children on every request. Prioritize actual resume offsets for the 16 retired bodies identified in the ordinary replay. The other body without completions never ran. Preserve late promotion and measure completed work separately from exit counts. Two permutation programs also share generator and reduction operations worth isolating.

## Offline LLVM passes

Use [Framepasses](NATIVE-FRAME-PASSES-2026-12-20.md) as the current baseline. All 66 ordinary entry records matched Countguard and all 145 residents remained. The 272 exits in the 16 retired bodies had 22 distinct continuations. None resumed at the initial operation. Sixty reached length calls on list subclasses. Investigate inherited operations with guards on the actual slots and finalization. Keep interpreter re-entry, native completion and elapsed time separate.

## Ordinary frame guards for inherited operations

Use [Slotguard](NATIVE-SLOT-GUARDS-2026-12-20.md) as the verified comparison point. The independent bucket program gained 1.50× on populated caches in 16 alternating pairs. Seven ordinary applications showed no overall foreground gain. Track the cycle cost of downstream synchronized calls and the mismatch between direct and trained mixed-sequence loops. The standalone audit still shows 145 resident programs and 14 children.

## Training evidence

Use [Callproof](NATIVE-TRAINING-EVIDENCE-2026-12-20.md) as the verified comparison point. The ordinary object filters improved on repeat launches. All 66 earlier entry records and 145 worker residents remained. The next ordinary opportunity is machine-width overflow across dependent operations. Keep CPython specialization for small values. The two generator-driven permutation programs remain a shared standalone opportunity among the 14 child programs.

[Longslots](NATIVE-INTEGER-WIDTH-2026-12-20.md) is a measured candidate. The audit and 321 selected tests passed, but a training-width change slowed subsequent small inputs. Callproof remains the accepted baseline. Verify the experimental split across real generated loop entries and guard recovery before promoting it. Track completed starts and resumed loops separately.

## Standalone coverage follow-up

The isolated [opcode and application comparison](NATIVE-OPCODE-COVERAGE.md) retains all ordinary function records and increases native worker reuse from 145 to 151 programs. This result concerns the worker only. The eight remaining applications first decline in module or driver analysis. Prioritize Decimal arithmetic and recursive search by repeat time and keep the ordinary integer-width experiment separate.

Use [the combined release](NATIVE-COMBINED-151-2026-12-20.md) in `.cache/unified151` for the next serial comparison. It has 151 worker residents, with eight child programs. All six additions over Loopwidth ran faster on repeat. Two had slower first requests. [Ordinary width recovery](NATIVE-LOOP-WIDTH-2026-12-20.md) preserves checked small starts after wide training. The remaining ordinary opportunity is obtaining actual width evidence after speculative misses without spending per-iteration time on sampling.

## December 20, 2026 · Verified jump observation

[JumpProbe](NATIVE-JUMP-PROBE-2026-12-20.md) in `.cache/jumpprobe/final` supersedes unified151 for local comparisons. A dominant first-tier miss can trigger one bounded observation. A real backward jump is required before sampling return width. This recovered 15,200 native loop completions in four independent programs and avoided the switching penalty in the [ungated experiment](NATIVE-RETURN-PROBE-2026-12-20.md). All 297 selected tests and the serial audit passed. The worker retains 151 of 159 residents and adds native execution for 14 separate bytecode controls.

Four changed loops measured 1.096× on repeat vs unified151. Their aggregate background wait rose from 7.61 to 9.23 seconds. Seven applications measured 0.906× initially, then 1.015× in 24 alternating pairs each with a foreground cycle ratio of 1.002. No broad gain established. Next measure duplicate code generation for the two-loop case and retain a way to recover after the first entry fails. Check small-only caches followed by wide traffic.

## December 20, 2026 · Shared recovery bodies

[LoopGroup](NATIVE-LOOP-GROUP-2026-12-20.md) in `.cache/loopgroup/final` combines compatible trained headers and preserves independent dispatch, guards and retirement. The serial release audit matched 477 outputs and 168 function records with all 114 checks passed. Worker coverage remains at 151 of 159. Across six affected numeric inputs, geometric mean ratios vs JumpProbe were 1.248 for post-exit wait, 1.223 for launch through drain and 1.194 for total job CPU. Fresh foreground time regressed in that set, and wide repeats were mixed. Seven application repeats measured 1.002 for both time and foreground cycles.

The next evidence comes from [the cancellation replay](../.cache/loopgroup/why.log). A value can be wide at a taken jump and small by normal return. Test collecting actual widths in the existing once-per-site callbacks, including controls for early return, exceptions, transient values and small-only training followed by wide traffic. Keep the eight worker children and reduced opcode cases separate from these ordinary launches.

## December 20, 2026 · Width before cancellation

[Latchwidth](NATIVE-INTERMEDIATE-WIDTH-2026-12-20.md) in `.cache/latchwidth/final` records exact integer widths at observed backward jumps and merges them on normal return. Seven affected programs measured 1.091× on fixed wide roots vs LoopGroup and 1.001× on small inputs. Eight selected runs gained 12,100 successful loop entries. Across 56 fresh-cache comparisons, paired ratios were 1.004 foreground, 1.079 repeat and 0.883 through trainer exit. Seven application repeats measured 1.006 overall. The serial audit matched 477 application outputs and all 168 function records with 114 checks passed. Worker coverage held at 151 of 159. All 37 separate opcode cases reused the worker.

Next measure bounded narrow start recovery after a useful wide fallback when values shrink inside the same process. The direct timing gap on weighted was 7.633 vs 0.384 ms per 1,000 small calls. Keep small-only training followed by wide inputs as a distinct unresolved issue. Retain the existing machine code generation setting pending validation of installed alternatives.

## December 20, 2026 · Recover after a wide phase

[Rearm](NATIVE-START-RECOVERY-2026-12-20.md) in `.cache/rearm/final` lets a retired warm start recover after 16 successful loop entries where a previously wide local at that jump now holds a small integer. The dispatcher alone budgets an offline start with trained wide recovery. The serial audit matched 477 outputs and 168 function records, with 114 checks passed and 151 of 159 native worker residents. All 37 opcode controls retained worker reuse. The selected test runs passed 47 CLI checks, 140 related checks and 167 batched compiler checks with some overlap.

Against Latchwidth the six switching programs measured 1.209× on fixed wide-trained roots and 1.079× on independently trained mixed roots. Three independent holdouts measured 1.132× on switches. Seven application repeats were near parity at 1.005×. Short loops at 50,000 calls measured 1.276× switching, 1.038× small and 0.981× wide. Preserve the steady-wide cost as a comparison point.

The [next experiment](../.cache/rearm/proof.log) varies one observed jump while holding mixed feedback fixed. This restored a checked narrow start for two reductions. Keep real earlier jump evidence when a mixed run already qualifies for training. Verify distinct and shared headers, intermittent widths, early exits and the effect on fresh and steady launches.

## December 20, 2026 · Retain jumps after mixed training

[MixedEdges](NATIVE-MIXED-RECOVERY-2026-12-20.md) in `.cache/mixededges/final` is the verified comparison point. MixedEdges keeps a real observed loop jump when later first-tier successes outnumber misses. It preserves layout reuse and completed type hints. Seven programs with distinct loop headers measured 1.134× on fixed mixed roots and 1.176× in independently trained repeat comparisons vs Rearm. They measured 1.210× vs stock and 1.142× vs bundled Python on repeat by the ratio of medians. Fresh runs still lost to both. Launch through trainer exit measured 1.022× vs Rearm. Seven ordinary applications measured 0.996×, with unchanged entry records. The audit matched 477 application outputs and 168 function records and passed all 114 checks. The worker retained 151 of 159 routes and all 37 opcode controls. All 50 selected CLI tests and 140 related checks passed.

Next verify the [guarded arithmetic trial](../.cache/mixededges/trial.log) on ordinary launches. The direct experiment recovered quotient and rolling average on exact integers with nonzero divisors smaller in magnitude than 2³⁰. Larger divisors can take paths that run Python code. Keep a safe fallback, exact operand order and a checked small path. Remainder lacks a real width observation in the current control. Separately, [a zero first multiplier](../.cache/mixededges/factor.log) hides large operands from the first fallback observation and prevents start recovery. Neither experiment is in this release.

## December 20, 2026 · Exact division with observed width

[WideProof](NATIVE-WIDE-DIVISION-2026-12-20.md) is verified in `.cache/wideproof/final`. WideProof shares guarded exact integer slots for floor division, remainder and their augmented forms. It requires a connected width observation and a nonzero divisor of magnitude below 2³⁰. Eight of ten programs recovered 1,400 native loop completions each on wide repeats. Across the eight, whole-process repeat speedups vs MixedEdges were 1.091× at 1,400 calls and 1.178× at 7,000. The longer repeats measured 1.162× vs stock and 1.117× vs bundled Python. The weighted quotient lost at that length. The 1,400-call fresh foreground measured 0.969× vs MixedEdges. Seven ordinary applications measured 0.998×. All 477 application outputs and 168 function records matched. All 114 checks passed. The worker retained 151 of 159 routes and all 37 opcode controls.

## December 20, 2026 · Integrated closed frames

[Join41](NATIVE-CLOSED-FRAMES-2026-12-20.md) in `.cache/join41/final` is verified. Join41 integrated Coverage 41 and corrected mutable slot captures, post-loop local visibility and finalizer detection. All 16 pinned fragments reached native worker reuse. Median repeat requests fell from 33.607 to 0.325 ms. Whole-process `run --native` repeat ratios measured 3.776× vs WideProof, 3.386× vs stock and 3.160× vs bundled Python. Native cold starts measured 1.078× vs WideProof but lost to both Python builds. Ordinary script repeats measured 0.995× vs WideProof. All 32 executable-only repeats matched stock. Worker residency remained 151 of 159. Example coverage does not imply general support for every use of those 41 opcodes.

Keep standalone coverage work separate in whole51-lab pending its frozen patch. Resume disjoint typed work on preserving compact reads while extending indexed remainder.

## December 20, 2026 · Indexed remainder

[DigitRem](NATIVE-INDEXED-REMAINDER-2026-12-20.md) in `.cache/digitrem/final` is verified. DigitRem recovers indexed remainder when no local exposes the large operand. Eight newly recovered programs each completed all 1,400 wide loop entries. Repeat launches measured 1.318× vs Join41, 1.217× vs stock and 1.149× vs bundled Python across independently trained roots. Including both controls, repeat measured 1.237× vs Join41. Small inputs held steady and cold foreground launches remained slower than Python. The serial audit matched 477 outputs, 168 function records and all 114 checks. Worker residency stayed at 151 of 159. All 37 earlier opcode controls retained reuse. At 7,000 calls the eight recovered programs ran 2.251× faster vs Join41 and 2.185× vs stock.

## December 20, 2026 · Integrated integer reductions

[Join51](NATIVE-INTEGER-REDUCTIONS-2026-12-20.md) in `.cache/join51/final` is verified over DigitRem. All eight pinned programs reached native worker reuse and passed 16 executable-only repeats with populated caches. On those eight programs, `run --native` measured 2.964× fresh and 5.143× repeat vs DigitRem, 2.305× and 4.578× vs stock, 2.175× and 4.395× vs bundled Python. Three short programs still lost cold to Python. Ordinary foreground measured 1.003× fresh and 0.996× repeat vs DigitRem. Ordinary first launch including background training measured 0.964×. All 477 application outputs and 168 function records matched, all 114 checks passed and residency stayed at 151 of 159. All 37 opcode controls retained reuse. The complete programs exercise five of the 51 inventory instructions in specific contexts.

Next measure whether ordinary training can share eligibility and source analysis with whole-program planning without delaying the foreground. Preserve existing defaults, dependency checks, late promotion and already profitable typed routes. Compare the cost of publication with the opportunity to reuse it.

## December 20, 2026 · Generator admission and late promotion

[TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) in `.cache/trainreach/final` is verified over Join51. TrainReach skips empty compiler work on three complete programs and four small variants. Launch through trainer exit measured 1.190× and 2.558× respectively vs Join51. A sparse generator alone no longer closes discovery on hot loop jumps. Six changing programs recovered native resumes and measured 1.314× dense repeats vs Join51, 1.379× vs stock and 1.306× vs bundled Python. Five-launch sequences lost at 0.852× including drain. Consistently sparse repeats lost at 0.878×. All 477 application outputs and 168 function records matched. All 114 checks passed. Worker residency remained 151 of 159 and all 37 opcode cases retained reuse. With one sparse launch, one dense launch and 16 dense repeats including background completion, the six programs measured 1.119× vs Join51. Five broke even in five to nine repeats. The filter still lost.

Next isolate the dense training cost, including compiler startup on an object cache hit. Check mixed modules that could still hide a later hot resume and reduce the cost of repeated sparse discovery. Preserve dependencies and the explicit standalone launch policy.

## December 20 · Integration checkpoint

[Publication and Whole 46 review](NATIVE-PUBLICATION-REVIEW-2026-12-20.md) records the TrainReach phase measurements, two corrected planner errors, the separate scheduler experiment and integration order. The shared release remains TrainReach. After the gaming limits lift, measure the corrected closed programs on TrainReach before evaluating the scheduler increment. Preserve later promotion and keep foreground, drain, native completions and residency separate.

The [fourth patch](NATIVE-PUBLICATION-REVIEW-2026-12-20.md#follow-up-experiment--delay-typed-lowering-until-a-miss) depends on the scheduler. Test it separately for hits and misses. Preserve host and target validation, including the cost of loading llvmlite. Four disposable patches matched 17 file hashes. There is no new verified release.

[Mixed resume discovery](NATIVE-MIXED-RESUME-2026-12-20.md) is the fifth isolated patch. Fourteen discovery tests passed against inert peer output. Require zero peer deopts, eventual native resumes and total sequence timings on the fork before promotion. TrainReach remains verified.

[Closed output ordering](NATIVE-CLOSED-OUTPUT-ORDER-2026-12-20.md) depends only on Whole 46 plus review. Validate it independently before combining the hosted changes. The [mixed observation control](NATIVE-MIXED-RESUME-2026-12-20.md) confirmed that two existing native peer shapes keep completing when the probe runs. Integrated late promotion and timings remain unverified.

[Integer result propagation](NATIVE-INTEGER-FACTS-2026-12-20.md) follows the corrected Whole 46 pair. Hosted checks reproduced eight original errors and zero after review. The separate arithmetic change recovered 18 field cases and 14 direct branches. Verify standalone output, replay, cold and repeat costs before promotion.

[Closed membership](NATIVE-CLOSED-MEMBERSHIP-2026-12-20.md) is the eighth isolated patch. All 104 reference recipes matched. Validate the 18 worker examples and replay of failed later list elements on the next package. Recheck both fresh and repeat launches before integration decisions.

[Bounded closed output](NATIVE-CLOSED-OUTPUT-FIELDS-2026-12-20.md) follows membership. The private parser accepted four additional successful examples and a fifth that requires replay. Rebuild with the matching planner for standalone rendering and worker validation. The first executable check should cover the original Whole 46 dictionary error.

[Closed call binding](NATIVE-CLOSED-CALL-BINDING-2026-12-20.md) follows the output change. Ten additional examples reached plans and 16 direct integer-return cases ran on the hosted adapter. The source and bytecode paths agreed with CPython on 440 argument combinations. Check packaged execution for errors, methods, defaults and generators.

[Foreground admission](NATIVE-FOREGROUND-ADMISSION-2026-12-20.md) depends on the scheduler and mixed discovery changes. Six saved profiles from three applications qualified, all 14 useful or pending profiles stayed with the worker. Recheck automatic mode, layouts, late promotion and packaged launches before adoption.

[Layout recovery](NATIVE-LAYOUT-PUBLICATION-2026-12-20.md) follows admission. Two damaged generations recovered 32 and 37 native hits. The second retained its generator watch and staged a new dense profile. Run the real typed promotion and check optional hints with matched builds. The empty scheduler control measured only isolated worker time.

[Foreground watches](NATIVE-FOREGROUND-WATCHES-2026-12-20.md) follows layout recovery. All useful profiles stayed with the worker. Two additional sparse captures qualified for direct publication, and the first dense launch after a lost watch directory reopened discovery. Dense feedback was staged only. Verify actual typed promotion and cold versus repeat costs on the integrated build.

[Generation routes](NATIVE-GENERATION-ROUTES-2026-12-20.md) follows foreground watches. Both publishers resolve empty packs through the same generation record. A 41-call edited script recovered every hit, and a serial worker restored 37 hits with a pending watch. Run packaged old-record, competing publisher, automatic mode, tuning and late promotion checks before adoption.

[Small-input discovery](NATIVE-SMALL-INPUT-DISCOVERY-2026-12-20.md) follows generation routes. The first larger input preserved 35 or 37 peer hits and requested rediscovery. The next launch staged actual resume feedback. Measure real typed promotion, initial snapshot cost and populated-cache performance before adoption.

[Advisory feedback](NATIVE-ADVISORY-FEEDBACK-2026-12-20.md) follows small-input discovery. Both recovery paths retained 37 layout hits and staged a complete training job on larger input. Compare the cost of many small observations and validate the scheduled compiler, real promotion, whole-process launch costs and steady execution after integration.

[First hot handoff](NATIVE-FIRST-HOT-HANDOFF-2026-12-20.md) shares ordinary and warm snapshot construction. Both probes staged training on the first dense input. Immediate feedback is narrower than full rediscovery. Verify the actual emitted resume, existing layouts and later native completions against the parent before adoption.

[Watch setup](NATIVE-WATCH-SETUP-2026-12-20.md) follows first hot handoff. The isolated candidate avoided the discovery import on watched passthrough, kept the same useful resume and retained 35 layout hits. Hold for a matched frozen comparison because both process repeats lost to the parent. Measure the first real typed completion separately from task staging.

[Shared warm monitoring](NATIVE-SHARED-WARM-MONITOR-2026-12-20.md) follows watch setup. One owner handles layout calls and generator events, including a generator dispatching multiple layout targets. The observed hot resume passed admission with one free slot. Confirm actual training and native completion on the integrated build, including external monitoring and trained peers.

[Active Tier-0 watch](NATIVE-TIER0-GENERATOR-WATCH-2026-12-20.md) follows shared warm monitoring. Isolated resume entries passed worker admission without relying on another hot peer. Full rediscovery retained the peer when staging feedback. Confirm actual emission and the first useful typed completion after growth on a matching frozen build.

[Generator event ownership](NATIVE-GENERATOR-SITE-COUNTS-2026-12-20.md) retains discovery on reused code while leaving another observer disabled. Take siteclear.patch after tierwatch.patch for private integration. The sibling sitecount.patch is an alternative for comparison only. Both variants preserved the isolated hot entries and peer hits.

[Decimal reduction candidates](NATIVE-DECIMAL-PREFIX-2026-12-20.md) follow siteclear in the private integration stack. Preserve the ordinary startup contract. Check packaged overflow and exception replay, then compare fresh and populated caches against stock, bundled Python and TrainReach. Hosted probe timings provide preliminary evidence only.

[Runtime reduction inputs](NATIVE-REDUCTION-INPUTS-2026-12-20.md) follows choice.patch. Use the supplied cold and worker recovery scripts with a matching integrated launcher to check original source. Keep equivalent-input execution evidence separate from original-source measurements.

[Private generator sums and checked totals](NATIVE-PRIVATE-GENERATOR-SUMS-2026-12-20.md) follow argreduce.patch. The candidate fuses exclusive sum consumers and shares the output-only accumulator proof with tuple hashing. All six large arithmetic controls reused native code. Verify the original sources, output formatting, eligible narrow paths, worker reuse and whole-process costs before promotion.

[Ordered mapping values and reusable totals](NATIVE-ORDERED-MAPPING-VALUES-2026-12-20.md) follow sumwidth.patch. The candidate plans all twelve training sources. Equivalent programs passed 76 serial responses. Check original-source worker routes, packaged output and cold performance, including the first isolated launch. Keep the earlier dictionary-index controls as the first integration gate.

[Scope validation and fallback costs](NATIVE-PLANNER-RETRY-COST-2026-12-20.md) record two isolated planner changes and their private parser checks. All 104 earlier recipe results held. Compare integrated cold launches, populated caches and late promotion before changing release policy.

[Closed planner imports](NATIVE-CLOSED-PLANNER-IMPORTS-2026-12-20.md) remove unnecessary compiler loads from 52 of 104 archived plans with identical output recipes and audit events. Check both native-cold and native-run, declines that still enter hosted discovery, and the size and startup cost of the assembled launcher.

[Shared numeric entry lowering](NATIVE-SCALAR-ENTRY-2026-12-20.md) preserves the 104 archived recipes. Native row tests matched 1,866 Python calls with 1,572 completions. Check cold and populated launcher caches, exact arithmetic fallback, slot pressure and power-operation startup. The short process checks measured planning only.

[Checked arithmetic](NATIVE-CHECKED-ARITHMETIC-2026-12-20.md) adds one mixed augmented-assignment plan while preserving all archived recipes and audit events. Use the original-source process probe and portable worker cases on the integrated build. Check signed zero, shared temporary slots, negative exponents and overflow replay before measuring end-to-end performance.

[Main script monitoring](NATIVE-MODULE-LOOP-MONITORING-2026-12-20.md) preserves elapsed time for later hot loops and lets short native calls defer training. Retest actual delayed rearming and short-to-long promotion with a live worker. Measure cold and repeated invocations, including the cost of re-planning deferred calls.

[Deferred recipe reuse](NATIVE-DEFERRED-RECIPES-2026-12-20.md) separates ordinary layout coverage from training-capable range samples. All 35 scripted outputs matched and five promotions retained feedback. Verify integrated late promotion through worker publication and warm execution. Check cold regressions and measure cache lookup and publication with the unrestricted packaged launcher.

[Grouped publication](NATIVE-GROUPED-RECIPES-2026-12-20.md) preserved the seven tested native routes and passed ten recovery launches. Check integrated script, stencil and typed-cache publication and the impact of in-place damage to linked records. Keep the isolated timing evidence provisional until cold, repeat and background drain measurements are available on the package.

[Shared recipe data](NATIVE-RECIPE-DATA-2026-12-20.md) keeps signed zero, boolean and numeric layouts distinct and preserves old cache reads. The common record store also serves typed modules. Verify profile and object publication under a real compiler, cross-process recovery, promotion and cold and repeat process results before integration.

[Launch cost attribution](NATIVE-RANGE-SCREEN-2026-12-20.md) preserves the direct range proof and decoded state through deferral. Verify frozen and disk decoder imports, large first calls and short-to-large training through a real worker. Check the larger instruction reader's impact on standalone generator admission. Compare the ordinary runner with session wrapper screening next.

[Nested call observation](NATIVE-WRAPPER-ADMISSION-2026-12-21.md) keeps training open when a newly bound function shares code with a restored entry. Verify actual publication, wide guard misses and later promotion. Compare guarded recipe reuse with continued observation under the existing caller cap.

[Recreated functions](NATIVE-RECREATED-FUNCTIONS-2026-12-21.md) preserves the training jump for large nested reductions. Check worker consumption when only the nested jump is hot, then compare warm restoration with fresh region entry and verify compiler cleanup across exceptions and larger helper trees.

[Adaptive jump screening](NATIVE-JUMP-EVIDENCE-2026-12-21.md) traces nested observations through the publisher's selection step. Four captured nested entries registered and fell back under the bundled loader with intentionally absent images. Verify real worker drain, frozen startup and successful warm dispatch. Next check exceptional cleanup and recursive lowering lifetime.

[Bound recursive compiler memory](NATIVE-LOWERING-LIFETIME-2026-12-21.md) compares three implementations across all six call sites. All 17 accepted functions completed five native hits per version. The same remaining function declined. Repeat launches skipped compiler import. Release performance and actual worker publication remain open.

[Shared helper instructions](NATIVE-HELPER-DECODE-2026-12-21.md) preserved all 25 compiler decisions and outputs including two refusals. The isolated runner matched stock on four scripts but lost to stock and bundled Python. Check per-body setup and the remaining caller cost next.

[Shared argument binding](NATIVE-SHARED-ARGUMENTS-2026-12-21.md) preserves native execution on a wrong-result case affecting functions and constructors. TrainReach and the prior private candidate invoked four hooks and returned 136,000. Python and the selected candidate returned 8,512 with no hooks. Require integrated verification including real workers and populated caches.

[Default metadata](NATIVE-DEFAULT-METADATA-2026-12-21.md) corrects extra output from user-defined truth tests in the TrainReach runner. All 182 focused checks passed. Six repeat imports avoided and nine fewer worker requests on 12 targeted launches. Only monitoring metadata was published for the constructor. Real worker completion and residency remain unverified.

[Binder imports](NATIVE-BINDING-IMPORTS-2026-12-21.md) corrects seven user hook invocations introduced by the preceding two changes. All five repeat scripts saw no import hooks before printing their result. Earlier cold behavior remains observable. Check delayed promotion when the original import function returns.

[Gate47 Windows integration](NATIVE-INTEGRATION-2026-12-21.md) corrects seven targeted discrepancies in ten launches and retains 151/159 resident applications. All 114 audit checks passed. Dense repeats measured 1.377× vs stock and 0.989× vs TrainReach. Promotion remains open pending integrated holdouts and repeat checks.

[Gate48 shared release](NATIVE-SHIFT-AND-INTEGRATION-2026-12-21.md) reconciles the 64 paths in the working tree. The integrated package passed 977 tests, 114 audit checks, 37 opcode controls and all 477 output comparisons. Worker residency stayed at 151/159. Continue ordinary launch cost attribution and independent checks of the eight remaining child programs.

[Range49](NATIVE-RANGE-INPUTS-2026-12-21.md) is integrated. Numeric stencils now accept compact exact range arguments and preserve guards across layout switches. The 159-application audit retains 151 resident programs. Investigate first-call delay and avoid redundant training before extending wider integer and iterator coverage.

[Entry50b](NATIVE-GENERATOR-CALLEES-2026-12-21.md) is integrated. Reached generator calls can install reductions before the sixteenth Python entry. All 477 application outputs and 168 function records matched, with 151 resident applications. Continue measuring late changes and investigate shared arithmetic barriers among the remaining child programs.

[Edge51b](NATIVE-BRANCH-CALLEES-2026-12-21.md) is integrated. All 477 application outputs, 168 function records, 114 checks and 37 opcode reuse cases held. Worker residency remains 151 of 159. Continue with bounded recovery after the last known layout retires and quantify the eight remaining interpreter routes.

[Late52c](NATIVE-LATE-CALLEES-2026-12-21.md) is integrated. The shared suite passed 490 checks with one concurrent test excluded. All 477 application outputs, 168 function records, 114 checks and 37 opcode reuse cases held. Worker residency remains 151/159. Reassess the eight child routes on this baseline. Keep first-change source import cost separate from the portable gains.

[Decimal53](NATIVE-DECIMAL-2026-12-21.md) is integrated. On 159 applications the worker retains 152, up one over Late52c. The release audit matched all 477 outputs, 168 function records and 114 checks. All 37 opcode controls held. Both checkouts passed 868 selected tests. Next measure variable decimal terms, the widths required by integer iterator pipelines and the recursive set search. Ordinary launches still run hosted.

[Fold54b](NATIVE-DECIMAL-FOLDS-2026-12-21.md) is integrated. All 477 application outputs, 168 function records, 114 checks and 37 opcode controls held. Both selected suites passed 1,043 tests. Worker residency stayed at 152/159. Next quantify exact integer operation costs on independent examples and the wide iterator program. Keep the seven child routes and ordinary launch costs in view.

[Wide55b](NATIVE-WIDE-ITERATORS-2026-12-21.md) is integrated. Worker residency rose from 152 to 153 of 159 with pidigits. All 477 outputs, 168 function records, 114 checks and 37 opcode controls held. Both selected suites passed 1,192 tests and 120 variants matched stock. A sum with 65,537 terms still falls back. Next examine scalar stream work budgets and the six remaining child routes. Ordinary launches still run hosted.

[Stream56](NATIVE-STREAM-WORDS-2026-12-21.md) is integrated. Both suites passed 1,162 selected tests, 216 variants matched stock, 477 outputs matched, 168 function records held and 114 checks passed. All 37 opcode controls retained reuse. Worker residency stayed at 153 of 159. The six remaining child routes have fresh, repeat, drain, worker, profile and ordinary entry traces. Attribute recursive set exits and background publication costs next.

[Depth57](NATIVE-LOOP-DEPTH-2026-12-21.md) is integrated with matching fork extensions. All 197 selected shared tests passed. Worker residency remains 153 of 159, 477 outputs and 168 function records matched, 114 checks and 37 opcode controls held. Six programs still need Python. Reduced hosted training costs leave comparison and iteration exits in private recursive set searches open.

[Sets58](NATIVE-INTEGER-SETS-2026-12-21.md) is integrated. The 104 variants matched stock, 1,251 distinct shared tests passed across stock and fork, and all 477 outputs, 168 function records, 114 checks and 37 opcode controls held. Residency stayed 153/159, up from 98 at Callguard. Next reduce the cost of declining unsupported inputs and investigate ordinary launch training before expanding iteration coverage.

[Proof59](NATIVE-SET-ORDER-2026-12-21.md) is integrated. The stage and shared suites passed 1,256 selected tests each and 144 independent variants matched stock. All 477 outputs, 168 function records, 114 checks and 37 opcode controls held. The same 153 of 159 applications remain resident. Next attribute repeated hosted deoptimizations in the alias and descending-range examples before changing iterator support or training.

[Iter60 investigation](NATIVE-HOSTED-ITERATION-2026-12-21.md) retained Proof59 as the verified release. The last four releases added no pinned residents. The six remaining applications took 10.31 s with drain over four ordinary launches each versus 1.38 s stock. Focus next on whole-program initialization and record analysis with original inputs, independent variants and explicit progress through the remaining rejection points.

[Numeric61](NATIVE-NUMERIC-MODULES-2026-12-21.md) is integrated at 154/159 from 153, with 98 at Callguard. All 477 outputs, 168 records, 114 checks and 37 opcode controls held. Both suites passed 1,297 selected tests and 104 independent programs matched stock twice. Barnes–Hut, DeltaBlue, Richards, Meteor and Widgets remain. Prioritize shared object identity and reference fields for the first three. Keep ordinary background work separate from worker residency.

[Records62](NATIVE-PRIVATE-RECORDS-2026-12-21.md) is integrated at 155/159 from 154, up from 98 at Callguard. All 477 outputs, 168 records, 114 checks and 37 opcode controls held. Both suites passed 1,461 selected tests and 128 independent programs matched stock twice. Barnes–Hut, DeltaBlue, Meteor and Widgets remain. The new constructor and call-depth observations point to storage and recursion limits.

[Spatial63](NATIVE-PRIVATE-GRAPHS-2026-12-21.md) is integrated at 156/159 from 155, up from 98 at Callguard. All 477 outputs, 168 records, 114 checks and 37 opcode controls held. Both suites passed 1,504 selected tests and 128 variants matched twice. DeltaBlue, Meteor and Widgets remain. Prioritize sharing inherited calls and list mutation, and avoid paying full compiler startup to decline a program.

[Admit64](NATIVE-ADMISSION-2026-12-21.md) preserves 156/159 residents and all 477 outputs, 168 function records, 114 checks and 37 opcode controls. The repeat economics of ordinary training remain weak on short jobs. Next isolate ordered mutation and inherited calls in independent programs before revisiting DeltaBlue. Meteor and Widgets also need import proofs.

[Queue65](NATIVE-RECORD-QUEUES-2026-12-21.md) holds 156/159 with 477 matching outputs, 168 unchanged records, 114 passing checks and 37 retained opcode cases. 1,579 tests passed per checkout. DeltaBlue still declines on class state and methods. Independent programs expose an instruction-size limit. Test sharing across equivalent call sites before considering larger budgets. Meteor and Widgets remain.

[Share66](NATIVE-SHARED-BODIES-2026-12-21.md) retained 156/159 residents, all 477 outputs, 168 records, 114 checks and 37 opcode controls. 1,602 tests passed in each tree. Next isolate ordered class state and inherited binding before revisiting DeltaBlue. Keep the ordinary launch cost and interpreter requirement visible.

[Classes67](NATIVE-CLASS-STATE-2026-12-21.md) retains 156/159 residents, all 477 outputs, 168 records, 114 checks and 37 opcode controls. Each tree passed 1,625 selected tests. Four increments since Spatial63 have added no pinned residents. Check the original DeltaBlue refusals for private text labels, global rebinding and mixed numeric fields before another release. Meteor and Widgets remain. Ordinary process cost still needs attention.

[Frame69](NATIVE-FRAME-EMISSION-2026-12-21.md) remains at 156/159. The ordinary training change saved 2.45 s across 16 paired fresh and repeat process trees. All 477 outputs, 168 function records, 114 checks and 37 opcode cases held. Both trees passed 1,625 launcher tests and 83 backend tests. Return to the [Private68](NATIVE-PRIVATE-BINDINGS-2026-12-21.md) call graph on this baseline. DeltaBlue, Meteor and Widgets remain.

[Nested70](NATIVE-NESTED-2026-12-21.md) reached 157/159 with DeltaBlue. All 477 outputs matched, 168 function records held, 114 checks passed and 37 opcode cases retained reuse. The integrated checkout passed 270 focused tests. See the report for 11 pre-existing failures under normal imports, limits and cold regressions. Next investigate Widgets and Meteor, prioritizing reusable collection operations and ordinary launch cost.

[Comprehend71](NATIVE-COMPREHENSIONS-2026-12-21.md) reached 158/159 with Widgets. All 477 outputs, 168 function records, 114 checks and 37 opcode controls held. Staged and shared runs each passed 1,280 selected tests. The separate rerun confirmed the same 11 pre-existing failures. Meteor is the sole child-only application. Measure setup and search separately while preserving whole-process comparisons.

[Sequence72](NATIVE-SEQUENCES-2026-12-21.md) reached 159/159 worker reuse. All 477 outputs, 168 previous function records, 114 checks and 37 opcode controls held. Both trees passed 1,333 selected tests. The worker still uses a child for its first request. Ordinary launches retain background training. Shift the priority to measured first-launch overhead, repeat hotspots and shared analysis with independent controls. Keep the worker corpus as a regression check.

[Plan73](NATIVE-PLANNING-COST-2026-12-21.md) retained 159/159, all 477 outputs, 168 function records, 114 checks and 37 opcode controls. Each tree passed 1,372 selected tests. All 1,272 additional explicit launches retained instruction counts and output. Next isolate ordinary warm entry costs in nested calls and preserve late promotion.

[Chain74](NATIVE-ENTRY-PATHS-2026-12-21.md) retained 159/159 worker reuse and every prior history. The ordinary launcher skips short branches that must call Python, saving work on the first training job and later runs. Explicit native programs are unchanged. Next isolate the remaining ordinary training cost and the longer caller regression. Preserve later promotion and separate startup, drain, repeat and worker results.

[Frame75](NATIVE-IR-GRAPH-REUSE-2026-12-21.md) retained 159/159 worker histories and identical object bytes across nine independent training replays. Whole-process time including drain fell 3.90% over 40 selected pairs of fresh plus three repeats. The longer caller and first-launch training costs remain open.

[Frame76](NATIVE-FRAME-SHARING-2026-12-21.md) preserves all 159 application histories while removing unused list storage and cleanup calls. Three larger programs improved on all four initial training comparisons. Meteor lost all four. Continue distinguishing compiler work from actual runtime performance.

[Start77](NATIVE-START-ADMISSION-2026-12-21.md) retained all 159 worker histories. The explicit native process comparison won 152 fresh and 159 repeat launches against stock, totaling 2.78× and 9.28× foreground speedups. Ordinary training can now promote later loops after brief initial calls. Measure the remaining expensive training jobs against useful work on subsequent inputs.

[Watch78](NATIVE-FRAME-OBSERVERS-2026-12-21.md) retained 159/159 histories, 477 outputs, 168 function records, 114 checks and 37 opcode cases. DeltaBlue training fell about 82 ms. The next investigation should separate costs in callers that consume a Python callback result from those that discard it. Preserve active tracing and edits to locals.

[Prefix79](NATIVE-CALLBACK-PREFIX-2026-12-21.md) retained 159/159 worker histories, all 477 outputs, 168 records, 114 checks and 37 opcode controls. The historical rerun retains 11 failures. Ordinary process time including drain fell 1.61% against Watch78 across 44 paired sequences. A different comparison over 16 selected programs with eight repeats cost 15.03 seconds including drain against stock’s 5.28. Next measure how much training can be avoided before launching a compiler process. Account for lost repeat savings and preserve later promotion, ordinary startup hooks and explicit policies.

[Pay80](NATIVE-TRAINING-VALUE-2026-12-21.md) retained 159/159 histories, 477 outputs, 168 function records, 114 checks and 37 opcode cases. The first worker request still uses a child. On 16 unchanged-input sequences, time with drain fell from 25.13 to 7.21 s through launch nine and 29.95 to 29.78 s through launch twenty. The 44 changed-input pairs regressed 0.27%. Next focus on reducing compilation and execution cost after promotion. Include the long caller, numeric call graph, mixed scalar/layout case and a changed-argument control.

[Scope81](NATIVE-CALL-COST-2026-12-21.md) verified 159/159 explicit native cold completions and 159/159 cached completions with an isolated executable. All 477 worker outputs matched, with the first request still using a child. Explicit native launches beat stock on 152 fresh and all 159 repeats. Ordinary launches remain costly. Measure duplicate loop entry work, early exits and retirement against profitable late loops before adding any further criteria.

[Loop82](NATIVE-LOOP-COST-2026-12-21.md) retained all 159 worker histories, 477 outputs, 168 function records, 114 checks and 37 opcode cases. Direct verification also preserved 159 fresh native completions and 159 cached completions with the isolated launcher. The cold planner still requires Python. After promotion, the largest remaining ordinary cost in the current sample is Barnes–Hut. Measure overlapping foreground layouts and trained entries separately while retaining useful arithmetic peers and later inputs.

[Route83](NATIVE-LOOP-ROUTES-2026-12-21.md) retained all 159 worker histories and both sets of 159 explicit native completions. New work targets Python-dependent cold planning. The isolated integer source reader handles one pinned script and independent arithmetic programs with an empty cache. Preserve ordinary execution, protected recipes and the existing fallback for every decline. Verify the complete package before expanding the source subset.

[Source84](NATIVE-SOURCE-2026-12-21.md) retains 159 native completions with a full fresh package and 159 EXE-only repeats. One starts with only the EXE and no cache. A direct source reader now shares the integer instruction set and guarded output. The full package matched 1,416 generated cases. First-request worker planning is the next experiment. Verify native completion on the first request separately from reuse, and preserve the child for unproven programs.

[Engine85](NATIVE-ENGINE-SOURCE-2026-12-21.md) verified 159 resident histories, one first-request native completion, 477 outputs, 168 records, 114 checks and 37 opcode cases. All 2,832 generated worker requests matched stock on output, status and final error class. The six supported independent cases showed faster first requests. Full worker time rose 0.42%. Prioritize planning shared across larger programs and measure the extra work on unsupported sources.

[Facts86](NATIVE-RECORD-FACTS-2026-12-21.md) held all 159 worker histories, 477 outputs, 168 records, 114 checks and 37 opcode cases. The full package completed 159 natively on fresh caches. The EXE alone still needs a populated cache for 158. Fresh and repeat wins over stock held at 152 and 159. Prioritize broader interpreter-free source planning and measure unsupported requests. Profile graph construction separately for expensive planners.

[Views87](NATIVE-SOURCE-VIEWS-2026-12-21.md) reached 20 empty-cache EXE-only starts and 20 immediate native worker starts. All 159 complete natively with the full package and repeat with the EXE alone. The full explicit pass beat stock on 153 fresh and 159 repeat launches, 2.728× and 9.101× aggregate. Of the six remaining cold losses, DeltaBlue alone still lost over two launches. Prioritize shared nested sequence iteration and ownership proofs. Continue measuring graph planning and costs on unsupported first requests.

The [operation matrix](NATIVE-OPERATION-MATRIX-2026-12-22.md) keeps the 159 applications as a regression gate and adds 32 complete upstream scripts and a separate generated discovery set. All 191 reached worker reuse. Only 20 could start from the EXE alone. Among 64 generated combinations, 38 reused. The next compiler priority is common private-call and iteration semantics. With definitions first, moving a direct arithmetic expression into a private helper inside a named generator lost all eight measured routes. Preserve lazy evaluation, exception timing and changed inputs. Keep declaration order separate.

[Streams89](NATIVE-STREAM-CALLS-2026-12-22.md) preserved 159 pinned and 32 upstream worker histories. Empty-cache EXE starts stayed at 20 and zero respectively. The broad generated set rose from 38 to 42 reused programs out of 64. All 1,008 numeric stream combinations reused, including 768 with new plans. Next trace the effect of implicit None vs explicit return on exact private patterns and validate genuine nonmatches. Keep interpreter-free startup, changed-input work, process times and worker reuse separate.

[Returns90](NATIVE-OPTIONAL-RETURNS-2026-12-22.md) brought the generated matrix to 52/64. All 191 previous worker histories and all 1,008 stream recipes held. Empty-cache EXE-only startup stays at 20 pinned and zero upstream. Next consolidate closed private helper checks for named streams, then address actual None exits and nested source iteration. Keep checks for effects, scope, exception identity and real changing inputs.

[Helpers91](NATIVE-STREAM-HELPERS-2026-12-22.md) reached reuse on 64 of 64 mixed scripts, 159 of 159 pinned programs and 32 of 32 upstream examples. Empty-cache EXE-only starts stayed at 20 pinned and zero upstream. Prioritize nested sequence iteration with owner and indexing checks, investigate graph planning costs, and use independent scripts to expand the 21 operation targets absent from the upstream sample. Preserve replay for unproven mixed None exits.

[Rows92](NATIVE-SOURCE-ROWS-2026-12-22.md) reached 31 pinned and nine fixed mixed programs with the executable alone on empty caches. All 159 pinned, 32 upstream and 64 mixed scripts reused native code. The original variable group still has zero bare starts. Changing only sys import placement in a separate experiment enabled nine. Next prove binding order at module scope, keep original fixtures, and examine the 128 remaining startup refusals. Stateful repetition and graph planning still have measured costs.

[Strides93](NATIVE-SOURCE-STRIDES-2026-12-22.md) reached 36 pinned, nine fixed and nine changing-input starts without the runtime on empty caches. The 32 upstream scripts still require Python on first use. All 255 programs reused. Next investigate checked private byte sequences and transient integer set cardinality. Keep the seven offline parser observations distinct from measured admissions. Revisit DeltaBlue startup and the 21 missing upstream operation targets.

[Collections94](NATIVE-SOURCE-COLLECTIONS-2026-12-22.md) reached 43 of 159 executable-only starts from an empty cache. All 255 programs reused. Nine fixed, nine changing and zero upstream cases started without Python. Next share iteration for private generator functions and inline expressions. Probe deferred effects, early termination and changed arguments independently. Inversion and local deletion each exposed six more mixed cases in diagnostics. Keep tuple provenance and exact wide sums in scope for hash consumers. Reassess startup of the remaining 116 and expand upstream operation evidence.

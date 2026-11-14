| Matrix population | Native | Declined | Wrong | Crash |
|---|---:|---:|---:|---:|
| Original 1,000, base 7e3b688 | 221 | 655 | 4 | 120 |
| Same original 1,000, accepted b724f6d | 232 | 768 | 0 | 0 |
| Expanded current 1,016 | 235 | 781 | 0 | 0 |

This progress report records completed Steps 1-2 and the independently reviewed S33-S35 backend/reuse experiments. **Step 3 is awaiting the backend decision required by CLAUDE-STEERING.md S33.1. The run is not marked DONE.** Every matrix verdict is from actual construct execution through capture/verify/compile/replay, with native counters; the prototype reach estimate is kept separate.

## What was built and accepted

The isolated clone is based on wave16-inplace 7e3b688c00111a9f4bb7378718aabc4e210d9c72, branch codex/wave17-matrix. Accepted commits are b3aa9cd (executed inventory/pinned matrix gate) and b724f6d (Step 2 soundness/native-compatibility fixes). No other wave clone was edited; product changes touch only lift.py and profiler.py. Load/write-back/start-up paths, profitability policy, permissions and system settings were not changed. No push/global install/network tests were performed.

The installed CPython 3.14.4 inventory covers all requested concrete AST families and keyword/soft-keyword tokens, all public builtin callables/types, all public methods of the ten requested kinds, operator kinds/call forms/effects/exception/async/generator fixtures, and retained hot stdlib entry points. matrix/MATRIX.md and matrix/matrix.json contain per-group and per-row results, reasons, sources, inputs, reference/compiled observations and evidence provenance. Verdicts are input-specific. Native means an observed native entry and identical tested behavior; it does not mean ordinary deployment.

Step 2 binds generated module/record cache keys to stable semantic helper recipes; emits named declines at unsupported typed operations; preserves singleton-only selected Boolean values while compiling truth-only numeric conditions; checks list bounds; represents constant None batch columns; protects mixed int/float precision and shared-NaN tuple comparisons; and retains native chained-comparison evaluation order without introduced walrus inference failures. Five original native rows now decline conservatively (int/float selected and/or and tuple chains). Fifteen prior crashing rows and one prior wrong row become native; the remaining unsafe domains decline.

The four original wrong rows are reported precisely in matrix/STEP2-REACHABILITY.md. Tuple and/or passed existing value verification but lost selected-object identity through direct public lift execution; the tiny fixtures failed profitability and no ordinarily deployed wrong region was observed. Reverse/sort reused a warmed pop binding and were rejected by verification before deployment; direct native replay still demonstrated their wrong results. All four are sound in the current executed matrix.

Independent review: matrix/review-initial.md, review-step2.md, review-step2-final.md and review-step2-third.md. Fail-first and intermediate failures remain raw evidence rather than being erased. The accepted full union passed **2,022 tests and 131 subtests**; matrix/logs/step2-union-v4.* retains output/receipt/audit. The pinned matrix test remains in tests/test_language_matrix.py.

The exact-source four-kernel check used three alternating pairs, fresh saved/AOT processes and five iterations per process; outputs match the reference bit-for-bit, native/AOT counters match the expected multiplicity, and no JIT/fallback/not-found/batch activity occurs. Median base/candidate ms: Barnes 33.796/34.652; fannkuch 14.584/14.189; FFT 1.480/1.430; raytrace 3.147/3.315. The short cohort is a correctness/control check; no speed gain or statistically resolved neutrality is claimed. Raw noisy raytrace samples remain visible. Evidence: matrix/step2-kernel-check/summary.json and companion files.

## Direct-call and reuse question: actual result

**Extending Numba works:** a custom typed NRT-owned PyObject model with CPython-API intrinsics compiles through nopython and the unchanged vendored AOT builder. Its fresh AOT extension runs without importing Numba. Unchanged types.pyobject remains unsupported, while generic forceobj works JIT-only here. This supersedes the broad initial S33 feasibility conclusion; it does not implement an automatic product backend.

All figures below are complete-call microsecond medians from the same three alternating pairs under audited TIMING.lock (`s35-combined-pairs-v2`). All compiler/error-rendering setup precedes C guard capture. Explicit route counters prove zero Python fallback in nominal timed C calls.

| Complete function | CPython us | Object-mode direct entry us | Handwritten C us | Managed-object AOT us |
|---|---:|---:|---:|---:|
| chaos.GVector.__str__ |0.228190|0.242605|0.223495|0.371820|
| json_loads.mutate_dict |18.936600|27.542600|13.063400|not prototyped|
| mdp.applyHPChange |0.514405|0.751975|0.207320|not prototyped|

The string C difference is unresolved (about2%); dict/HP diagnostics show1.45x/2.48x ceilings for guarded exact domains. All14 C behavior cases pass with identity, mutation/Random state,10000 success/error-refcount calls, weakrefs/finalizers, six extra guard/unwind witnesses and16 GC invalidation probe pairs. Counterexamples and superseded cohorts remain raw evidence. The extension model passes the same four string cases, output ownership, success/error refs, child and reverse-operand finalizers in both JIT and AOT; its tiny string call is slower than CPython. See matrix/direct_calls/COMBINED-BOUND.md for specializations, exact guards, limits, raw timing/route counters and sized choices. Scope remains diagnostic, not universal arbitrary-object semantics.

Plain installed numba.njit executed all781 current declined rows with unchanged source/fixture arguments: **170 compile and match,37 compile but differ,574 do not compile,zero unresolved oracle errors**. The original655 subset is153/23/479 by ID. Largest matching groups:55 methods,34 comparisons,14 builtins,12 boolean,11 operators,11 augmented,9 statements. All row IDs and product blockers are in matrix/PLAIN-NUMBA.md. Existing Numba support is therefore substantial; strict identity, bigint, mixed precision, public result types and error behavior still need guarded product integration. Five typed-dict returns are differences despite equal contents; dedicated scalar identity rows differ. This is fixture coverage, not a claim of complete construct support.

These prototypes make **zero production matrix rows newly native**. Earlier548/655 object-route reach is still an explicit overlapping syntactic estimate, never measured new coverage. The153/655 direct-njit matches are measured and are not added to548. Current product whole functions remain0/3 native in this diagnostic selection. The375 held-out source-definition denominator below has no inferred native share.

Recommended next choice is to reuse native Numba support plus managed-object intrinsics (estimated800-1500 shared adapter/guard/ownership lines, then300-800 for a first primitive slice). A whole-function C emitter remains a1500-3000-line alternative; native-kinds-only first is600-1200 lines. These are sized designs, not accepted implementation. S33.1/S34.3 reserve this decision for the user. Per S34.3, borrowed string/bytes ceilings can proceed independently while that decision is pending.

Installed Numba0.68.1 still marks pycc pending deprecation; the vendored builder replaces its wrapper/build layer and retains Numba compiler/runtime dependencies. PIXIE has a0.0.1.dev0 development release, incompatible LLVM dependencies and documented Linux/macOS targets; it is not a Windows drop-in replacement here. Primary-source evidence and exact scope are in matrix/extension/AOT-STATUS.md.

## Remaining work, with time and ordinary-source weights

matrix/STATIC-FREQUENCY.md and static-frequency.json give top-40 matrix rows and grouped features, own/stdlib counts, exact source/matrix hashes, all 1,016 mappings, zero skipped files and the source manifest. There are 375 function definitions in 40 available held-out-owned files and 340 total own/possible-imported-stdlib files. Shim code is excluded. Receiver types, computed boundary predicates, binding/shadowing and dynamic imports are not inferred; overlapping syntactic counts are not additive or runtime support proofs. A future capability must execute/join whole-function before/after native counts to this denominator, with unexercised definitions explicit. No Step 3 capability has landed to trigger that before/after acceptance yet.

Historical wave14 capture/verification/deployment are not current wave17 results: at two iterations final other37 has 2,483 captured / 177 verified / 0 native reached, with pprint 47 / 2 / 0 separately; at twenty iterations two of 33 programs actually reached native regions. No new held-out cohort has been claimed in this run. The next capability must rerun touched programs, compare profiling on/off behavior, report captured/verified/deployed separately and list next first failures.

| Remaining capability / route | Historical hot complete-call candidates (overlapping seconds; not additive) | First usable slice and estimated size |
|---|---|---|
| Dict/set plus graph eligibility | pprint._safe_repr 3.773; Battle.evaluate 1.954; meteor.solve 0.135 | Guarded boxed objects or finite-universe set masks; 1.5-3k lines for first container/control slice; capture and callbacks are separate blockers |
| Closures/callable values | SymPy cache wrapper 0.953; MDP topoSort 0.703; Fraction.forward 0.304 | Owned guarded environment/call entry; 1-2k shared call/environment lines plus nested-body lowering; aggregated closure instances cannot be ranked individually from retained data |
| Immutable bytes | a85decode 0.936; _85encode 0.570; _b32decode 0.346 | Borrowed immutable buffer + checked scans, allocate result once; 1-2k lines for first read/codec primitives; base64 concentration must be reported |
| C builtins/methods and keyword/variadic binding | Decimal pi 0.366; factorial 0.329; regex block1 0.012 | Boxed direct calls with exact binding/ownership/guards; 1-2k shared lines, or whole-function emitter route above; no float Decimal surrogate |
| Unicode strings and formatting | textwrap.dedent 0.00108 explicit string-method control; ordinary-source f-strings and formatting counted separately | Borrowed Unicode kind/data or boxed CPython operations, then formatting; 1-2k first slice plus format parser/semantic work |
| Generators, async and larger statement forms | Retained generator/waiting envelopes are not simple compute bounds | Explicit continuation/frame/exception design required; several thousand lines per major subsystem; no implementation or weight fraction credited yet |

These are plans/sizes, not completed capabilities or timed ceilings. S32-ceiling-selection-review.md supplies exact source/input recipes and weight caveats. S32 requires the three-version hottest-function ceilings before each representation DESIGN; native string/bytes ceiling experiments can proceed while product implementation awaits the S33 backend choice. Existing bytes first-decline own-time association is 1.255295 s, of which base64 is 1.254785 s; leaving it out gives 0.000510 s. The failed fastapi busy-wait is excluded from aggregates/rankings. Primary-entry inclusive envelopes overlap and are never summed as unlocked time. C builtin/method individual counts were not serialized by wave14; all public methods are tested, with unavailable counts recorded unknown.

## Open soundness limits and run status

The clean matrix is finite execution evidence, not a proof of all Python values or alias graphs. General scalar argument/return identity outside the witnessed and/or domains, arbitrary object graphs/hooks, NaN payload details, unexercised signatures, and new callback/ownership rules remain explicit wider limits. Non-numeric chains and some otherwise-safe large integer chains conservatively decline. The named-decline policy must remain strict; unexpected backend failures are not relabeled as unsupported merely to clear tests.

No Step 3 item has been closed as "missing analysis." The missing backend/analyses are sized above and remain work to implement after the explicit S33 decision. Per S33.1, implementation is awaiting that decision; there is no CHECKPOINT DONE yet. TIMING.lock is released after every measured job, and audit receipts include before/after atomic-acquisition no-competing-workload checks. The only stopped process was this run's verified idle waiter to resolve mutual coordinator waiting; no other process was touched.

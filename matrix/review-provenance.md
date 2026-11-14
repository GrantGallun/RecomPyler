# Shared provenance independent review

Status: final independent neutral-source review approved at the hash below. Historical findings and corrections follow. Unicode capability acceptance remains pending.

Scope: S47 shared layer and S49 numeric exemption. The reviewer read the
neutral design, shared requests, corpus inventory, and existing text adapter.
The layer exposes conservative compile-scoped source facts; runtime layout,
callbacks, rooting, and durable AOT identity remain separate obligations.

## Required review checks

1. Original-source binding must include the analyzed AST itself. Existing
   analyze(fn, node) rebuilds the function source but accepts a separate node.
   Verifying fn then analyzing another node is unsound. Prefer owning parsing
   inside the binder and rejecting foreign sites. Decorators, dedent offsets,
   missing positions, nested code, and folded constants need evidence or
   decline. Constant origins use original code-index paths, never equality.
   Complex fingerprints need IEEE bytes for both components; repr loses NaNs.

2. Unknown means possibly aliasing every relevant external/unknown origin,
   not merely no equal descriptor. Overloaded operators may return an operand.
   Operation origins do not imply freshness. Assignment chains share an
   origin; two allocation sites outside loops may be distinct, but repeated
   execution of one loop site does not establish one dynamic instance.

3. Joins retain every incoming possibility, including implicit fallthrough,
   zero iterations, for targets, continue/break exits, skipped loop else.
   Unsupported try/finally, with, walrus, closures, and generators must not
   leave an apparently valid whole-function summary. Inner scope returns
   and stores must not accidentally become outer scope facts.

4. Escape is recursive through structural children of returned, stored,
   yielded, or call-passed aggregates. Unknown calls can retain every reachable
   object. Calls nested in expressions invalidate facts before subsequent
   siblings evaluate. External arguments/paths may alias until guards prove
   otherwise. Attribute paths do not prove descriptor-free reads or stable
   physical cells. Direct-store roots/topology/retirement stay with consumers.

5. Summary fields recursively contain only inert primitives/descriptors:
   no AST/function/namespace/class/default/closure object graph. Primitive
   IDs are not ownership witnesses after objects die: fresh resolution must
   pin a witnessed ancestor or otherwise reject recycled IDs. Formal
   substitution recurses through path bases, children, unions. Virtual field
   transfers remain unknown without a consumer-proven transfer.

6. Exact builtin int/float/complex identity is exempt. bool/subclasses are
   not exempt. Numeric value tests check type and IEEE bits for both complex
   components, signed zero and NaN payloads. In-region possible numeric
   identity observations decline, including transitive calls. Comparison
   against a proved singleton is allowed. Source alone cannot prove exact types.

## Concrete cases

Added provenance-cases/wave17-matrix-review.py with 22 functions documenting
alias/escape/CFG/identity obligations: dynamic allocation sites, shared and
distinct lists, external alias stores, callback invalidation between tuple
siblings, descriptors, overloaded operations, nested escape, S49 observations,
loop else, for targets, unsupported finally/walrus/closure, folded constants.
Each needs a sound answer or explicit decline in the frozen corpus receipt.
Source/AST mismatch and dependency-ID recycling need API-level tests.

## Existing adapter migration concerns

_text_owners.py retains namespace/builtin dicts and constant objects, assigns
numeric/counter producer tokens, and has a separate source dataflow. Namespace
retention and heuristics must not survive in neutral summaries. Per-call
materialization may resolve/pin current owners under guards. S49 removes
numeric tokens, while tuple/str/bytes and every other nonexempt result keep
exact selected/allocated identity obligations.

## Acceptance pending

Need implementation diff, fail-first output, focused tests covering every
shared corpus function, correction of review findings, and complete
frozen-source receipts before approving the standalone layer commit.


## Implementation review: blocking findings (first revision)

A single-process below-normal API probe against the first implementation
confirmed these six issues. This diagnostic is not a frozen acceptance receipt.
The corpus now has 26 reviewer functions, including four new direct witnesses.

1. joined_aggregate_escape returned valid=True, may_escape(argument(1))=False,
   may_escape(argument(2))=False. join drops both aggregate children, so neither
   returned child escapes according to the query. Preserve union child escape
   reachability without pretending the children have correlated indexes.
2. indirect_numeric_observation with callback FunctionType and x int returned
   identity_safe=True. Unknown callback can inspect the exact numeric child
   inside the tuple. Recursively inspect reachable actual descendants, and
   treat unknown descendant kinds as unsafe.
3. overloaded_add_selects_left returned may_escape(False) for both operands.
   Overloaded arithmetic can retain/return either operand or inspect identity.
   Operation descriptors are not fresh, but callback escape/effect/observation
   obligations are still unrecorded. Attribute/subscript and rich comparison
   operations need the same careful callback treatment or explicit decline.
4. annotation_without_value returned singleton None instead of argument(0).
   A local annotation without a value performs no assignment. This is a
   definite incorrect source fact, independent of runtime type policy.
5. mutable_children_after_call still returned child argument(1). The callback
   can mutate the list. Mutable structural facts must be invalidated, including
   aliases/nested mutable children, or summary use must explicitly decline.
6. repeated_while_observation returned identity_safe=True for FunctionType/int.
   The test is analyzed only before widening. On a later iteration the callback
   receives the numeric argument. Model repeated tests under widened state,
   or refuse this CFG before giving a whole-function identity certificate.

Current test_corpus_all_facts_or_decline asserts only valid OR reason. It does
not check any case's documented identity/escape/type facts and passes all six
wrong positive answers. Add explicit regressions and a corpus contract mapping
that distinguishes a proved fact from an unresolved answer; valid source parse
alone is not a passed provenance case.

Review result: blocked pending corrections and their independent re-review.

Second below-normal probe confirmed four additional positive-fact defects:

7. selected_structural_child_escape returns (a,)[0] but may_escape(a)=False.
   Element provenance loses structural child reachability. A path must preserve
   possible selected-child origins or conservatively escape/unknown them.
8. raised_argument_escape raises its argument to the caller, but may_escape
   for that argument is False. Exception propagation is an escape root too.
9. mutable_children_after_store certifies child a after value[0]=b. Invalidation
   is required for direct stores as well as arbitrary calls.
10. varargs_origin is misclassified as global args if that global exists.
    Bind variadic/keyword dictionaries correctly or explicitly refuse those
    signatures. The corpus also contains kwargs_origin for the paired case.

The reviewer corpus now has 31 functions. Conservative explicit declines are
acceptable for these shapes. Wrong facts are not made safe by absent consumer
integration. Additional binder hardening should include co_flags and verified
position correspondence, so a code.replace generator/coroutine or linetable
change cannot silently reuse a certificate for different execution behavior.

## Re-review of first corrections

The first corrections address union reachability, direct expression operators,
recursive aggregate observations, source flags/positions, annotations, and
variadic signatures. No acceptance yet: three more API probes failed:

11. subscript_key_observation(container, key) reports may_escape(key)=False
    and identity_safe=True for a custom container type and exact int key.
    __getitem__ may retain/return/observe key. Observe and escape index/slice
    operands as well as the receiver, unless a consumer supplies a typed proof.
12. augmented_operator_escape reports neither operand escaped and identity
    safe=True for custom left/exact-int right. AugAssign bypasses the ordinary
    BinOp bookkeeping; __iadd__ has arbitrary callback/selection behavior.
13. substitute(argument(0), {0: aggregate_actual}) discards actual children and
    contained reachability. Direct formal returns and path parent transfers
    must preserve actual descendants conservatively, not just root origins.

The corpus now contains 34 reviewer functions. Additional callback sites to
cover or explicitly decline include truth conversion, iteration/unpacking,
set/dict hashing and starred aggregate expansion. While test allocations are
repeated dynamic sites too; body-only loop_depth cannot certify them as
single-execution allocations. The current corpus smoke test still does not
check documented case facts: its valid-or-reason predicate alone is not a
shared corpus acceptance gate.

## Re-review of stable green-v5 source

The previous 13 confirmed issues are corrected or conservatively narrowed.
The explicit pure_sites API is acceptable as a conditional proof mechanism:
assumptions are exposed, unknown defaults remain conservative, foreign sites
are refused, and each consumer must independently guard every assumed original
site's exact types, effects and dependencies before using its facts.

Acceptance remains blocked by these independently reproduced cases:

14. dictionary_hash_callback and set_hash_callback report identity_safe=True
    although custom hashing/equality invokes arbitrary application callbacks.
15. starred_iteration_callback reports identity_safe=True although iteration
    during expansion is arbitrary, and fixed child cardinality is unproved.
16. raised_class_callback reports identity_safe=True although raise may
    instantiate an exception class with arbitrary constructors.
17. A custom metaclass __eq__ can make identity_observable(...,
    exact_type=NonNumber) return False, incorrectly granting numeric exemption
    and executing application equality in the guard. Use identity-only type
    comparisons. identity_safe must also avoid hashing arbitrary class tokens
    with custom metaclass __hash__.

Four protocol witnesses are now in the corpus (38 reviewer functions total).
The safe constant fingerprint change was independently probed: a custom
co_consts object declined with no __repr__ call. Add co_exceptiontable to the
source fingerprint too: exception control flow can change independently of
opcode bytes/flags/positions/constants. The reviewer did not execute malformed
bytecode as a probe.

## Final structural re-review before standalone acceptance

Protocol and metaclass guard corrections now address findings 14-17. Frozen
corpus-v2 is complete/unchanged and reports 41 passed, with explicit per-case
proved or declined contracts. The initial smoke test is no longer the sole gate.
The reviewer has not approved the layer because one further concrete transfer
class is unsound:

18. Destructuring trusts structural children of Set/Dict as ordered iteration
    members. Exact CPython set_unpack_order(2,1) returns (1,2); the summary
    certifies argument(0),argument(1), i.e. (2,1). dict_unpack_members certifies
    a key/value pair even though one-key dict iteration raises ValueError.
    Only unstarred Tuple/List sequences support this positional transfer.
19. Starred displays also lack fixed child positions. For
    [*prefix, middle, *suffix], prefix=(),middle=9,suffix=(1,2), destructuring
    produces (9,1,2), but three AST children falsely place middle second.
    Preserve reachable children as contained facts, never positional children.
20. Dict **mapping protocol runs before later sibling expressions. Account for
    that callback when visiting the expansion so later global facts cannot
    retain a pre-callback owner certificate. Default refusal alone must not
    license a wrong per-point fact for a future consumer.

Four additional corpus functions cover these issues; the reviewer corpus now
contains 42 functions. A consumer proof that hashing/iteration is pure cannot
repair the unordered/expanded positional transfer: those facts need correction
in the shared layer itself before its standalone commit.

21. Dependency guards truth-test defaults/kwdefaults/closure. A confirmed API
    probe assigned an empty tuple subclass with application __bool__ to
    fn.__defaults__: dependencies_match returned True and ran the callback.
    Use identity checks against None to refuse such dependencies before any
    truth conversion (or an explicit exact inert container check).


## Final independent source signoff

Approved for the standalone neutral layer at SHA256
9e9f189919b2fddbc1244f5061646d49dfc0c7a121888ad4c3f7dad7b8c71b3e.
No unresolved source soundness blocker was found in the final correction pass.
Findings 1-21 above are corrected or conservatively declined. The later
formatting and keyword-expansion witnesses are included in
wave17-matrix-followups.py and their retained red/green regression sequence.
The reviewer corpus file has 43 functions; the full frozen corpus has 122.

Verified evidence: matrix/provenance-final-aot-v3/complete.json is complete,
exit_code=0, unchanged=true. Its stdout reports exactly 318 passed, 2 xfailed,
24 warnings. The per-function corpus receipt reports 17 proved and 105 declined
with explicit obligations; declined cases are not counted as proved support.
Current provenance.py and _text_owners.py SHA256 values match that receipt.
The adapter hash is
8eb0b3f935f40e3c46bcde5c0561e224e92c2a607cdeb0105fb3383fdbe3c574.

The neutral layer retains weak dependency witnesses and primitive descriptors;
expired/nonweak/default/closure dependencies decline without application truth
or equality callbacks. Code scopes prevent cross-function constant/allocation
collisions. Formal substitution preserves existing actual owners and declines
callee allocation producers without a dynamic invocation proof. Source binding
covers executable constant recipes, opcode/flag/stack/exception metadata and
normalized instruction positions. Unknown protocols record effects, recursive
escape and identity refusal, including formatting and expansion order.

The pure_sites mechanism is a conditional proof API. The Unicode adapter uses
shared dataflow and supplies assumptions under its existing exact argument,
namespace/dependency, receiver, observer and native type-stability guards.
Numeric owner exemption depends on the existing _unstable exact-kind/overflow
gate running before safe(); safe() alone is not a numeric fidelity verifier.
The suspected mixed int/float probe was independently tested at lift's public
boundary and correctly declined on first and warm calls; it is not an open
value defect. bool/None/str/bytes/tuple identity remain nonexempt.

This source signoff does not accept the Unicode capability or any speed/coverage
claim. That still requires its pinned union/matrix/held-out accounting and any
required deployment/timing evidence. Copying the corpus for self-contained
clone tests requires one final completed unchanged layer gate before the
separate layer commit; any product source change invalidates this hash signoff.

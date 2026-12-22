# RecomPyler optimization rules catalogue

Shared by every run. One row per rule. A rule is a rewrite the compiler may
apply to generated code, and it always has the same four parts:

- **Fact**: what must be true for the rewrite to preserve Python behaviour.
- **Source of the fact**: proven from the code (costs nothing at run time),
  or guarded once at region entry (the checked version runs if it fails).
- **Emitted form**: the cheaper representation or operation.
- **Evidence**: the measured bound (unsound hack or hand-written ceiling)
  and, once built, the achieved gain and how many sites it fires on across
  the 49 workloads.

Rules of the catalogue:

1. Nothing enters "built" without a measured gain and a reach count.
2. A rule with a bound but no sound implementation is "open", never
   "rejected because Python requires it". Rejection needs a measured reason.
3. Memory safety facts are proven or guarded, never deferred to rollback.
4. Strict Python results are the default. A rule that changes results for
   some valid input is listed under "opt-in" with its bound.
5. Every run that builds, bounds or rejects a rule updates its row in its
   own copy and reports the change in its RESULT checkpoint; the
   orchestrator merges accepted changes here.

Status values: `built` (in an accepted source), `open` (bound measured,
not built or built below bound), `candidate` (known technique, no bound
yet), `rejected` (measured no gain, with the evidence), `opt-in`.

## 1. Facts (the shared analysis layer)

| Fact | Meaning | Have today | Missing |
|---|---|---|---|
| F1 range | Interval of an integer value relative to constants and stable lengths | Shared guarded affine/geometric and dependent-stride analysis; stable extents and permutation content (wave15) | Carry-dependent bitreverse j/k; arbitrary joins/products and shrinking geometric loops |
| F2 non-escape | An object or list is never observed outside the region or by identity | Shared Facts API; monotone instance origin/capture/identity/return/mutation summaries across calls and recursive groups; immutable per-analysis structural caches (wave16) | Conditional first-escape materialization and virtual receiving containers/child slots |
| F3 dead-before-rebind | The old value of a name is unused when the site executes again | Shared existing F2/F3 dominating-owner/iterator/captured-method facts; per-copy equal-owner certificate (wave15) | General liveness outside admitted private stable-buffer copies |
| F4 kind stability | A value is always int or always float on every path | Shared real-tag guarded function versions, checked miss bodies, defining-use boolean proof and immutable conversion headers (wave15) | Fixed layout/ABI through all joins; general mutable/unknown field effects |
| F5 effect summary | What a callee may read, write, raise or observe | Typed checked-IR lifetime/field mutation/return summaries, cached scalar clone validation (wave15), and conservative no-Virtual scalar identity certificate (wave16); census57hold/1703unknown remains separate | General unknown-call effects and virtual container summaries |
| F6 sole owner | No other reference to an object exists at entry | Census: 0 hold, 201 fail, 59 unknown | Entry guard design (reference count or allocation-site proof) |
| F7 stable layout | A Python object's class, field set and container storage do not change during the region | Loader validates types per call by copying | In-place guard and invalidation (wave 13 IN-PLACE-DESIGN.md) |
| F8 distinct elements / loop independence | Iterations do not interfere | Census: 2 hold, 233 fail | Needed only for batching and vector rules |
| F9 failure-free | The operation or region cannot raise or take a fallback exit | Shared guarded per-copy physical kind/extent proof, safe after earlier unrelated status failure (wave15 R4) | Whole-region failure freedom and unknown callee effects |

## Tier-0 masked integer arithmetic

| Rule | Required facts | Emitted form | Evidence on Windows x64 |
|---|---|---|---|
| Arithmetic followed by a bitmask | Integer add, subtract, multiply, left shift, or multiply followed by add or subtract. The result feeds an AND with a nonnegative signed 64-bit constant. Shift counts are constants from 0 through 63. The intermediate is overwritten, no branch enters the sequence, and the function has no partial-resume metadata. | Look up a two- or three-operation sequence in the typed instruction stream. Emit one native template that computes the low bits and applies the mask. | Four shift sites in Monte Carlo matched across 12 benchmark programs. All 12 produced the same output as stock CPython. In 32 alternating pairs of installed native calls, Monte Carlo took 4.03 ms with the primitive instructions and 3.84 ms with fusion. The portable runner executed 16 subsequent calls at 4.23 versus 3.95 ms per call (19 alternating pairs). The single-call warm portable launcher took about 38.5 ms in both builds across 19 pairs. |
| Checked multiply followed by add | Both intermediate and final overflow remain observable. | Kept the primitive instructions after testing a combined template with both checks. | On a 2.5-million-iteration accumulation loop the combined template took about 2.4 ms versus 2.2 ms for the primitive instructions. |

## Numeric classes in the opt-in Windows launcher

| Rule | Required facts | Emitted form | Evidence on Windows x64 |
|---|---|---|---|
| Mutable instance fields | Closed class, fixed constructor stores, stable numeric types and no object escape from the script. | Allocate scalar slots at construction. Inlined helpers and aliases share those slots. Snapshot reads before possible mutations. | One particle allocation site. A million steps took 11.56 ms warm versus 102.28 ms in CPython. Ten cold steps took 42.64 ms versus 30.69 ms. |
| Private list of records | A range comprehension constructs a fresh instance for each row. Numeric fields have fixed types and consistent order. | Build one private array per field. Iteration and indexing retain the row location across inlined methods. | One comprehension with two fields in particle cloud. Creating, updating and reducing 250,000 records took 9.66 ms warm versus 89.59 ms in CPython. |
| Growing record list | Each append directly constructs a new object of the same class with identical numeric field types. | Grow each field independently, keep references by row and resolve negative indices before growth. | One filtered append site in particle batch, 40,000 records and 60 updates, warm scalar 11.47 ms versus CPython 160.77 ms. |
| Private column SIMD | A straight-line range body uses only current-row accesses and invariant scalars with checked buffer lengths. | Forward stored values by column and use the shared AVX2 emitter for the full groups of four. | One inner loop in particle batch covered 2,399,760 updates. Warm 6.16 ms versus scalar 11.29 ms, 24/24 wins. |
| Ordered private reductions | Only the last addition or subtraction reads the running total. All term inputs are invariant or indexed by the current row. | Evaluate packed terms into a bounded buffer, then fold in source order. | One reduction in squared error and one in particle batch. Squared error warm 7.01 ms versus scalar 7.55 ms, 20/24 wins. |
| Sized comprehension | Exactly one append for every iteration of a zero-based range. | Initialize columns to the final length and emit checked stores by row. | One comprehension in particle cloud (two columns) and one in squared error. 400,000 particles took 7.43 ms warm versus 11.05 ms with growth. |
| Direct list SIMD | A private sequence supplies a current element by value. No part of the update changes its extent. | Share range lowering for scalar comprehensions and bind the sequence element for reductions. Negation and absolute value use sign-bit operations. | Two loops in deviations, warm 9.00 ms versus scalar 12.16 ms in 22/24 wins. |
| Single-use numeric transformation | One complete traversal, pure scalar operations and unchanged captured inputs. | Pass each transformed value into its consumer without allocating a result column. | One intermediate in deviations, 8 MB removed. Warm 7.62 ms versus 9.00 ms in the preceding two-loop build. |
| Closed scalar output | Only print consumes the terminal result. A top-level module helper fits the 1,024-byte limit, with the existing total resource bounds. | Emit ordinary scalar output or one checked fixed precision. | Three initial benchmark functions with a print driver. Warm Mandelbrot 11.12 ms vs ordinary 35.95, Monte Carlo 8.18 vs 37.28, integer dictionary DP 9.56 vs 38.92. |
| Built-in scalar math | The bundled interpreter has a built-in math module and the source binds sqrt or fabs without an alias. | Reuse the checked square-root and absolute-value templates. Negative roots fall back to Python. | Spectral norm 8.06 ms warm vs ordinary 37.27 ms, 24/24 wins. Together with scalar output, four of 12 benchmark functions qualify. |
| Numeric return fields | Inlined returns have a common numeric layout. Only the final print uses the formatted text. | Copy return values to shared slots, snapshot interpolated expressions and render checked fields together. | Fannkuch 36.69 ms vs ordinary 76.37 ms and ray tracing 5.82 ms vs 36.90 ms warm. Both won 12/12 pairs. |
| Missed native execution | A hot function has no native plan or only partial coverage. | [Search and replay](docs/COVERAGE-SEARCH.md) tries single and combined rewrites in temporary copies. Require matching output, more measured native work and a repeatable process gain on unchanged inputs before crediting a compiler fix. | The named window replay won 16/16 pairs. An index alias still blocked 17,919 region entries. |
| Direct slice consumers | A temporary slice feeds a guarded builtin at loop entry. | Resolve bounds after the loop variable is stored. Share a traversal only for identical operands and callback-free operations. Check both eliminated slices and shared traversals. | The [consumer audit](docs/COVERAGE-AUDIT-2026-12-15.md) won 104 of 104 targeted pairs. No direct matches appeared in 147 pyperformance slice sites. Check downstream uses with `tools/kernel_lab/slice_inventory.py` before extending this path. |
| Sliced index views | A local or constant slice feeds an immediate indexed consumer. | Adjust bounds once per row and read directly by stride. Only publish a tuple after all selected keys pass validation. Keep a resume point after each exchange. | The [view suite](docs/COVERAGE-AUDIT-2026-12-15.md) won 58 of 64 pairs. N-Queens size 9 fell from 345.567 to 198.429 ms. |
| Indexed loop updates | A range supplies an index for short sequences of integer list updates or a suffix rotation. | Advance in bounded batches. Preserve the iterator and resume after the last committed store. Track native steps separately from region entries. | The [scan suite](docs/COVERAGE-AUDIT-2026-12-15.md) won 58 of 63 pairs. N-Queens size 9 fell from 509.426 to 370.973 ms. |
| Equivalent indexed forms | Vary the index container and the temporary collection while keeping the operation and data fixed. | Share signed index lookup, recognize a private comprehension consumed directly by a builtin, and test actual region counts. | The [variant audit](docs/COVERAGE-AUDIT-2026-12-15.md) reached 12 of 12 controlled cases, up from 5. |
| Indexed tuple construction | A tuple consumes a pure indexed generator with a private iterator. | Validate up to 256 indices, reserve once and copy owned references. Let Python handle the first yield, exhaustion and tuple conversion. | N-Queens size 9 session process 493.906 to 436.322 ms. See [coverage audit](docs/COVERAGE-AUDIT-2026-12-15.md). |
| Indexed generator reductions | A loop consumes a captured row through a pure indexed sum or distinct count. Check exact builtins, integer values, observation state and a bounded range. | Advance the producer once. Recheck after advancing, then either compute the reduction or resume at the original assignment with the same row. Count only eliminated generator entries. | External N-Queens at size 9 reached 362,879 native reductions. Session process 583.253 to 487.519 ms. Weighted rows 96.286 to 44.411 ms. See [coverage audit](docs/COVERAGE-AUDIT-2026-12-15.md). |
| Private numeric list operations | Closed scalar loops own the list storage. Prove that reusing a full-copy destination preserves aliases. Bind supported list methods before branches. | Support stepped ranges, clipped insertion and full copies. Normalize both bounds of a reversed prefix assignment and fall back when the lengths differ. | External Fannkuch at size 9 reached one native entry from zero. Warm launch 268.194 to 68.497 ms, 12/12 wins. See [coverage audit](docs/COVERAGE-AUDIT-2026-12-15.md). |
| Two numeric sequence signatures | Small read-only loops with one to four homogeneous integer or float sequence inputs and a scalar result. Independently lower both variants with matching entry guards and return location. | Select once from the first nonempty exact list or tuple. Validate every input before execution. Keep the original Python fallback and never retry after running a body. | Alternating FontTools vectors reached 160/160 native calls from 80/160. Whole session process 88.673 to 49.832 ms, 12/12 wins. See [coverage audit](docs/COVERAGE-AUDIT-2026-12-15.md). |
| Numeric reduction with integer zero | First read of the zero seed is a floating update on every nonempty path. Guard every zipped input and retain integer fallback for an empty traversal. | Use the same zero bits and floating arithmetic on the recurrence edge. Preserve existing integer plans when types are ambiguous. | Installed FontTools vdiff_hypot2, 0 to 300 native hits. Whole warm process 786.026 to 554.626 ms including imports, 6/6 wins. |
| Numeric tuple inputs and repeated callbacks | An exact tuple unpack binds read-only fields. A sequence may change element representation only when all uses already convert to float for arithmetic. | Bind checked fields to native slots. Recheck a wrapper when its callback changes. | External pyperformance spectral-norm functions, 0 to 5,200 native session hits. Process 92.366 to 38.528 ms, 12/12 wins. Warm run 52.436 to 40.399 ms. No added hits on the in-tree 12-program suite. |
| Private buffers with independent lifetimes | Separate known private allocations, prove each index and guard against crossing a lifetime boundary. Keep an array whose later arbitrary read requires it. | Apply scalar history per owner, reuse slots across disjoint traversals. | Compared with storage-entry-1215, 10 pairs each, coupled job 14.508 to 8.775 ms, mixed 11.653 to 9.218, sequential 15.434 to 9.402. |
| Materialization at list return | Every element of a private integer or float list was written once from a fresh numeric value. Reject shared references, type coercion and conditional stores. | Box only on return, discard partial results on failure and restart Python for overflow. | 250 calls per job. Integer 152.804 to 60.857 ms, float 153.998 to 93.547, scratch feeding list output 286.465 to 67.029. Previous release ran these session jobs in Python. Keep the existing warm-cache policy for simple returns. |
| Scalar arguments across standalone calls | A checked store dominates a direct call. The leaf reads one array exclusively at the same immutable index argument. | Specialize a separate scalar frame. Omit unobserved list contents while retaining allocation and bounds checks. | Windows x64 executable vs eab15ea4, 12 pairs. Indexed helper with five million iterations 9.056 to 3.997 ms, 12 wins. |
| CUDA for repeated FP64 arrays | Independent finite contiguous arrays, supported operations, default FP mode, verified bindings and estimated savings after copies and setup. | Emit separate rounded PTX instructions, check each arithmetic result, copy back private outputs only on success. Keep the CPU paths on decline. | RTX 5080, 12 jobs of 1,048,576 elements and 2,048 steps per session. CPU AVX2 1157.715 ms vs automatic CUDA 543.348 ms, six paired wins. No material overall gain on the standard 12-program suite. |
| Circular storage for long recurrences | All paths overwrite the current element, no previous current value is needed, and masked history fits 1,024 words. Branch at 131,072 elements after measuring a seven-size sweep. | Use a power-of-two inline ring on large inputs, retain the original loop for short inputs, and keep the allocation probe and original logical length. | At the cutoff, lags 4, 15 and 256 improved native job time 1.604x, 1.787x and 1.656x in 8/8 paired wins each. The earlier unconditional ring lost about 6% on two short inputs. |
| Warm storage entry through anonymous callers | Script-local caller lacks a module binding and cached recipes exist. Use bounded CALL events on executed paths, then validate the recipe, identities and input guards. | Reuse cached size-dependent loops even when they own a descriptor. Install upon observing the first call inside a generator. | Against storage-1215, 12 paired warm process wins each. Two-word recurrence 256.648 to 44.816 ms, branching 245.163 to 53.465, helper writes 65.652 to 49.642, long delay 356.461 to 54.704. Standard 12 cases 0.989x process and 1.003x job across 16 pairs. |
| Scalar history on branching paths | Track exact index offsets at each join, distinguish possible from mandatory stores, and check minimum lengths including short-list aliasing. Retain original helper ownership and code checks. | Keep up to two preceding words. Shift on each store or stage through the backedge when needed. An unwritten path contributes the original fill. | Against storage-1215 in 16 pairs, two-word recurrence 32.451 to 16.807 ms, branches 28.290 to 23.925, skipped writes 22.583 to 21.395, inlined reads 34.410 to 21.157 and writes 33.232 to 19.465. Four-word shifts rejected at 0.556x in an earlier 12-pair test. |
| Filter storage planning by projection | Track repeated owner and index pairs through moves. Check whether a hidden write can affect an argument before rescanning its type hints. | Skip planning for swaps of different elements and avoid retrying local-only writes. Full version checks still run on candidates. | Full planning skipped for Dijkstra, retained for Fannkuch. Final 24-pair suite vs original 1.004x process and 1.001x job. Dijkstra job still 8.345 to 8.628 ms with 11/24 wins. |
| One live scratch element | A private filled list has a single zero-based traversal writing each index. Reads of i-1 precede every write and the only supported exit read is the last element. | Seed one raw word from the original fill and keep the last store per step. Empty exit reads and overflow restart in Python. The proof also covers guarded inlined scalar calls. | Against the computed bounds build, rolling sum job 26.042 to 13.852 ms and previous-element sum 25.308 to 14.973 ms. Both won 16/16 at 1,000 native calls on each side. |
| Computed range bounds | Bounded stack analysis locates the outer range call through evaluated arguments. The backedge still requires a unique exact range iterator and checked live locals. | Reuse the partial integer reduction and polynomial paths after Python evaluates the bounds. | One descending odd-square loop went from zero native hits to one closed form. Median job 32.083 to 2.077 ms and process 64.502 to 33.922 ms over 16 pairs against the previous storage build. |
| Reuse of observed storage plans | A guarded buffer actually used SIMD or a private scratch plan ran with a checked size. Verify the recipe digest and reconstruct live bindings on load. | Cache numerical schedules only for eligible buffer loops. Reuse the existing layout route for checked scratch. Short scalar-only calls retain normal tiering. | Against the first storage build, 12 warm pairs improved process medians from 58.495 to 52.086 ms for two writes and 247.681 to 47.560 ms for scratch. Skip analysis for unrelated code. Over 12 standard jobs the combined change vs the original was 1.012x process and 0.994x job. |
| Raw word forwarding | Same versioned base, index and checked length or same fixed field offset, with a live scalar copy and no intervening alias write or observer. | Replace the load with a slot move. Coalesce consecutive same-cell stores across nontrapping work. | Seven loads across four focused workloads, including one coalesced store. One load in Fannkuch across 12 session workloads. Field job 31.284 to 27.802 ms in 7/10 wins. |
| Writable argument recovery | Trace owner through stack copies and swaps after failed lowering. Guard raw writable buffers, backing ownership and disjointness at entry. | Reuse the existing scalar and vector pipelines for augmented assignments. | Two newly compiled workloads, 1,000 native calls each. Two stores reduced to one enabled 1,000 SIMD calls. Median process times 1,573.79 to 54.35 ms and 1,265.37 to 95.63 ms. |
| Private storage elimination | All reads forwarded, unescaped descriptor, same zero-based range and length, and all writes through that induction value. | Keep scalar slots and the large allocation failure check. Drop local storage during iteration. | One focused job, 29.843 to 15.494 ms, 10/10 wins. No instances in the 12 session workloads. |
| Initial imports after a docstring | The entry bytecode assigns the first constant to __doc__ immediately before an import. | Keep monitoring local to the script through that import block. Resume at the first ordinary statement or call. | Five package drivers with docstrings, 13/20 first-launch wins. Four improved medians, NumPy 0.8% slower. |
| Native launch fallback | A protected cache entry matches both source bytes and compiler ABI. | On a cached decline skip planning. On an argument guard failure keep the positive plan and run Python once. | Four repeat cases improved in 44/48 pairs. Base64 39.84 to 34.91 ms, guarded integer 36.55 to 29.57 ms. |
| Bounded native self-recursion | Only integer results and scalar inputs with an optional unchanged read-only array can cross a call. | Use independent frames and check depth. Memoize completed pure scalar results by entry, depth and full arguments for this launch only. | Recursion 6.02 ms vs ordinary 40.53 ms warm, 12/12 wins. |
| Read-only nested rows | A factory appends one fresh integer row per loop and publishes no aliases. | Build flat values and prefix offsets. Check every index against its logical extent. Link checked stepped ranges. | Dijkstra 7.68 ms vs ordinary 35.46 ms warm, 12/12 wins. |
| Private string keys | Key strings come from literals or one injective decimal format. Key objects never escape. | Track the key type separately and use exact integer identities for private counts, lookups and dictionary comprehensions. Decline mixed types and noncanonical spellings. | Word scoring 6.65 ms vs ordinary 42.40 ms warm, 12/12 wins. |
| Private numeric arrays and unary math | A fresh list already has the exact target layout. The math function is a known built-in. | Reuse private storage for signed 64-bit or double arrays. Link checked unary calls through the shared native table. | Array math 10.45 ms vs ordinary 38.49 ms warm, 12/12 wins. |
| Closed frame slot reuse and record literals | Only independent constructor results enter field columns. Fully modeled scalar lifetimes include loop backedges and output. | Keep owned descriptors and inputs pinned. Pack nonoverlapping intervals into the existing 128 slots. | N-body 192 to 70 slots, 9.78 ms vs ordinary 40.38 ms warm, 12/12 wins. |
| Repeated private text | Text comes from a literal or a live argument. Each traversal is read-only. | Hold one code-point column with independent counters and check indices against the full logical length. | Lexer 9.85 ms vs ordinary 34.79 ms, text scan 5.98 ms vs 34.51 ms warm. Both won 12/12 pairs. |

The [launcher benchmarks](docs/NATIVE-RUN-2026-12-14.md) measure whole processes on these examples only.

## Private containers in the opt-in Windows launcher

| Rule | Required facts | Emitted form | Evidence on Windows x64 |
|---|---|---|---|
| Private numeric dictionaries and sets | A closed script owns at most four allocation sites. Keys and set members are signed integers. Dictionary values have a consistent numeric type. No handle escapes. Set iteration stays on Python. | Use a checked handle, dense insertion-ordered storage and a hash index. Reset the table when the same allocation site executes again. | One dictionary site in sparse counts and one set site in graph walk. For a million sparse updates the warm process took 9.46 ms versus 112.09 ms for ordinary run. Ten cold updates took 48.21 ms versus 39.82 ms. |
| Private numeric list mutation | An initialized local list owns its buffer. All aliases use the same pointer and length. A hosted return cannot rebox a forwarded input. | Pop a checked index, clear the length or reverse in place. On a failed check discard the private state. | Graph walk uses one pop site together with a visited set. With 250,000 vertices the warm process took 21.18 ms versus 80.11 ms for ordinary run. This measures the combined path. |

The [launcher measurements](docs/NATIVE-RUN-2026-12-14.md) cover two example scripts.
They do not estimate prevalence across the 49-workload suite.

## Warm-cache entry selection in 0.2.0

| Rule | Condition | Compiler decision | Evidence |
|---|---|---|---|
| Trained function start with a generic call on every loop path | The start contains generic operations, falls below the existing 48-operation threshold, and every path that completes a native loop iteration must cross a generic call. | Apply the short-start filter. Evaluate backedges independently. | On Project Euler 44, removing both helper functions from the original pack saved a median 117 ms of script execution in five paired runs. All outputs were 5482660. The revised compiler removes the two starts and retains five backedges. Removing the affected Pygments starts produced no measurable timing change in seven pairs. |

## 2. Rules from RecomPyler's own measurements

Offline `tune` calibration compares the complete pack with warm passthrough.
It scopes a bypass decision to the cache generation, arguments, working directory
and runtime settings. In five paired whole-process runs, Euler 44 selected
passthrough (3178 vs 3436 ms native) and Euler 78 retained native (98 vs
1027 ms passthrough). Pygments selected passthrough in the initial experiment
and retained native after a fresh calibration produced mixed pairs (453 vs
466 ms median). All three subsequent launches matched the reference output.

Bounds are from wave13-depth ladders (ms saved on the kernel; conditional on
ladder order) unless noted.

| Id | Rule | Fact | Emitted form | Bound | Achieved | Reach | Status |
|---|---|---|---|---|---|---|---|
| R1 | Unsigned physical index | F1 (local) | Unsigned compare, no wrap handling after normalization | FFT 0.75 ms | FFT 0.49 ms (17.7%) | lift backend | built (wave15 step0 4d5ef903; reproduced) |
| R2 | Dead local list buffer reuse | F2, F3 | Copy into existing buffer, no allocation | fannkuch 7.4 ms | 5.4 ms | 1 site in 49 workloads | built (wave15 step0 4d5ef903; reproduced) |
| R3 | Borrowed copy without owner rebind | F2, F3 | Void copy helper | fannkuch 2.4 ms owner work | about 2% (unresolved) | same site | open |
| R4 | Stable local owners with one release on each exit | F1 + F2 + F3 + copy-site F9 | Void copy under equal physical kind/extent proof; ordinary allocation/exit cleanup retained | Fresh current replay14.5481 ->leaking12.5340ms:2.0141ms; old1.8862ms | Fann paired1.82905ms/12.46%,95%[1.77255,1.91060],90.81%fresh bound; fast-loop NRTsites6 ->0 | 1site/1Pythonfunction/1of49workloads; two exits retain4decrefs each, fallback6loop sites | built accepted wave15 item4; no NRT suppression |
| R5 | Raw arithmetic under range proof | F1 | Plain bounded arithmetic under shared entry guards | FFT 0.4354 ms; multiply alone 18.6% (overlapping) | R5+R6 FFT 0.6919 ms / 33.02%; fannkuch 3.3132 ms / 18.55% | 44 AST sites, 5 functions, 2 of fixed 49 workloads; 1 site constant-folded already | built wave15; combined gain, not separately attributed (flag form remains rejected) |
| R6 | Logical bounds and negative-index removal | F1 | Raw indexing / prefix reversal / rotation under shared guards | FFT 0.2634 ms; part of fannkuch 3.6375 ms | R5+R6 FFT 0.6919 ms (99.0% numeric+bounds sum); fannkuch 3.3132 ms (91.1% checked-control rung) | 30 sites, 4 functions, 2 of fixed 49 workloads | built wave15; checked fallback retained |
| R7 | Guarded fixed numeric function bodies for MIXED | F1 + F4 + F5 | Float-only body under entry kind/range certificate, original checked miss; direct implied fixed callees | Historical 0.8883 ms native whole-graph fixed-FLOAT before R8 is unavailable at this stage: 4399585 -> 431538 predicates for ~0.17 ms development, 0.25585 ms accepted paired saving | Ray paired 0.25585 ms / 8.07%, 95% [0.21160,0.35140]; 28.80% historical rung; no resolved slower control | 49 saved selections: 2 workloads, 37 emitted contexts / 16 Python functions; ray17 entered fixed contexts / 10 Python functions; 7 ray / 3 Barnes direct MIXED fields retained | built accepted (wave15 item3); full MIXED storage and ABI remain; fresh remaining fixedFLOAT/layout/ABI diagnostic0.4432ms after tuple batching (0.3923msstandalone), no new productgain; branch prediction unmeasured |
| R8 | Scalar replacement of non-escaping instances | F2 lifetime + F5 | Local/field-passing/fresh-return scalar clones; original handle path at escape | raytrace 0.7422 ms on modelled temporaries | ray3.7069 ->3.1182ms:0.5887ms/15.88%,79.32%of conditional bound; controls unresolved | 10Python allocation sites/9Pythonfunctions/2of49selected workloads (13typed sites/12inference functions): ray9Python sites/451466bumps,Barnes1/100;chaos source-only5000 | built wave15 item2; reviewed797tests+131subtests,120fresh cells; d separate candidate |
| R8d | Conditional first-escape materialization | F2 lifetime, F5, virtual container/child-slot proof | Scalar fields plus a once-materialized handle | zero avoidable bumps on current chaos60,000/ray5,333 paths | not built per S26 | zero current native workload reach | candidate: pays when receiving local container/child slots also remain scalar; real handle stores materialize every instance |
| R19 | Immutable preparation structure and no-op scalar certificate | F2/F5 unchanged; immutable checked AST; no representable Virtual seed | Per-analysis nodes/parents/text caches; original checked IR when R8 is provably identity | Richards F2 90.699-96.001ms; scalar approx234.131ms, separate compile-only budgets | F2 140.667->41.4085ms; scalar248.116->11.3395ms(final combined context); total513.907->160.9996ms | Measured Richards55functions/220F2scans; general per-analysis rule, not a49-program reach census | built wave16 integration;949tests/131subtests; whole-kernel no resolved regression; ordinary smoke2deployments |
| R9 | In-place access to Python objects | F7 + typed transitive effects, numeric identity and ownership (+ journal for writes) | Live numeric reads/stores under fresh C validation and strong pins, arena fallback | Step1 tables in inplace/bounds/STEP1-BOUND.md; warm Barnes load93.62625us, ray load117.375us/writeback439.575us; historical causal FFT0.5772ms/ray1.1271ms | No measured gain; proof/adapter foundation only, no live Region activation | zero direct/journal entries or new deployment | open wave16 Step2:foundation retained under S41; Step4a current union1342tests/131subtests passes, monitor isolation3/3 each Step0/current; fresh C walk, identity/R8 lowering, weak persistent descriptors, JIT/AOT binding and journal remain unbuilt |
| R22 | Effect-proven fixed-cost boundaries and retained wrapper variants | Settled checked types/transitive effects; exact live guards and current cache membership | Primitive-only scalar entry; acyclic depth scan elimination; readonly primitive result conversion without unloader/writeback; unused RNG export elimination; bounded weak retained-variant lookup | Diagnostic S41-BOUND/S43-BOUND scopes are observer-retaining, not additive causal savings | Initial frozen three-pair field7.059526->5.806244us(-17.8%), scalar4.710888->1.964356us(-58.3%); below1us target unmet | Two complete-call development examples; current33-program selection pending; zero direct/journal reach | Partial Step4a under S43.5: reviewed,1342tests/131subtests pass; native vectorcall Step4b and full Step4 acceptance remain open |
| R23 | Direct exact-float ratio return | The straight-line prefix returns a zero-argument `as_integer_ratio` call on a bound argument. Guard exact binary64, normal exponent, denominator width, C stack headroom and allocation observers. | Strip trailing significand bits, use CPython's integer allocation APIs, and return through the real-frame ABI. | 258.64 to 158.26 ns/call, -100.36 ns paired. Same direct entry with the original C method gave -0.32 ns paired. | One statistics source entry, 20,000 eligible calls per variance. | built |
| R24 | Match a sole native backedge before dispatch | The live adapter registers exactly one backedge, with its byte offset known from the installed table. | Encode its code-unit offset in the existing fork code flags. Only that backedge can reach the native dispatcher. | `_ss`-only variance 11.14059 to 10.76940 ms, -0.35816 ms paired. | One registered backedge, 20,000 unmatched dispatches removed per variance. | built |
| R10 | Status in SSA / removal when failure-free | F9 | No status cell traffic | FFT 0.08 ms (7%) | - | - | open, low priority |
| R11 | Direct typed internal calls | F9 | Drop status and helper arguments | FFT 0.09 ms | - | - | open, low priority |
| R12 | No-overlap metadata on F/I views | - | noalias | under noise on 3 of 4 kernels | - | - | rejected (also unsound: F and I views do alias) |
| R13 | Forced inlining of helpers | - | - | none measured | - | - | rejected |
| R14 | Counted outer loop induction | F1 | - | none measured on FFT | - | - | rejected |
| R15 | Checked integer modes (wave 10) | - | Unchecked ints | about 3% | - | - | opt-in, low value |
| R16 | Recursive context packing (wave 9) | - | 2 stack arguments instead of 6 | - | 8.1% Barnes | heap backend | built, integrated |
| R17 | Larger regions rooted at hot callers | F5 | One native entry for the loop that holds the time | wave 14: 44 of 52 verified regions too small to win; 8 large ones lose only to boundary | - | - | open (coverage track) |
| R18 | Pipeline: host target, strict-FP SLP, grouped calls | - | - | FFT 0.21 ms, raytrace 0.19 ms (6% to 12% of gap) | - | - | candidate |
| R21 (wave15 R19) | Virtual private record list and consuming-loop fusion | F1 + F2 virtual-container/identity + F5 effects + F9 failure order | Scalar records or ordered streaming accumulator, with checked fallback | Fresh ray FLOAT/batchedtuple1.2374 ->stream0.8620ms:0.3754ms (paired0.3784), conditional group not pure tuple cost | not built; diagnostic only, all122120record payloads plus15265lists removed | one original comprehension/consumer in ray; zero deployed new-rule sites | open: preserve general effects, comparisons, aliases, identity and failure ordering |
| R20 | Constant-selector recursive group split / partial edge inline | F1 selector + F5 checked calls | Separate selector bodies, preserve full ABI/status, inline nonself edge | Fresh ray matched replay0.8641 ->inline0.8748ms; paired-0.0172ms with reversing signs | no resolved gain for tested partial call/dispatch/ABI ablation | one default ray SCC, colourAtedge eliminated, one recursive rayColouredge remains; zero product firing | rejected for this measured partial form; residual recursive-call/ABI cost unclosed |


### Guarded dictionary operations in the typed tier

| Rule | Fact and emitted form | Reach on the difflib ratio probe | Measured complete-call evidence | Status |
|---|---|---|---|---|
| Bound C method retirement | The old method has no module or weakref callbacks, and its receiver is shared or an unwatched small exact dictionary of exact integers. Continue the local store and lower the following empty map with `PyDict_New`. | 511 rebind exits removed in `find_longest_match` | Original and retirement-only typed medians 0.16420 and 0.12914 ms, median paired change -0.03538 ms | Implemented in the typed tier. Catalogue reach across 49 workloads remains open. |
| Exact dictionary-item iteration | The iterator can drop its dictionary and cached pair references without triggering callbacks. Use CPython's iterator step without publishing the frame. | 569 generic iterator syncs removed in `__chain_b` | Fast iteration off/on medians 0.13097 and 0.12785 ms, median paired change -0.00311 ms | Implemented in the typed tier. Catalogue reach across 49 workloads remains open. |

The branch report records the independent iteration comparison, callback
fallbacks, and verification.

## 3. Known techniques from other systems

From a literature survey on 2026-11-13 (a Sonnet worker, web only). "Read"
means the worker opened the source; "lead" means it comes from a search
snippet or background knowledge and must be checked before relying on it.
Each technique is mapped to our facts and to an existing rule or a new
candidate row (K-numbers). No K row has a bound yet.

### 3a. Techniques that map onto rules we already have

| Published technique | System | Our rule | What to borrow | Source status |
|---|---|---|---|---|
| Allocation removal by partial evaluation ("virtuals"); materialize where the object escapes | PyPy | R8 | Materialize at the escape point instead of rejecting the whole object | lead (PEPM'11, DOI 10.1145/1929501.1929508) |
| Partial escape analysis: scalar-replace on non-escaping branches only | Graal | R8 | Control-flow-sensitive form; avoids all-or-nothing escape | lead (Stadler et al., CGO'14) |
| Allocation sinking with stores recreated at side exits | LuaJIT | R8 | Rebuild the object from a snapshot on the fallback path | lead |
| `intbounds`: integer ranges from earlier guards and constants | PyPy | R5, R6, F1 | Ranges learned from guards already executed, not only from loop bounds | read (rpython.readthedocs.io/en/latest/jit/optimizer.html) |
| ABCD demand-driven bounds-check elimination on SSA | research | R6, F1 | Inequality-graph proof of `i < len`; reported about 45% of dynamic checks removed | lead (Bodik et al., PLDI'00) |
| Scalar-evolution bounds-check elimination | LuaJIT | R6 | Induction-variable form | read (names only) |
| `boundscheck=False`, `wraparound=False`, `cdivision=True`, `initializedcheck=False` | Cython | R1, R6, K7 | The exact list of per-access checks a Python compiler pays; `cdivision` reported up to 35% | read (cython.readthedocs.io, compilation page) |
| List strategies (int / float / object) and V8 elements kinds | PyPy, V8 | R7, F4 | Kind chosen per container, one-way transition on violation | read (V8 blog); PyPy int/float strategies are a lead |
| NRT reference-count pruning (per-block, diamond, fanout patterns) | Numba | R3, R4 | Know which patterns Numba already removes so R4 targets what is left | read (numba-runtime developer docs) |
| Ownership analysis: one owner, the rest borrow | Lobster | R4, F6 | Functions specialized by ownership; author reports about 95% of count operations removed | read (aardappel.github.io/lobster/memory_management.html) |
| Reuse analysis / in-place update when unique | Koka (Perceus) | R2, F6 | Generalizes buffer reuse from "dead local" to "unique reference" | lead (paper unreadable to the worker) |
| Shadow frames; virtualizable frames | Cinder, PyPy | R9 | Materialize host-visible state only on demand | read |
| mapdict / hidden classes: shared shape, values in a flat list | PyPy, V8 | R9, F7 | The layout guard is one shape identity check | read |
| Loop peeling: optimize the loop with facts from one peeled iteration | PyPy | F1, F4, K1 | A way to obtain "holds after first iteration" facts cheaply | read |
| Inlining, then re-running simplification | Cinder | R17 | Larger regions first, then local rules | read |
| Type stability and function barriers | Julia | F4, R17 | Split a region at the point where a kind becomes stable | read |

### 3b. New candidate rows

| Id | Candidate rule | Fact | Where it comes from | Why it may matter here | Status |
|---|---|---|---|---|---|
| K1 | Loop versioning: fast loop under a pre-loop guard, checked loop otherwise | F1, F9 | LLVM, PyPy peeling | The general mechanism behind R5/R6 when the proof needs a run-time bound | candidate |
| K2 | Heap load/store forwarding across calls with known effects | F5 | PyPy `heap` pass | Was the suspected cause of the remark counts; R12 measured little, so low prior | candidate, low |
| K3 | Elidable (pure) call folding and CSE | F5 | PyPy `pure` pass | Repeated pure calls in library code | candidate |
| K4 | Globals and builtins as guarded constants with invalidation | F7 | CPython tier 2, Cinder, PyPy quasi-immutables | Removes the "non-numeric global" decline (22 held-out rows) | candidate |
| K5 | Guarded devirtualization of method calls by class shape | F7 | V8, HotSpot, PyPy method cache | Method-heavy held-out programs (richards, deltablue, go) | candidate |
| K6 | Dict specializations: shape-keyed and homogeneous-key dicts, constant-key perfect hashing | F4, F7 | PyPy dict strategies | Dicts are 14% of held-out argument occurrences | candidate |
| K7 | Division and modulo without sign fix-up or zero check | F1 | Cython `cdivision` | Cheap once ranges exist | candidate |
| K8 | Comprehension and generator fusion into the consuming loop | F2, F5 | stream fusion, Pythran | Generators hold about 9% of held-out Python time | candidate |
| K9 | Expression-template style fusion of elementwise list expressions | F2 | Pythran | Removes temporary lists | candidate |
| K10 | Array-of-objects to struct-of-arrays for homogeneous instance lists | F2, F4, F7 | classic; no Python compiler found doing it | Barnes and raytrace scenes; also enables vectorization | candidate, novel |
| K11 | Vectorization enabling: unit stride, no early exit, known trip count | F1, F9 | LLVM, Numba | FFT wrapper vectorized only under the exit hack | candidate |
| K12 | Deoptimization with resume-in-place instead of rerun-from-start | - | all JITs | Lets guards sit mid-region; removes rollback constraints on R5/R6 | candidate, large |
| K13 | Tagged or narrowed integers where range allows 32 bits | F1 | LuaJIT narrowing, V8 Smi | Hand-written fannkuch matched C with 64-bit, so low prior | candidate, low |
| K14 | Strings: interning, known-length, byte-kind specialization | F4 | PyPy | Strings and bytes are the largest uncompiled value kinds on held-out | candidate (coverage) |
| K15 | Cross-call unboxing: pass raw values between compiled functions | F4 | noted as absent in CPython tier 2 and Cinder | We already do this inside a region; extend across region entries | candidate |

### 3c. Reported "Python matches C" cases

All are on restricted or annotated Python, and all figures are the
authors' own:

- Codon: "typically on par with C/C++" through whole-program typing,
  monomorphization and library inlining; disallows some dynamism.
- LPython: 2.2x to 6.0x faster than C++ on a Dijkstra benchmark, 1.7x to
  4.2x slower on Floyd-Warshall.
- Pythran: "as efficient as annotated Cython", no figures.
- Numba: equals vectorized NumPy on a loop; no direct C ratio in its docs.
- mypyc and Static Python report ratios to CPython only.

None of them takes unannotated, unrestricted Python.

### 3d. Not found in any system (the worker's assessment, unverified as a claim of absence)

- A compiler that profiles its own generated representation choices and
  recompiles them (per-site numeric kind, container element kind).
  Existing mechanisms (V8 elements kinds, PyPy strategies) react at run
  time; none is a measured ahead-of-time choice.
- Automatic array-of-objects to struct-of-arrays for Python objects (K10).
- Profile-guided escape analysis for an ahead-of-time compiler.
- Interprocedural range proofs from profile-observed bounds, checked once
  at entry with interpreter fallback (this is K1 with our guard model).
- Unique-reference reuse for Python lists and dicts.

## 4. Discovery procedure (how a row gets here)

1. For a compiled region far from C: write the hand-written typed version
   through the same pipeline (the ceiling).
2. Build the ladder from generated source to hand-written source, timing
   each representation change in one cohort with output checks.
3. Each rung over about 6% is matched to a rule here, or becomes a new row
   with its fact.
4. Build the fact if missing, then the rule, with fail-first tests,
   independent review, the full suite and a paired measurement.
5. Record achieved against bound and the reach count. Investigate any rule
   that reaches less than half its bound before moving on.

## Wave17 measured coverage ceiling (diagnostic, not built)

| Id | Fact | Emitted form | Bound | Reach | Status |
|---|---|---|---|---|---|
| W17-BYTES | Exact immutable bytes, stable helper/module/cache bindings, GIL-held trusted context | Managed objects with boxed CPython APIs or borrowed byte span loops | S32 bytes3-pair complete calls:1MiB a85decode109.8762ms CPython,54.0973ms boxedAOT,0.8699ms borrowedAOT; b32decode76.5699/71.3691/1.2648ms; encode helpers41.4286/32.5859/1.1026ms and43.6849/32.6772/1.0706ms |3 complete bodies from1 program;0 new product-native rows; leave-base64-out historical bytes association0.000510s | open; S36 remaining-time<=2x criterion selects borrowed buffers for all four bodies, boxed guard-miss fallback; product backend choice pending |

See matrix/ceilings/BYTES-BOUND.md for all input sizes,1614 behavior gates, exact flags and soundness limits; this row is not a universal base64 replacement or measured unlocked held-out time.

| Id | Fact | Emitted form | Bound | Reach | Status |
|---|---|---|---|---|---|
| W17-UNICODE | Exact immutable str, pinned input owner, PEP393 kind/data/length, trusted helper context | Complete boxed CPython API or borrowed Unicode dedent scans through managed AOT | Three real SQLAlchemy docstrings CPython/boxedAOT/borrowedAOT us4.0322/6.6740/5.5732,3.0010/5.0336/4.5394,2.7574/4.8140/3.3658 |1 stdlib body/3 source operands;0 product-native rows; historical dedent envelope0.001078s not assigned to operands | open shared Unicode kind; standalone dedent specialization not deployed because measured slower |

Unicode evidence: matrix/ceilings/UNICODE-BOUND.md,unicode-seal.json and independent review;2328behavior gates,6ownership groups,63exact timing routes. Shared bytes/str owner/selection/result-allocation design is in SPAN-DESIGN.md. S36 remaining-time criterion and unchanged profitability gate apply; no rejection of the general Unicode analysis/capability follows from this standalone control.


## Wave17 Step 3 non-escaping sets

| Id | Fact | Emitted form | Bound | Reach | Status |
|---|---|---|---|---|---|
| W17-SET | Positive typed uses never observe set order or owners; exact signed-int64 inert inputs; no Set-bearing escape/store/unknown call/traversal | Detached input Set and private native Set operations with scalar outputs |27 plain-Numba candidate set matches; coverage correctness gate per S38.1, no speed claim | 7 set-comparison rows plus1 tuple-chain row converted;243/1016 total native; observed59/375 whole functions unchanged | open optimization rule (no speed bound); coverage slice accepted under S38.1, managed escaping owner pending S38.4 parity |

## wave18-lift candidates under S49/S51/S54

| Id | Capability | Required fact | Emitted form | Coverage evidence | Accepted reach | Status |
|---|---|---|---|---|---|---|
| W18-L1 | Non-escaping direct local numeric calls | Exact numeric type/value; shared provenance for nonnumeric owners | Eager argument snapshots and local body adaptation | Four matching backend rows; initial three-row prototype result is superseded by owner counterexamples | 0 new accepted rows/functions | candidate; numeric-only plan/red tests prepared, priority superseded by census/fallback (S51/S54) |
| W18-R1 | First-class range values | Checked signed bounds/count; no range escape; numeric-only or inert numeric-container region kinds | Existing native range iteration from flat bounds | Ten fail-first held-out forms:8native/2declined; focused109, union2576; matrix251/775/0/0; fresh60/375 includes inherited+1 | 8new rows accepted,0new whole functions caused | open optimization rule (no speed bound); guarded range coverage accepted, repeated controls/S50 retain disturbance flags |

| W18-CLOCK | Exact original C clock entry/flags plus module/alias identity guards; CPython clock API available; no callbacks | Native raw clock plus CPython double conversion, guarded failure/replay | Focused9, full2747/131subtests/2xfails;27native/173declined fuzz cases,0wrong | Actual SparseCompRow_matmult native1/fallback0; scimark whole20-loop8.20x vs PyPy11.91x | accepted coverage; no additional clock speed gain attributed |
| W18-GENELSE | Exhaustion stays in loop else; early-exit stop propagates through both loop arms; generated flags do not shadow source names | Inlined generator body and else plus stop propagation | Focused12; full2759/131subtests/2xfails;55native/220declined fuzz0wrong | Nqueens now reaches tuple(range),whole20-loop0.97x vs PyPy1.67x | accepted coverage; no whole-program gain |

### Wave16 S83 immortal stack words (open speed rules)

| Rule | Fact and emitted form | Reach | Measured complete-call evidence | Status |
|---|---|---|---|---|
| Immortal constants | Installed-header immortality predicate; emit the same tagged stack word as CPython; mortal NEWREF stays canonical | Original contract constant sites; no new installed functions | Counted C-boundary CP/plain/constants 752/2257/2234 ns, portable warm PyPy145 ns; unresolved | open; correctness locally validated6f10a590 |
| Literal tagged CLOSE | Literal i64 with installed-header refcount tag makes XCLOSE a no-op; omit only that call | 42 original contract helper sites | Counted C-boundary constants/close2234/2214 ns; unresolved, NRT0/totalallocunknown | open; focused71/fuzz2439000, warmfast4037pass129sub5xf259slow0fail |
| Local tagged-word construction | OR preserves a proved tag bit; SELECT requires both choices tagged; other words/PHIs keep canonical helpers. Omit only no-op CLOSE/DUP | Contract168vs42 close sites; no new installed functions | Source CP/plain/candidate902/2588/2366ns, portablewarmPyPy204ns; development8.6percent, still2.62xCP | open;91affected+16runtime/2439750fuzz,warmfast4049pass129sub5xf261slow0fail |

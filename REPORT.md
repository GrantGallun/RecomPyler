# Wave15 depth2: measured compiler rules

All four build items are complete and locally committed. The shared range rules save FFT 0.6919 ms and fannkuch 3.3132 ms; scalar replacement saves raytrace 0.5887 ms; guarded numeric bodies save raytrace a paired 0.25585 ms; stable owners save fannkuch a paired 1.82905 ms. These are separate matched experiments, not additive intrinsic cost shares. Strict behavior remains the default.

## Accepted changes and validation

| Item | Achieved | Against bound | Native reach in fixed 49 selections |
|---|---|---|---|
| Step0 accepted wave13 lift | fann 23.1959 ->17.8968 ms; FFT 2.76575 ->2.09565 ms | reproduced copy reuse + unsigned physical index; multiply-flag experiment excluded | existing lift backend |
| R5+R6 shared ranges | FFT 2.0957 ->1.4038 ms (33.02%); fann 17.8634 ->14.55025 (18.55%) | 99.0% of FFT 0.4354+0.2634 ms;91.1% of fann 3.6375 ms | R5:44 AST sites/5 functions;R6:30 sites/4 functions;2 workloads |
| R8 scalar a+b+c | ray 3.7069 ->3.1182 ms (15.88%);451466/734941 bumps removed |79.32% of conditional 0.7422 ms |10 original Python allocation sites/9 Python functions/2 workloads;13 typed contexts/12 inference functions |
| R7 guarded numeric versions | ray paired 0.25585 ms/8.07%,95%[0.21160,0.35140] |28.80% of historical 0.8883 ms; old rung unavailable post-R8 |37 emitted contexts/16 Python functions/2 workloads;17 ray contexts/10 Python functions actually entered |
| R4 stable owners | fann paired 1.82905 ms/12.46%,95%[1.77255,1.91060] |90.81% of fresh 2.0141 ms;96.97% of historical 1.8862 ms |1 copy site/1 Python function/1 workload |

Every acceptance cell checks exact outputs, exact selected AOT counts and zero JIT/fallback/missing selection/batches. Each rule has one ten-pair four-kernel acceptance cohort, with original Python best-of-five state resets and C best-of-twenty; final R7/R4 pair ordering alternates and C placement rotates. R7/R4 use the predeclared paired median,50,000 paired bootstrap resamples/seed30/95% intervals; no control is resolved slower. Short three-pair diagnostics use the established6% variation convention and are descriptive.

Full suites: Step0 733 tests/131 subtests; final ranges 766/131; scalar 797/131; numeric 810/131; final owner 813/131 in502.66 s. Focused fail-first proofs and independent source reviews precede native acceptance. A recursive R7 wrapper ABI regression found by the final suite was repaired and revalidated before accepting. The final owner cleanup tests require real compiled signatures and40 actual native attempts per case, including status-error replay; balanced NRT and meminfo counts cover normal/early/guard-miss/error exits.

## Per-stage context (milliseconds)

Columns below come from the named separate cohorts and must not be subtracted to claim gains. Wave13 is its published final acceptance. Step0 is this run reproduction; item1 is its final three-pair S20 confirmation; items2-4 are their respective ten-pair final medians. C is matched to item4. Hand fann/FFT are historical strict generic ceilings; Barnes uses the state-checked ceiling from this run; ray hand is freshly retimed below.

| Kernel | Base | Wave13 | Step0 | Item1 | Item2 | Item3 | Item4 | Hand | C |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|fannkuch|23.19590|18.35290|17.89680|14.45990|14.72890|14.79225|12.84420|12.26030|12.31885|
|scimark|2.76575|2.22890|2.09565|1.42020|1.43345|1.45290|1.42020|0.63350|0.42772|
|barnes_hut|32.98770|36.54570|32.90425|32.68360|34.35490|35.07380|33.83625|10.93610|9.15825|
|raytrace|3.47100|3.65360|3.45535|3.43160|3.11820|2.87755|2.89865|0.81230|0.60570|

## Fresh raytrace ladder from final owner-v1 source

All values here are new measurements in one lock hold, not carried over from wave13. Three fresh alternating processes per variant validate complete default pixels; direct native timers exclude setup/load/validation/writeback, while whole product includes them. Hand core and whole hand are both retimed through the existing strict generic AOT pipeline; no fastmath or false F/I alias metadata. Diagnostic source/runtime/native/hand hashes are frozen in ray-current-input-manifest-v2.json.

| Stage | Median ms | Scope |
|---|---:|---|
| product | 2.82580 | whole current product |
| current | 1.66840 | identical current native body; boundary/setup excluded |
| lists | 1.60810 | scene/light list capacity reserved upfront; growth removed |
| tuples | 1.68060 | tuple bumps batched; payload/handle stores retained |
| float | 1.27610 | standalone default fixedFLOAT fields/RGB; layout/scalar ABI changes together |
| float-tuples | 1.23740 | fixedFLOAT plus batched tuple storage |
| float-stream | 0.86200 | all temporary records/list and consumer fused into ordered minimum |
| calls-replay | 0.86410 | unmodified LLVM reoptimization control after stream |
| calls-inline | 0.87480 | constant-selector SCC split; colourAt call/packed-return edge inlined |
| hand-core | 0.78620 | typed hand native core |
| hand | 0.81230 | typed hand with setup |
| c | 0.60415 | C reference |

| Conditional comparison | Median difference ms | Interpretation |
|---|---:|---|
| product -> current | +1.15740 | packing/validation/writeback and setup excluded from native timer |
| current -> lists | +0.06030 | all scene/light list growth and copy removed; upfront capacity reservation retained |
| lists -> tuples | -0.07250 | all per-intersection tuple bumps batched; every tuple payload/handle store retained |
| tuples -> float-tuples | +0.44320 | whole-graph fixedFLOAT storage/scalar payload ABI and numeric checks together; diagnostic not general Python |
| float-tuples -> float-stream | +0.37540 | all intersection tuple payloads plus private list materialization and firstIntersection consumer fused; grouped, not pure tuple latency |
| calls-replay -> calls-inline | -0.01070 | one recursive dispatch/packed return edge removed, rayColour recursion retained |
| calls-inline -> hand-core | +0.08860 | unclosed grouped representation/control/remaining-call gap, not a single cost |

The current whole-product minus full-hand gap is 2.01350 ms. Native current minus hand-core is 0.88220 ms. After the grouped representation/call stages, 0.08860 ms remains unclosed native representation/control/recursive-ABI work. Restoring typed setup costs +0.02610 ms; replay reoptimization changes the preceding stream point by -0.00210 ms. These signed conditional values are not independent causal shares. Small/reversing paired samples remain unresolved, and adding the standalone float branch would double-count interaction.

| Actual diagnostic removal | Successful arena bumps | High-water slots |
|---|---:|---:|
| current | 283475 | 1414615 |
| lists | 268297 | 1343237 |
| tuples | 146177 | 1343237 |
| float-tuples | 146177 | 1028217 |
| float-stream | 115647 | 371822 |

All counter rows have instrument-off/on full-pixel and highwater equality. Batched tuples remove individual allocation operations while retaining every record payload; streamed minimum removes the record stores and private list/consumer as a group. The original current render has122120intersection tuple blocks,35776list-growth blocks and20598list-storage/header blocks. FLOAT diagnostics intentionally change numeric kinds on this known valid scene; builder metadata records remaining MIXED fields, scalar-return ABI and numeric versions. The call diagnostic requires optimized zero colourAt-edge calls plus a surviving self-recursive rayColour edge; its benefit includes dispatch/DCE/return-ABI propagation, not isolated machine call latency. No diagnostic is product code.

## Rule details and remaining work

Ranges use affine/geometric dependent-stride and permutation facts behind one proven/guarded/unknown API. Guards select a fast region, with original checks on a miss. FFT butterfly16indexed sites are proved; bitreverse carry-dependent j/k and unproven numeric-domain/step checks remain. Fann flip-count growth and count-element decrement retain checks. Typed float arithmetic was already raw and receives no new range credit. R5/R6 static counts are AST sites, not machine instructions or measured per-site time. Leaving FFT out leaves6R5 and9R6 sites.

Scalar replacement uses monotone recursive origin/effect summaries and checked local/field-passing/fresh-return clones, preserving aliases and real tags where required. Ray removes451466 bumps (61.43%), including98172a+b,319199c and34095safe contexts from a partially escaping scale site. Remaining instances are99648Vectors and5333Points. Barnes removes100/75348 root bumps; chaos removes5000/90521source-only bumps; float0/100004,go/nbody typed roots decline. Forty-five workloads have no selected native region; these source analyses are not new deployment. The corrected original Python reach is10 sites/9 functions;13/12in earlier results denoted typed allocation/function contexts. Independent normalization confirms four Vector.scale contexts share one source constructor.

Conditional first-escape classd remains candidate under S26: current chaos60000immediate real-list stores and ray 5333real-child-handle Points cannot lose allocations without virtual receiving containers/child slots. No zero-reach general materializer was built. Designs, scope review and deferred regressions are preserved.

R7 guards actual input/field tags and immutable integer conversion bounds, keeps checked miss bodies and int-only results, and directs only guard-implied callee versions. Logical predicate evaluations drop 4399585 ->431538 (90.19%) for ~0.17 msdevelopment and0.25585 msaccepted paired savings. The wave13 0.8883 ms rung used original arena code regenerated whole-graph fixedFLOAT before R8; it was not available in that form for post-R8 guarded function bodies retaining MIXED storage and same-width miss/join ABI. Branch prediction is unmeasured. Seven direct ray and three Barnes MIXED fields plus colour channels remain in product. Fann/FFT have no MIXED-field backend. Emitted 37 contexts/16 Python functions are separate from 17entered ray contexts/10 Python functions; Barnes inner-version execution weights are unmeasured.

R4 proves both physical private int64-permutation buffers have equal guarded stable extents and earlier dominating owners, using existing F2/F3. F9 certifies the copy safe even after earlier unrelated failure, not whole-region freedom from error. Fast-loop NRT sites6 ->0; only llvm.smin/smax/memmove remain there. Two exit blocks each retain 4 decrefs (three arrays+status); fallback cycles retain 6 NRTsites. No manual NRT suppression enters product.

The strict Barnes ordered-quadtree hand ceiling preserves original parent-COM behavior and all 200 particles/100 steps/seven final-field byte arrays and energyhex. Same cohort whole product/hand/C33.5300/10.9361/9.082556 ms. Instrumented native 16.1071 ms is48.04% ofwhole; the typed native 10.8937 ms leaves5.2134 ms (32.37% native, roughly15.5% whole), not the22.59 mswhole gap. Diagnostic phase timers add overhead.

| Kernel | Closed/measured | Remaining values and scope |
|---|---|---|
| FFT | combined numeric/bounds 0.6919 ms against 0.6988 ms | Historical boundary0.5772,status0.0764,ABI0.0912,pipeline0.2058 ms remain context; current residuals not separately retimed. Remaining carry and float/domain checks are listed, not asserted free. |
| fann | range/control3.3132 ms; owner paired 1.82905 ms,fast-loop NRT-free | Fresh ownerbound2.0141 ms before rule; do not subtract unrelated cohort endpoints to invent a residual. Initial/exit work and retained checked control/call/pipeline differences remain; C parity is not established. |
| ray | scalar 0.5887 ms; guarded numeric paired 0.25585 ms | Fresh current ladder above supplies boundary, records/lists, FLOAT/scalarABI and partialcall opportunities; unclosed remainder explicit. |
| Barnes |100 root bumps removed; no resolved control gain |5.2134 msnative representation opportunity; boundary about52% of instrumented whole, outside this brief. |

Boundary/in-place and target/vectorizer changes are outside this build brief. Record/list fusion remains an open candidate requiring effect/identity/range/failure proofs. The tested selector-edge inline has no resolved gain; remaining recursive ABI work stays open. These are not shipped optimizations.

## Evidence, commits and isolation

Local branch codex/integrated-coverage in standalone wave15-depth2 starts at087c0dda. Accepted commits:4d5ef903(Step0),65c5ba48(ranges),d86f4e3(scalar),2455034(numeric),cb70f90(owners). No push. RULES.md records facts, accepted rules, corrected reach/bounds and follow-up candidates. The root ledger ../WAVE15-DEPTH2-PLAN.md contains every checkpoint, steering ACK and timing lock acquisition/release, including yields to wave14/wave16.

Primary results: [item1](depth2/item1-result.md),[item2](depth2/item2-final-result.md),[item3](depth2/item3-final-result.md),[item4](depth2/item4-final-result.md),[fresh ray ladder](depth2/ray-current-summary.json),[independent evidence verification](depth2/accepted-evidence-review.md),[ray diagnostic review](depth2/ray-current-review.md). Raw process/stdout/stderr/count/validity receipts remain in depth2/raw/step0-confirm,item1-accept,item2-accept,item3-accept,item4-accept,owner-current-bound and ray-current. Failed/intermediate experiments remain intact and are excluded from final aggregates.

Windows commands used reviewed ordinary-user execution around the broken sandbox helper. No privilege elevation, ACL changes, global installs, edits to other waves/original checkout/tools/prior results, or remote publication. Product source/tests match the final owner-v1 frozen manifest; all diagnostic work stays in this clone.

# Accepted R7 and owner development evidence: independent verification

Read-only verification of saved artifacts; no compiler/heap execution, native code, build, test suite or timing job was run. No concrete inconsistency was found in the reviewed acceptance totals, reach units or owner CFG partition.

## R7 acceptance

Independently reconciled all 120 raw cells: four kernels, ten repetitions, scalar-abc-v1/numeric-final-v2/C. Every process receipt has exit zero; stdout and stderr byte hashes match their receipts; parsed output checks equal both valid.json and the saved reference; parsed timing values reproduce every summary sample and median. All 80 product cells have the exact selected per-function AOT map at five times the one-render audit counts, no JIT/fallback/missing selections/batches/batch failures. C receipts use twenty repetitions; product receipts use five. These are the declared boundaries, not identical native-only timings.

Recomputed all paired differences and medians from those samples and checked the recorded acceptance predicate against the saved confidence limits. Ray median paired saving is 0.2558499982 ms, median paired percentage 8.0676848%; all ten pair differences are positive. Its recorded paired-bootstrap 95% interval is [0.2116000105, 0.3513999982] ms. Control intervals all cross zero, so the predeclared criterion accepts with no resolved control regression. The bootstrap resampling itself was inspected rather than rerun: deterministic seed30, 50,000 ten-pair resamples, median statistic and 2.5/97.5% quantiles. The all-positive ray differences also guarantee every such bootstrap median is positive. Do not substitute the 0.27565 ms difference of separate medians for the primary paired statistic or call unresolved controls unchanged.

The saved final-suite log ends with 810 passed and 131 subtests passed; numeric-s30-suite-ok.json records zero exit and unchanged source/test manifest. Independently hashed all 34 frozen source files against numeric-final-v2-source-test-manifest.json: no mismatches. This is artifact verification, not a rerun of that suite or retrospective revalidation of changed current owner sources.

## Reach units

The final49 table has exactly49 rows and37 emitted R7 version contexts:31 ray plus6 Barnes (three versions in each of two seeds). Origin mappings yield13 distinct Python functions for ray and3 for Barnes, hence16 emitted Python functions across two workloads. Emitted generated inference names and scalar clone contexts are not additional Python functions or new deployment selections.

Independently joined every positive fixed_entries key in the separately pixel/highwater-gated checked-IR counter to its version/origin map:17 actually entered ray fixed contexts,10 Python functions,769,259 total fixed entries. The grouped per-function totals exactly match item3-live-reach-units.json. This does not measure Barnes inner-version entries. Remaining logical predicate evaluations reconcile at431,538. Thus17/10 actual ray reach and37/16 emitted reach are consistent distinct populations.

## Owner CFG and development evidence

Read both exact LLVM paths/functions named in owner-loop-llvm-audit.json. Independently rebuilt labeled CFG edges and determined cyclic membership by per-node reachability back to itself, rather than rerunning the audit's Tarjan implementation. All reported block/reach/call totals and per-block call lists match.

Both native entry blocks compute unsigned (n-1)<16,777,216, selecting precisely1<=n<=16,777,216 for the fast branch. Fast and fallback reachable cyclic sets do not overlap. Baseline has181 blocks,77 fast reachable,42 fast cyclic and6 fast cyclic NRT incref/decref sites. Owner has180 blocks,76 fast reachable,41 fast cyclic and zero such sites. Fallback retains6 cyclic NRT sites in both; whole-function sites are29 to23. The owner fast cyclic blocks call only llvm.smax.i64, llvm.smin.i64 and llvm.memmove; no hidden NRT allocation or helper call boundary remains there.

Each version has two fast-reachable noncyclic cleanup blocks, each containing four decrefs: three private array owners plus the status-array owner. This is eight static cleanup call sites, four on each corresponding exit path, not four sites total or one aggregate release for the whole function. The actual exit blocks branch to common return, with ordinary-result storage on the ordinary exit. Cleanup is retained while loop owner churn is removed. This CFG claim concerns the exact selected fast branch and static sites; it is not a dynamic call count or permission to suppress NRT globally.

The saved three-pair development summary recomputes14.6874999919 to13.1795000052 ms (difference of medians1.5079999866 ms,10.2672%). That is development evidence only; final owner suite/acceptance were still pending during review. The separate source review records36 focused tests and the strengthened native cleanup evidence; those tests were not rerun here.

## R8 allocation reach normalization correction

Independently matched all twelve scalar-reach-python-normalization.json typed-site rows to the saved final original-function mapping and reconciled baseline-minus-remaining with removed bumps. They are twelve ray typed allocation contexts in eleven generated inference functions, mapping to eight actual Python functions; removed bumps still sum to451,466. Inspected the untouched original ray driver AST: Vector.scale has one Vector constructor call, shared by the four f16/f21/f64/f68 scale contexts, while Scene.render has two distinct Ray constructor calls. Collapsing only those scale contexts gives nine distinct active original ray allocation callsites. Adding Barnes' previously identified one root QuadTree site/function gives ten original callsites in nine Python functions across two workloads. This corrects the prior13typed-context/12inference-function language; it does not change accepted gains, dynamic removals or workload reach. No prior result file was edited and no workload was run.

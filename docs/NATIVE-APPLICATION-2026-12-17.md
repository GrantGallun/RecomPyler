# Application entry points, iterators and first requests

December 17, 2026 · Windows x64 · [Engine guide](NATIVE-ENGINE.md) · [Previous release](NATIVE-BOOLEANS-2026-12-17.md)

The comparison uses the bundled PGO CPython 3.14 runtime and the previous `.cache/boolean` release. The portable folder and ZIP for this cycle are under `.cache/admission/final`. Use fresh output and cache directories for a new build.

## What crosses the boundary

A module driver, a final main guard and an isolated zero-argument function with one terminal print now use the same input conversion and output checks. Linked function references can serve as unary callbacks when lexical resolution proves that the imported binding and builtin are visible. The linker distinguishes the iterable of a comprehension from the targets it introduces. Setup and linking share target extraction.

The compiler can read single-definition cells through checked locals. Captures with ambiguous rebinding or a repeated definition remain conservative. Direct casts and callbacks share numeric conversion. A materializing consumer can traverse the same source as a reduction, including nested adapters. Eager materialization visits every element even if a later consumer can stop early.

A generator or iterator stored for later has two distinct requirements. It must keep the original sequence alive across reassignment, and consumption must advance only once. The compiler follows adapters to retain the sequence owner and copies an enumeration start value. It preserves mutations visible through aliases. Both execution paths reject unsafe repeated uses, including a single load inside a loop. The stream nesting limit is independent of the inlined function depth. Existing hosted chained generators retain fusion.

## Consolidation and cost

The planner records import dependencies, stores, normalization triggers and explicit handler kinds in one source walk. Linking or rewriting invalidates those facts. This avoids walks and imports for passes that cannot apply. A successful cold native retry also skips loading the ordinary Python script runner. The child still imports it on fallback. Source validation, cache authentication, hidden consoles and shutdown behavior remain enabled.

The scan comparison in `.cache/arch-planner/check2.log` agreed on 1,752 generated inputs and all 466 emitted plans were byte-identical. Median in-process planning improved 13.6% across ten examples. A separate isolated first-plan experiment with precompiled compiler modules measured a 13.1% median improvement with two slower cases. These experiments exclude most process startup costs.

Across 23 packaged Python planner files, the normalized source grew from 13,934 to 14,109 lines and from 655,056 to 663,467 bytes. Seven files changed. The measurements count planner code separately from the launcher, tests and docs.

## Where eligibility changed

The [fixed application audit](../tools/kernel_lab/verify_native_release.py) matched 477 outputs, 168 function records and 114 focused checks. All 64 previously resident applications retained their routes. No additional application reached end-to-end native execution in the set of 159.

The stage comparison in `declines.json` explains part of the gap. Fourteen applications cleared the old driver-scope restriction. Six stopped at definition validation and eight reached lowering. Seven others advanced from definition validation to lowering. In total 15 more reached the shared compiler. All 15 still needed a Python child. Counting only plans or stage transitions would obscure that outcome.

In separate generated tests, the previous release could reuse some programs only when the computation was inside a helper. The same 72 computations were tried at module level, inside a helper and under a main guard. Reuse counts below require agreement on every input, including failures. The previous release had nine mismatches in this study and 146 in the rebinding study.

| Study | Earlier correct reuse | Current correct reuse |
| --- | ---: | ---: |
| Module | 13 / 72 | 42 / 72 |
| Function | 27 / 72 | 42 / 72 |
| Main guard | 13 / 72 | 42 / 72 |
| Owner rebinding | 12 / 73 | 45 / 73 |
| Local and linked streams | 6 / 96 | 78 / 96 |
| Entry and conversion variants | 0 / 42 | 36 / 42 |

The current 42 successes in each of the first three rows are the same computations. All four integer square-sum forms in `four.py` reached native reuse. The entry study exercises conversions, signed ranges, appends, clear, enumeration and zip, with late binding and nested captures as controls. These tests probe specific capabilities. They do not estimate coverage of arbitrary applications.

## First requests and reuse

Measurements used fresh workers and separate empty caches. The paired release runs checked source and output hashes for all 159 applications. Two passes in each of two orders give 636 pairs. Timing starts after the client's worker creation call and includes request transport. The median of the paired percentage savings was 0.62% in the first run and 1.29% in the reversed run. The 64 resident programs alone ranged from a 0.27% slowdown to a 0.91% improvement. The 95 programs using children improved by 1.69% and 1.70% respectively.

Across both runs 334 of 636 pairs improved. The median paired saving was 0.552 ms or 0.86%. A 95% percentile bootstrap interval from 2,000 resamples of whole programs was −0.63% to +2.25%. The separate pooled medians were 56.23 and 56.59 ms. The measurements do not establish an end-to-end cold speedup. Including worker creation gave 0.81% paired savings. The independent five-program and nine-program trials gave 2.63% and 1.12% respectively, with 55 of 100 and 57 of 108 pairs won.

An instrumented comparison on temporary copies of both packages measured a median paired saving of 0.345 ms in preparation across all applications. The 64 resident cases avoided the ordinary runner import on every first call, saving 0.264 ms of import time and 0.495 ms across the entire Python entry path. All 95 fallback programs still imported the runner. Preparation, imports and entry overlap. Their times should not be added.

Every previously resident plan was byte-identical between releases, including inputs, rows and output descriptions. Two [steady comparisons](../tools/kernel_lab/compare_native_latency.py) with reversed order measured geometric mean speedups of 0.9836× and 1.0306× across 64 applications, 768 pairs per run. The direction changed with order. All 46 [generated computations](../tools/kernel_lab/semantic_routes.py) and the identity control retained reuse at both sizes.

Five independent programs with argument 2,400 changed routes. The table gives median elapsed time in milliseconds for requests three through five, from 12 paired trials per program. The comparison includes the cost of starting a child on each fallback request. It measures end-to-end service time.

| Computation | Earlier child | Current reuse |
| --- | ---: | ---: |
| Generator with captured multiplier | 35.425 | 0.116 |
| Filtered generator inside a guarded entry | 38.690 | 0.119 |
| Sum of mapped floats | 34.778 | 0.136 |
| Enumerated products inside a guard | 33.905 | 0.133 |
| Stored map followed by list reassignment | 36.517 | 0.148 |

Three of the five programs had a slower median first request including worker creation. The second request took 2.13–2.55 ms in the candidate. The large savings above require reuse.

## Verification

Seventeen differential runs matched Python on 32,161 requests in total. This is a count of calls and includes overlap between suites. The ten previous runs account for 25,457 calls, including the Boolean study, which rose from 156 to 161 of 206 programs with reuse. The new runs include 2,160 application requests, 730 rebinding requests, 864 linked and local requests, 420 entry and conversion requests and 2,530 iteration, replay and alias requests.

The final portable build passed 1,666 native tests, 127 CLI tests with 14 subtests, 214 session tests, 585 debug stencil and view tests, and 38 cache, import and startup tests. Some suites overlap. One optional ahead-of-time test and seven write-watch cases were skipped. Two filesystem-dependent session skips were covered by running all ten guard tests on the system drive. The hosted chained-generator and mixed NumPy tests passed after separating stream depth from call depth.

The builder reported six existing weak-reference deprecation warnings. Archive verification covered 1,795 entries, including 398 checked-hash bytecode files. The linked worker kept the same 71 handles after 3,000 reused requests. Publication races, binary streams, descendant cleanup, same-stamp edits, isolation and package invalidation passed. Intermediate builds `app-dev`, `boundaries` and `application` exposed correctness or eligibility failures and should not be used for deployment.

## Reproduction

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/boolean --candidate .cache/admission
python -I -B -u .cache/boundary-study/check.py --run-root .cache/admission
python -I -B -u .cache/start-boundary/compare.py admission 2
python -I -B -u tools/kernel_lab/compare_native_latency.py --baseline .cache/boolean --candidate .cache/admission --pairs 6 --repeat 2 --output .cache/admission/paired.json
```

Use the [application regression tests](../tests/test_native_application_streams.py), [linker tests](../tests/test_native_link_scopes.py), [planner checks](../tests/test_native_planner_facts.py) and [startup checks](../tests/test_native_planner_startup.py) with the bundled runtime. Independent differential scripts are local development artifacts in `.cache/boundary-study` and `.cache/arch-boundary`. The entries in `.cache/admission/signatures.log` compare the packaged sources, route snapshots and work records with earlier builds.

The same directory has `summary.py`, `summary.log`, `trace.log`, `payloads.log`, `check-compare.log`, `rebind-compare.log`, `timings.json`, `paired.json` and `reverse.json`. Cold samples are in `.cache/start-boundary/admission-actual*.json`.

Archive SHA-256 is `ccbab4a972bf64eba812921c9f178babec2897942c26450f7e9738456851d25d`. Launcher SHA-256 is `c979e54e9abe5d089fdb178ce42389f6447d3533c4e5afd100294b9c50c2fb5c`.

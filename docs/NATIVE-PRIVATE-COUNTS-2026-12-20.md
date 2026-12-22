# Closed integer and byte frequency reductions

December 20, 2026 · Windows x64 · CPython 3.14 PGO

The [Countguard portable release](../.cache/countguard/final/recompyler-0.2.0-win-amd64.zip) lifts standalone worker residency from **144 to 145 of 159**. The additional case, bpe_pairs, needed both a private histogram and a verified import. Its first worker request uses a Python child to plan. The next two requests run natively and reuse the resident recipe. Fourteen programs still require children on every request.

## Representation and binding

The [source proof](../src/recompyler/_native_counts.py) accepts a private empty Counter, positive integer updates, and a single sorted observation of its items. The key may be an exact integer in 0–255, a one-byte value, or a pair of adjacent values of the same kind. Both truncated and full left inputs work with a right slice starting at index one. Input can be one list comprehension or rows built by two nested comprehensions. The ranges have literal arguments. The octet proof uses an integer literal, a bounded range, a positive constant modulus or a constant bit mask. Calls, filters, rebinding, floating-point conversions, unproved domains and arbitrary mappings decline. Nothing in the planner reads an answer from a fixture.

The pass emits ordinary loops and private list updates. A 256-bin column counts single values. A 65,536-bin column counts pairs packed with the left value as the high byte. Each row resets the previous value before the first update. For repeated outer lists the update weight includes the copy count. A zero weight from empty repetition still visits source expressions so arithmetic failures trigger replay. Flat repeated sequences with pairs decline because a boundary can introduce another pair. Input materialization is bounded even when loop fusion removes the allocation. A counter update that exceeds signed 64-bit storage replays in Python.

[Driver intrinsics](../src/recompyler/_native_driver.py) feed the [stencil compiler](../src/recompyler/_stencil_compile.py) through the same terminal observation check as the buffer digest. The entry must return immediately with no other operands left. Tags 166–169 identify one owned integer list and its key layout. The [output routine](../tools/native_run.h) validates the live owner, capacity and precise length, scans in unsigned lexicographic order, omits absent keys and writes Python-compatible quotes and escapes. The result remains private until the entire line succeeds. No application dictionary, tuple or byte object is required on a native hit.

The [planner](../tools/_native_run.py) keeps source-only and path-dependent decisions separate. The [shared library check](../src/recompyler/_native_link.py) requires normal lookup, disabled user site, expected bundled sources, built-in dependencies and the frozen collections ABC module. The [build identity](../tools/build_release.py) covers the collections initializer and keyword, operator and reprlib. The [manifest check](../tools/native_dependencies.h) rejects a local module, package, bytecode or extension for any of these names on each hit. As with the buffer digest, the installed distribution is trusted. Applications that need their own constructors or runtime side effects use Python.

The first build, pairfreq, [missed negative recipe publication](../.cache/pairfreq/decline-before.log) on unrelated collections and hashlib programs. Countguard sends a structural decline through normal validation and caching. A viable rewrite with a shadowed provider still leaves the decision open. A [worker test](../tests/test_native_counts.py) exercises an initial shadow, removal, native reuse, insertion and removal of each of the four providers, and replay on arithmetic and output failures. Raising SystemExit isolates lookup because Python traceback formatting can import a failing module again.

## Release verification

- [Build and isolated smoke checks](../.cache/countguard/build.log) passed. [ZIP validation and source comparisons](../.cache/countguard/verified.log) gave SHA-256 `8487972ca5e07a776206b8c312f6d5c2b13f18886b68e271c5c6baa1bac27499`.
- [Serial audit against Limbpair](../.cache/countguard/audit.log) matched all 477 outputs. [Worker routes](../.cache/countguard/all_apps.json) gained one resident with no losses. All [168 function records](../.cache/countguard/parity/work.json) matched and 114 checks passed. The [source-only comparison](../.cache/countguard/plans.log) retained 140 identical recipes. Five additional applications use library checks.
- [Focused tests](../.cache/countguard/focused.log) passed all 113 selections including [negative cache invalidation](../tests/test_native_run.py). The [combined suite](../.cache/countguard/suite.log) passed all 832 tests, including these selections.
- The [variant driver](../.cache/countguard/variants.py) checked [55 independent sources](../.cache/countguard/variants.log) against stock and both releases with fresh and prepared caches. All 49 supported sources ran natively, including the repeat with only a copied executable. Six cases used Python for output or arithmetic overflow, negative keys, cross-copy pairs, a wider modulus or zero increments. Each source matched on both releases.

## Whole-process measurements

[Six rounds](../.cache/countguard/measure.py) rotated and reversed the invocation order. All [216 launches](../.cache/countguard/measure.json) matched output and file checks. The two releases ran with explicit `run --native` and statistics off. Each round started with independent fresh caches. Windows jobs ran serially at below-normal priority with WSL available to other projects. Foreground medians in milliseconds follow.

| Input | Stock | Bundled | Limbpair fresh | Countguard fresh | Limbpair repeat | Countguard repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| bpe_pairs | 64.27 | 62.32 | 27.28 | 25.98 | 22.74 | 6.13 |
| Flat byte pairs | 21.56 | 17.92 | 22.92 | 26.04 | 19.33 | 6.62 |
| Weighted integer pairs | 47.15 | 45.17 | 50.71 | 27.12 | 46.99 | 6.96 |
| Flat integer counts | 49.33 | 44.96 | 57.27 | 26.91 | 46.66 | 6.37 |
| Short byte counts | 21.48 | 18.82 | 31.21 | 27.29 | 19.19 | 6.63 |
| Existing digest control | 147.61 | 141.06 | 27.59 | 28.04 | 6.72 | 7.04 |

For the five counting inputs, foreground geometric mean speedups were **1.33× fresh and 4.34× repeat** against Limbpair, 1.39× and 5.66× against stock, and 1.26× and 5.14× against bundled Python. Both Python baselines were faster on two small fresh inputs. The digest control was slightly slower in both phases against Limbpair. Total post-exit wait over 30 fresh counting launches fell from 3.28 s to 0.45 ms. These are selected explicit-native results. Ordinary launch performance and panel-wide speedup remain separate questions.

[Two unsupported applications](../.cache/countguard/negatives.json) compared Countguard to the intermediate Pairfreq build across 72 more launches. Repeat medians for deque went from 19.59 to 20.64 ms and for a different digest from 21.11 to 19.89 ms. Restored caching is verified by the launch tests. These timings show no consistent speedup for negative decisions.

## Remaining work

[Rejoining previous emission costs to repeat counters](../.cache/countguard/attempts.py) separates retired code from unentered code on the [seven ordinary programs](NATIVE-CALLBACK-FRAME-2026-12-20.md). Of 63 successful lowerings, [46 recorded completions, 16 retired without a completion and one never ran](../.cache/countguard/attempts.log). The 16 covered 17 entry sites with 272 attempts and 272 deoptimizations. Their emission cost totaled 5.442 s. The remaining unentered body accounted for 296 ms. Costs are individually rounded in the replay. These historical counters describe the earlier run, separate from this release audit.

Trace the [actual continuation offset](../src/recompyler/ir/_fork_entry_native.c) on repeated exits before changing admission. A return to Python before a backward jump can follow substantial useful work. Distinguish an immediate guard failure from a productive prefix and retain later promotion for changed inputs. For interpreter-free execution, the two permutation programs share a generator with checked list rotation and distinctness reductions. Investigate those operations independently of puzzle structure.

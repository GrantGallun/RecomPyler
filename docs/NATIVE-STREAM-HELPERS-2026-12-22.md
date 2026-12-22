# Closed helpers in named streams

December 22, 2026 · Helpers91 · [previous release](NATIVE-OPTIONAL-RETURNS-2026-12-22.md)

[Windows release](../.cache/helpers91b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `2099c880502cfa5ffe8df5cd76adb1f59f76cd5323d4da851031262c71303278`. [Source state](../.cache/helpers91b/source-state.json) and [patch](../.cache/helpers91b/helpers.patch) SHA-256 `43f647180ca5a63da5aa7daf204d2966fdfaf15fc188cee3eafd69d9542192f1`. The accepted build uses the directory ending in b. The base was Returns90 plus its verified working tree on `perf/refinement` at `9e14059ab316e4c38e80641c87c687e642a62602`. The commit alone cannot reproduce the build.

## Where the compiler stopped

All twelve [remaining mixed cases](../.cache/returns90b/nextstream.log) used a named generator with a helper. The compiler could already execute the underlying local operations. A separate check in the stream pass recognized only arithmetic helpers. In the [first experiment](../.cache/helpers91/probe.log), checking closed local helpers let 16 named variants produce the same recipe as the equivalent inline form.

An [independent timing case](../.cache/helpers91/comparison.log) still paid for Python on repeat when it deleted a parameter. Moving only module input setup past the declarations [changed admission](../.cache/helpers91/orderprobe.log). The ordering pass had its own deletion restriction. The [second probe](../.cache/helpers91b/orderprobe.log) checked both orders with the shared rule and included prohibited targets.

## Shared proof

- [Tree analysis](../src/recompyler/_native_tree.py) keeps the short arithmetic check. For more complex helpers it accounts for parameters, stores, comprehension scopes and pattern captures. It restricts calls to unshadowed supported builtins with ordinary arguments. Free globals, indirect calls, explicit raises, suspended bodies, class patterns and writes through an object fall outside this proof.
- [Named streams](../src/recompyler/_native_named_streams.py) accepts match and deletion only at the specific nodes returned by the helper check. Fixed signatures, argument checks, protected bindings and the private consumer requirement still apply. The change does not move helper evaluation out of the loop. This matters for short circuiting and for exceptions such as StopIteration inside a generator.
- [Declaration ordering](../src/recompyler/_native_order.py) and helper analysis now share the recognition of capture names and simple local deletion targets. Module deletion and changes to protected names stay out. The binding check alone cannot establish that a variable is initialized on every path. Operand types, unsupported operations and runtime failures remain subject to ordinary compilation and replay.

No new bytecode operation, cache format or workload dispatch was needed.

## Independent checks

[Six helper families](../.cache/helpers91b/checks.py) cover unpacking, guarded sequence patterns, local deletion, mapping patterns, slices and nested rows. Each appears as a yielded value or filter with direct yield, a returned generator expression or yield from, and four consumers. The [results](../.cache/helpers91b/checks.log) moved from 0 to 144 of 144 programs with native reuse on changing arguments. The same sweep included 28 more programs with seven inputs each for errors, side effects and binding boundaries. Returns90 used a child for all 196 of those requests. Helpers91 used a child for 151, completed 8 natively and reused code 37 times.

Each release matched stock on 772 requests for status, stdout and the last diagnostic line. The initial in-process error reference missed CLI suggestions for NameError. The final check ran stock subprocesses for all 196 boundary requests, retaining those suggestions. The [1,008 earlier stream recipes](../.cache/helpers91b/checkstreams.log) and [159 pinned recipes or refusals](../.cache/helpers91b/payloads.log) were identical offline. These comparisons do not count as additional worker runs.

## Release checks

The [serial audit](../.cache/helpers91b/audit.log) matched all 477 application outputs, all 168 function observations and the five control groups. [Opcode reuse](../.cache/helpers91b/opcodes.json) stayed at 37 cases. [Empty-cache tests](../.cache/helpers91b/empty.log) included 120 pairs with changed arguments. [Independent variants](../.cache/helpers91b/positive.log) covered 280 fresh and isolated repeat pairs. [Worker eviction](../.cache/helpers91b/ownership.log), [prior release coexistence](../.cache/helpers91b/cross.log), [dependency shadowing](../.cache/helpers91b/shadow.log) and [standalone replay](../.cache/helpers91b/standalone.log) also passed.

[Staging](../.cache/helpers91b/stage.log) passed 2,194 tests. The [integrated selection](../.cache/helpers91b/shared.log) passed 908. The [staged](../.cache/helpers91b/stage-backend.log) and [shared](../.cache/helpers91b/shared-backend.log) backend runs each passed 122. A separate [historical selection](../.cache/helpers91b/historical.log) still had 11 failures and 27 passes. All failing IDs matched [Returns90](../.cache/returns90b/historical.log). These include earlier monitoring, cold-path, ownership and mixed-result checks and remain unresolved.

[Integration](../.cache/helpers91b/integrate.py) checked 318 inputs, the two test files and both archive hashes before applying the reviewed patch. The prior files were preserved. [Adapter refresh](../.cache/helpers91b/refresh.py) checked the three generated files against their previous hashes and the replacement build. [Identity verification](../.cache/helpers91b/identity.py) checked the compiler stamp and recipe ABI, including a changed target. The [archive check](../.cache/helpers91b/verify.log) matched all 2,306 extracted files with only additional bytecode caches.

## Coverage and launch cost

The [operation matrix](../.cache/helpers91b/expanded.json) preserved all 191 earlier application and upstream observations except timings. The [comparison](../.cache/helpers91b/checkmatrix.log) gained six fixed and six changing-input named generators. Reuse rose from 26 to 32 of 32 in each group. The 256 generated answers matched stock, including changes with argv. The new routes were child, native, reused, reused. With an empty cache and only the executable present, 20 pinned, zero upstream, four fixed and zero changing-input cases ran. All 159 pinned and 32 upstream programs reused after preparation. The upstream sample still omits 21 tracked operation targets. A count of programs with reuse says little about untested operand kinds, effects or exceptional paths.

[Process comparisons](../.cache/helpers91b/comparison.py) rotated four implementations, then reversed the orders after integration using the same archive. Each of eight orders used a fresh directory and two launches per implementation. RecomPyler ran with `run --native`. Every pair matched stock output. The [table](../.cache/helpers91b/post.log) shows median fresh / repeat foreground milliseconds. The nine programs were written separately from the generated matrix.

| Case | Stock | Returns90 | Bundled Python | Helpers91 |
|---|---:|---:|---:|---:|
| Delete local | 69.19 / 68.26 | 84.43 / 71.47 | 67.29 / 66.84 | 33.85 / 7.68 |
| Unpack | 62.60 / 60.75 | 77.75 / 62.63 | 56.83 / 56.63 | 39.42 / 13.88 |
| Sequence pattern | 73.13 / 70.35 | 88.45 / 72.94 | 68.22 / 68.69 | 30.84 / 6.73 |
| Mapping pattern | 95.50 / 94.81 | 118.65 / 101.80 | 100.85 / 100.78 | 37.29 / 12.92 |
| Slice | 59.18 / 58.22 | 79.72 / 64.84 | 60.02 / 59.55 | 33.26 / 8.31 |
| Nested rows | 37.78 / 37.57 | 54.94 / 37.19 | 36.70 / 35.10 | 36.47 / 10.49 |
| Early exit | 20.16 / 18.72 | 27.65 / 21.82 | 17.93 / 18.01 | 30.43 / 5.72 |
| Three items | 20.24 / 19.60 | 28.48 / 21.80 | 18.55 / 18.28 | 30.53 / 5.68 |
| Arithmetic control | 61.98 / 63.34 | 30.94 / 6.35 | 60.02 / 61.40 | 31.38 / 6.17 |

All six larger scans improved against Returns90 on both launches. Repeat gains ranged from 3.55× to 10.84×. For early exit and three items, the first launch regressed by 2.78 and 2.05 ms against Returns90 and by about 10 ms against stock. The arithmetic control already reused. A small fresh regression there and the narrow fresh lead over stock on nested rows warrant caution.

Totals below cover 72 pairs per implementation. Drain measures time after foreground completion until all descendants exit, including polling delay. CPU covers the process tree across both launches and drain. Do not add CPU to elapsed time. Returns90 spent substantial time on background work for the programs it could not reuse.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | CPU ms |
|---|---:|---:|---:|---:|
| Stock | 3,990.6 | 3,914.7 | 5.0 | 7,578.1 |
| Returns90 | 4,717.7 | 3,674.9 | 13,505.4 | 18,984.4 |
| Bundled Python | 3,917.9 | 3,872.4 | 4.6 | 7,640.6 |
| Helpers91 | 2,418.8 | 619.5 | 4.0 | 2,656.2 |

The [worker timings](../.cache/helpers91b/workerbench.log) used four order rotations per cache state. All nine programs followed child, native, reused, reused on empty caches and native, reused, reused, reused on populated caches. Only the arithmetic control reused on Returns90. For the six full scans, median first requests including worker startup took 50.27–57.84 ms empty and 6.03–13.01 ms populated. Third requests after empty starts took 1.22–7.58 ms. Timing for a worker request excludes subsequent shutdown.

## Original 159 programs

[One rotating pair per program](../.cache/helpers91b/portfolio.log) verified every pinned stdout hash across four implementations. Total is the two foreground columns plus additional drain, before rounding.

| Implementation | Fresh ms | Repeat ms | Additional drain ms | Total ms |
|---|---:|---:|---:|---:|
| Stock | 15,387.0 | 15,023.7 | 11.0 | 30,421.6 |
| Returns90 | 5,759.3 | 1,669.0 | 9.4 | 7,437.7 |
| Bundled Python | 15,544.6 | 15,165.1 | 21.4 | 30,731.0 |
| Helpers91 | 5,767.6 | 1,673.6 | 9.4 | 7,450.6 |

Helpers91 ran 2.668× faster fresh and 8.977× faster on repeat than stock in aggregate. It beat stock on 153 fresh launches and all 159 repeats. Against bundled Python the aggregate ratios were 2.695× and 9.062×. Against Returns90 it took 0.14% longer fresh and 0.28% longer on repeat. Total time including drain increased 0.17%. One sample per case cannot establish a small effect. There is no demonstrated improvement on the original panel.

## Next investigation

[Joining the reader traces to this run](../.cache/helpers91b/next.log) verified the reader prefix against the prior diagnostic and all 159 fixture hashes. The 139 scripts requiring the packaged runtime at startup spent 3,925.95 ms more fresh than on repeat. Of those, 31 nested construction cases accounted for 851.49 ms. Ten stopped at an outer `for`, 16 at a closing parenthesis and five had not advanced from the initial token. A stopping token helps locate the next diagnostic. It cannot establish that a single parser change will complete an application. The timing gaps include other startup costs and are not projected savings.

Investigate shared iteration for bounded nested integer sequences, including owner lifetime, negative indexing, repeated references, empty rows and replay before output. Separate read-only views from mutation. Check unrelated refusals for added planning costs. DeltaBlue alone still lost to stock over both launches combined, by about 9 ms in this run. Check its graph planning independently. True None exits in mixed numeric helpers still replay. Expand upstream examples for the 21 unobserved targets before drawing broad conclusions about Python coverage.

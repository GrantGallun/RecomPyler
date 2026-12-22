# Sequence72 · Private lists in recursive frames

The [serial audit](../.cache/sequence72s/audit.log) reached **159 of 159** on the original inputs. Meteor is the only change since [Comprehend71](NATIVE-COMPREHENSIONS-2026-12-21.md). All 159 [worker histories](../.cache/sequence72s/all_apps.json) start with a Python child, then a native execution and a reuse of the native image. The worker runs each request again with fresh application state. This count says nothing about arbitrary Python programs or first-launch independence.

The Windows x64 [portable release](../.cache/sequence72s/final) has ZIP SHA-256 `93aec8e0f686fbb595a03f4814fc4bb5d538a8d4aefb17940d9b104dd2b2780e`. Exclude the exploratory .cache/sequence72 build and the rejected .cache/sequence72r build. All release evidence below uses .cache/sequence72s.

## What the compiler proves

The previous [profile](../.cache/comprehend71r/meteor.json) put about 95% of function time in recursive search. The setup and result checks still have to run. The [new lowering](../src/recompyler/_native_sequences.py) emits ordinary arithmetic, branches and calls for the original control flow, including comprehensions and one-use generators. It constructs numeric maps by evaluating entries in order and searches from the last entry. List iterators retain the original object across rebinding and check length on every iteration. Nested bindings use the same slot interference analysis as [private method graphs](../src/recompyler/_native_nested.py). Separate entry points let a recursive frame reuse physical slots. Constants, module cells and contiguous argument blocks keep fixed locations.

The [launcher](../tools/native_run.h) copies scalar arguments into a checked child frame. The new calls use one to twelve runtime arguments, no result other than private mutations, and no memoization. Child branches stay inside the body. A back edge must land on a fuel check. Depth stops at 64. A [request-local pool](../tools/native_sequences.h) stores lists by checked one-based handles. Child frames reclaim all lists above their entry boundary on return. Rejecting stores of lists inside a recursive frame prevents a child list from escaping through an older one. The separate pool for immutable digit strings lasts through output. Both pools share a limit of 4,194,304 allocated element words. Bounds, arithmetic, allocation and output failures return to the original execution path before publication.

Numeric sequences admit exact whole values below 2 ** 53 in magnitude. True division requires zero remainder. The compiler tracks float origins through arithmetic, aliases and loop assignments. Integral floats can participate in numeric equality and key lookup. Indexes, ranges, digit joins and integer output require integer origins. Bounded integer set materialization preserves CPython 3.14 table order through the first resize, including collisions and negative hashes. The separate immutable set representation covers values 0 through 62. It is valid for order-independent operations such as intersection, difference and subset comparisons. The only lowered loop over a mask writes the same scalar to distinct private positions. A general order-sensitive loop declines.

Direct standard bisect imports use the existing module-origin and authenticated local-shadow checks. The [ABI](../tools/build_release.py) covers the new header and standard provider. Cached lookups recheck absence of a local provider even when the script moves. The [independent tests](../tests/test_native_sequences.py) also exercise a recursive graph traversal without an import. General object lists, escaping child collections, arbitrary iterators, custom comparisons and general text remain outside this proof.

## Independent execution and fallback

The [original fixture](../.cache/parity-1215/fixtures/meteor.py) has SHA-256 `c31026d5f5c10e4c0443485b58f5a2e088408cbcf88b0c7cf7ef5eeef022dde3`. Its final plan contains 1,347 instructions. The [standalone checks](../.cache/sequence72s/oracle.log) matched all 3,242 output bytes on native-cold, native-run and an isolated cached launcher with no runtime alongside it. Four further copies removed the entire reference table, validation assertion and unused timing wrappers. Limits of 2, 10, 26 and 60 produced four distinct stock-matching results. The final result also matched the original. Inverting the original assertion triggered Python replay twice without partial output. The planner never calls the program to produce an answer.

[120 separate programs](../.cache/sequence72s/positive.json) compared fresh and isolated repeat output against stock. They cover permutation construction, graph traversal, negative hashes, collisions and indexed updates. [Six provider checks](../.cache/sequence72s/shadow.json) covered fresh planning, reuse, a new local bisect module and relocating identical input. Earlier direct planner results for all 159 programs were unchanged in the [byte comparison](../.cache/sequence72s/payloads.json). That comparison excludes environment-dependent planning. Only an authenticated import with the actual script directory admits the new bisect route.

## Whole-process results

[Six rotating paired orders](../.cache/sequence72s/timing.json). Foreground medians in milliseconds for a fresh cache and a repeat with the same cache. The release columns use explicit `run --native`. The final column includes descendant drain for both launches. Training can outlive a process and dominate this separate cost.

| Program | Stock | Bundled | Comprehend71 | Sequence72 | Pair including drain, old → new |
| --- | ---: | ---: | ---: | ---: | ---: |
| Meteor | 80.78 / 79.91 | 79.52 / 79.47 | 101.04 / 91.35 | 43.60 / 15.92 | 1415.61 → 59.43 |
| Graph traversal | 27.14 / 26.24 | 26.03 / 25.82 | 39.37 / 28.50 | 26.61 / 11.12 | 242.23 → 37.85 |
| Ordered strings | 15.47 / 14.96 | 13.97 / 13.45 | 25.45 / 19.78 | 20.64 / 5.48 | 406.12 → 26.19 |
| Short ordered strings | 14.69 / 14.71 | 13.06 / 12.54 | 21.19 / 18.21 | 20.02 / 5.19 | 39.41 → 25.34 |
| Widgets | 53.88 / 53.41 | 46.08 / 45.41 | 36.53 / 7.18 | 36.19 / 7.13 | 43.95 → 43.40 |
| DeltaBlue | 26.42 / 26.00 | 25.31 / 24.91 | 63.21 / 7.21 | 61.82 / 7.32 | 70.49 → 69.21 |
| Richards | 39.15 / 38.07 | 37.51 / 37.59 | 32.07 / 7.25 | 32.02 / 7.36 | 39.46 → 39.49 |

The first three programs improved against the previous release in all six orders in both phases. The short sort won five first launches and six repeats. Stock won the two sorts on first launch. Existing native controls were mixed. In the [separate worker samples](../.cache/sequence72s/timing.log) Meteor changed from five children to one child, one native request and three reuses. First, second and steady medians changed from 111.33 / 105.39 / 101.42 ms to 57.80 / 13.17 / 8.78 ms.

[Four ordinary orders](../.cache/sequence72s/ordinary.json) for Meteor gave 93.09 / 84.65 ms on Sequence72 against 97.32 / 91.25 ms on Comprehend71 and 80.40 / 79.97 ms stock. The ordinary pair with background drain still took 1,395 ms on Sequence72. This release changes explicit native planning and workers. The ordinary path still pays for Python launch and training. The ordinary differences are mixed across the independent inputs and do not justify a speedup claim.

## Release checks and correction

The [rejected build](../.cache/sequence72r/stage.log) assigned output code 171 to digit strings. The existing float format adds a list flag to base code 170. Four list series tests and the range snapshot test replayed instead of running natively. All five passed on Comprehend71 and failed again on the candidate. The replacement reserves 170 and 171 for hexadecimal floats and assigns 172 and 173 to integer and digit-string lists. [All 94 focused checks](../.cache/sequence72s/focused.log) passed before the release audits were repeated.

The [serial audit](../.cache/sequence72s/audit.log) matched 477 outputs, preserved 168 function records and passed all 114 checks. All [37 opcode controls](../.cache/sequence72s/opcodes.json) retained native reuse. [Archive checks](../.cache/sequence72s/verify.log) matched 2,305 files to extraction and verified [the membership changes](../.cache/sequence72s/members.log). [The source manifest](../.cache/sequence72s/source-state.json) tracks 307 packaged sources and nine launcher inputs. [The ABI check](../.cache/sequence72s/identity.log) binds the recipe to the runtime.

## Integration

The [staged](../.cache/sequence72s/stage.log) and [shared](../.cache/sequence72s/shared.log) suites each passed 1,333 tests. The [patch](../.cache/sequence72s/sequence.patch) has SHA-256 `b4d942bf6c88ff4f321e0f32c057af5e06d78dd3d930dc86e9bf963ccd34f76d`. The [integration check](../.cache/sequence72s/integrate.py) rechecked the old and new release hashes, saved the five previous sources in [previous.zip](../.cache/sequence72s/previous.zip) and verified all 316 inputs and the new test after application. The three generated Frame69 files in the shared tree remain unchanged. The [shared ABI](../.cache/sequence72s/shared-identity.log) matches the portable release.

[Four post-integration orders](../.cache/sequence72s/post.json) reproduced all four explicit improvements over Comprehend71 in both phases. Meteor took 43.40 / 15.73 ms against 105.62 / 91.03 ms previously, 80.47 / 79.81 ms stock and 80.13 / 79.05 ms bundled. Resident reuse was 8.95 ms. Graph traversal took 26.67 / 11.05 ms against 39.59 / 28.73 ms previously. The two sorts took 20.98 / 5.50 and 20.28 / 5.38 ms. Stock still won the two sorts cold and was essentially even on graph traversal cold.

A [separate historical rerun](../.cache/sequence72s/historical.log) of 38 previously failing tests had 27 passes and the same 11 failures as [Comprehend71](../.cache/comprehend71r/retry.log). These remain open. They cover ordinary cold recovery, loop lifetimes, mixed products, monitoring, literal layout and exception handling. The selected regression suite is narrower than the entire repository.

## Did the coverage work pay off?

The [integrated comparison](../.cache/sequence72s/portfolio.py) timed one pair per original program per implementation. All 159 original source digests and 1,590 stdout digests matched. Each pair used a new cache, waited for descendants after each process, then discarded the cache. Order rotated across programs. Python runs used the stock and bundled interpreters. All three RecomPyler builds used explicit native mode. These are [summed measurements](../.cache/sequence72s/score.log) from one pass, useful for setting priorities. Small changes need repeated trials.

| Implementation | Fresh foreground, s | Repeat foreground, s | Extra drain, s | Both process trees, s |
| --- | ---: | ---: | ---: | ---: |
| Stock | 12.101 | 11.812 | 0.010 | 23.924 |
| Bundled | 12.142 | 11.779 | 0.010 | 23.932 |
| Callguard | 5.242 | 2.879 | 29.627 | 37.748 |
| Comprehend71 | 4.429 | 1.331 | 1.231 | 6.991 |
| Sequence72 | 4.348 | 1.256 | 0.010 | 5.614 |

Sequence72 beat stock on 152 fresh and 159 repeat launches. The summed foreground speedups are 2.78× and 9.40×. Geometric means of individual speedups are 2.27× and 8.47×. Against Callguard, first-launch times were mixed, with 78 wins and 81 losses. Repeat launches won on 118 programs.

The [cohort breakdown](../.cache/sequence72s/score.py) explains the benefit. The 61 programs that originally needed children improved from 2.545 to 1.746 seconds fresh and 2.037 to 0.456 seconds on repeat. Every one improved on repeat. Those programs account for 29.621 seconds of the old background drain. Across the original 98 residents the corresponding totals changed from 2.696 to 2.602 seconds and from 0.843 to 0.800 seconds. With Meteor excluded, the previous 158 residents changed from 4.327 to 4.304 seconds fresh and 1.240 to 1.240 seconds on repeat against Comprehend71. No broad speedup is attributed to the last change.

## Next measurements

The worker coverage count is saturated for this corpus. Stop using the count to rank work. Separate the time spent importing the planner, validating scope, trying alternate representations, allocating slots and building the first native image. DeltaBlue has the largest measured fresh deficit to stock at 35.8 ms. Check independent nested methods and shorter scripts before sharing or deferring work. Preserve warm-cache startup, provider validation and late promotion. The largest repeat costs were recursive search and numeric loop programs. Separately measure whether ordinary launches can avoid duplicate training when a complete native plan is available, without requiring a different invocation or delaying simple Python starts.

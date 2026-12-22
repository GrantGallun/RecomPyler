# Shared calls and bounded storage for private programs

December 21, 2026 · Nested70 · Windows x64 · comparison with [Frame69](NATIVE-FRAME-EMISSION-2026-12-21.md)

**Integrated at 157/159.** [Release archive](../.cache/nested70s/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `a9b9f512e21331c815ae6478cdb4f65bc1bf10a986e24f21e575d547e521b69e`. DeltaBlue now runs from a saved native plan. Meteor and Widgets still launch children.

## What changed

[Private68](NATIVE-PRIVATE-BINDINGS-2026-12-21.md) reached a frame limit. Inlining every method duplicates code, while reserving a distinct physical frame for every outlined method exhausts the slot budget. The [new lowering](../src/recompyler/_native_nested.py) retries after slot exhaustion. It uses the [existing shared body and return routing](../src/recompyler/_native_graphs.py). A preliminary walk finds possible constructors and field kinds. Each receiver and stored kind must still match at runtime. No program names, fixture sizes, output values or input hashes participate in admission.

The allocator tracks values that remain live at each call. It computes a summary of all locations a callee or any of its callees may overwrite and prevents reuse of the caller's live values there. Distinct callers can reuse storage. Constants, buffer pairs, module and class cells and range cursor constraints retain fixed storage. The return selector survives all nested calls and a single continuation needs no selector write. After coloring and removing redundant moves, the original [DeltaBlue](../.cache/parity-1215/fixtures/deltablue.py) fits in **108 of 128 slots and 3,875 of 4,096 instructions**. The existing launcher, helper set and limits are unchanged.

The graph path also handles opaque private labels, mutable globals, unrelated fields that share a spelling and inactive special methods. Aliases observe the last tagged store. A global receiver of an augmented assignment survives replacement during the right operand. Mixed integer and floating-point field arithmetic uses checked conversion and a magnitude bound. The uncertain type cannot be printed or otherwise observed as a definite integer or float. Local integer-keyed tables retain the evaluated reference values and preserve lookup failure. A recursive edge back into a live shared body, a failed runtime check or an observable diagnostic replays the source before any native output. Unsupported operations still decline.

The new [binding tests](../tests/test_native_private_bindings.py) and [nested call tests](../tests/test_native_nested.py) cover independent aliases, dispatch, alternate continuations, negative strides, global replacement during arithmetic, missing keys and arithmetic at the precision boundary.

## Whole-process results

The [driver](../.cache/nested70s/timing.py) used six rotated orders per input. Each pair comprised a fresh launch and the first populated-cache launch, with descendant exit awaited between them. The release columns use explicit `run --native`. Entries are median foreground milliseconds, fresh / repeat. The last column is the median elapsed time for the pair including both drains. No ordinary launch improvement is claimed. [Raw measurements](../.cache/nested70s/timing.json) and [summary](../.cache/nested70s/timing.log).

| Program | Stock | Bundled | Frame69 | Nested70 | Pair with drain, Frame69 → Nested70 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original DeltaBlue | 26.05 / 25.90 | 25.01 / 24.87 | 57.59 / 29.51 | 62.19 / 7.17 | 2825.97 → 69.45 |
| Independent nested counters | 61.50 / 61.37 | 63.03 / 62.40 | 80.85 / 126.72 | 37.18 / 6.99 | 2098.78 → 44.30 |
| Short counter loop | 14.93 / 14.44 | 13.40 / 13.02 | 31.35 / 20.07 | 35.07 / 5.64 | 1695.36 → 40.86 |
| Global replacement | 30.27 / 30.11 | 30.62 / 30.22 | 45.30 / 33.92 | 21.16 / 6.80 | 255.17 → 28.05 |
| Aliased fields | 23.15 / 22.73 | 21.63 / 21.41 | 36.40 / 20.10 | 20.04 / 5.20 | 385.54 → 25.40 |
| Richards | 38.45 / 38.23 | 37.66 / 37.69 | 31.04 / 7.26 | 30.97 / 7.20 | 38.41 → 38.25 |
| Barnes–Hut | 34.77 / 34.39 | 33.40 / 32.96 | 42.66 / 13.61 | 43.27 / 13.39 | 56.34 → 56.77 |

DeltaBlue and the short loop were slower fresh on all six pairs versus Frame69. All five newly admitted workloads beat Frame69 on every repeat. Stock still wins for one fresh DeltaBlue run and for the first two launches combined. Most of the elapsed savings versus Frame69 come from avoiding background training when explicit native execution succeeds. Controls show mixed results.

In four separate worker trials both releases started DeltaBlue with a child. Nested70 then ran natively and reused the program three times. Request medians were 75.74, 4.50 and 2.54 ms respectively, compared with 65.98, 44.02 and 41.20 ms for Frame69's child requests. This still requires a child on the first worker request. A [standalone check](../.cache/nested70s/check.log) also verified the populated-cache result with only the launcher present.

## Validation and limits

* [Serial audit](../.cache/nested70s/audit.log) matched 477 outputs, 168 unchanged function records and 114 checks. [37 opcode cases](../.cache/nested70s/opcodes.json) retained reuse. The [route table](../.cache/nested70s/all_apps.json) gained only DeltaBlue, with no losses. Only its plan changed among [27 pinned class programs](../.cache/nested70s/payloads.log).
* [160 cases](../.cache/nested70s/positive.json) matched stock on fresh native launches and isolated repeats. These comprise 128 private binding variants, 24 nested counter programs and eight modified DeltaBlue sizes. The first counter generator exposed a limitation. A literal table before the frame fills prevents the retry, and a method beyond the 16-active-call limit declines. [Six controls](../.cache/nested70s/limits.json) confirmed correct fallback across all four builds. The positive counter generator exercises a call before the table and keeps depth within the existing limit. Preserve the original generators in `early.py` and `deep.py`.
* The [staged](../.cache/nested70s/stage.log) and [integrated](../.cache/nested70s/shared.log) focused suites exercised 270 cases each. The [185 guard and one-shot tests](../.cache/nested70s/guard.log) require the packaged extensions and fork interpreter. An initial attempt with stock Python could not load the fork adapter.
* The [broader suite](../.cache/nested70s/broad.log) passed 3,926 tests with 38 failures. All 38 reproduced on [Frame69](../.cache/nested70s/baselinefail.log). Isolated mode enables safe paths, which the local linker rejects. With normal import paths 27 passed and the same 11 failed on [Frame69](../.cache/nested70s/bstock.log) and [Nested70](../.cache/nested70s/sstock.log). Six monitor tests supply an empty module table where training expects builtins. Five others concern cold discovery, loop lifetimes, mixed output reuse, literal handling and sequence exception handling. These are open baseline issues.
* [Archive verification](../.cache/nested70s/verify.log) checked 2,299 members. The new module and its bytecode were the only additions. The launcher freezes the changed planner. [Member comparison](../.cache/nested70s/members.log) checked the other changes. [Source manifest](../.cache/nested70s/source-state.json), [integration patch](../.cache/nested70s/nested.patch) and [pre-integration backup](../.cache/nested70s/previous.zip) are preserved.
* Exclude `.cache/nested70` exploratory builds and `.cache/nested70r`. A failed directory change built the latter from shared sources. The two regenerated adapters and stamp were saved in [regenerated.zip](../.cache/nested70r/regenerated.zip) and [restored by hash](../.cache/nested70r/restore.py) from Frame69 before integration. The corrected build required the isolated directory and new compiler module. Shared adapters remain the verified Frame69 files.

## Integrated repeat and next steps

[Four more orders](../.cache/nested70s/post.json) against the verified integrated sources reproduced the tradeoff. For DeltaBlue, fresh / repeat medians in ms were 27.00 / 27.72 stock, 25.53 / 24.77 bundled, 57.82 / 29.91 Frame69 and 63.75 / 7.34 Nested70. The counter simulation moved from 96.33 / 152.52 to 46.83 / 8.35. The short loop moved from 30.81 / 20.08 to 35.44 / 5.55. Every pair agreed on output.

Investigate Widgets by separating class construction and import semantics from ordered comprehensions, reference lookup, tuple sorting and hashing. Meteor has different needs around immutable sets, recursion and ordered insertion. Require independent programs and explicit cold measurements before expanding either path. Investigate earlier eligibility checks for unsupported table syntax and the cost of repeated lowerings. Keep ordinary foreground launch, training drain, explicit native execution and resident worker timings separate.

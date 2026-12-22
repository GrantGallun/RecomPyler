# Private record bindings and nested call expansion

December 21, 2026 · Windows x64 · Private68 investigation from [Classes67](NATIVE-CLASS-STATE-2026-12-21.md)

**Decision. Keep Classes67 as the verified baseline at 156/159.** Private68 advanced the original [DeltaBlue](../.cache/parity-1215/fixtures/deltablue.py) planner but did not eliminate its child. The fresh explicit launch of the full program regressed in four of four pairs. There was no new application release or coverage audit.

## Reproduction and staged work

The shared checkout remains at Classes67 with uncommitted changes. The isolated copy is in `../../rp-private68`. Its [manifest](../.cache/private68/stage.json) includes 311 release inputs and one new test. The [candidate patch](../.cache/private68/candidate.patch) SHA-256 `28d3ccbfcbaa2adac88d1e4ebaeb83ffa897858799c890734d3444cc1f1653e9` passed an application check against the unchanged shared sources. Do not apply the patch as a release. The [validated test build](../.cache/private68/validated/recompyler-0.2.0-win-amd64.zip) SHA-256 is `2681594dc740e2bf6bed1c2af81670bcfde136eacceb28bcaa761afb48dd2c21`. The earlier `private68/final` folder predates two corrections and is superseded. [Source comparison](../.cache/private68/source_check.log) and [runtime identity](../.cache/private68/identity.log) match the validated build.

* [Numeric declarations](../../rp-private68/src/recompyler/_native_numeric.py) collect direct function-level global declarations in the shared function analysis. The graph compiler alone opts into rebinding. Mutable globals use real cells and reads snapshot the value before subsequent expressions. Unresolved stores, incompatible kinds and nested global declarations decline.
* [Record handling](../../rp-private68/src/recompyler/_native_records.py) separates field layout and storage and tracks inactive protocols. The default object truth shortcut is unavailable for a record if a length override might run. Dispatch in the specialized retry still tests actual receiver tags, including after refining by construction site or positional arity.
* [Graph lowering](../../rp-private68/src/recompyler/_native_graphs.py) can pass private text through checked storage without materializing it. Only literal text and a single literal `%s` with an exact machine integer are supported. Operand evaluation remains in the program. Truth tests, comparisons, output or callbacks requiring that text must decline. A conditional diagnostic can replay in Python before any output is published.
* A conflicting integer/reference field causes a bounded retry using a companion kind tag. A lexical owner or comparison gives a hint. The tag guards every specialized load against an incompatible last store or missing field. This is an experiment with one conflicting name and a strict integer-zero policy. It cannot represent a changing integer/float field or guarantee that every receiver on a loop back edge has been seen.

The first broader test run exposed an incompatible function analysis call and acceptance of a global declaration under a skipped branch. After correcting both and rebuilding, [256 selected tests](../.cache/private68/focus3.log) passed, including [28 new cases](../../rp-private68/tests/test_native_private_bindings.py). [128 generated programs](../.cache/private68/cases.py) matched stock on [fresh and isolated repeat launches](../.cache/private68/matrix.log). [27 pinned class workload plans or refusals](../.cache/private68/payloads.log) stayed identical. No claim of full semantic validation is made for this candidate.

## Whole-process cost

The [driver](../.cache/private68/timing.py) rotated four orders, with fresh and populated caches and a wait for descendant exit. [Results](../.cache/private68/evidence.log) below are foreground medians in milliseconds for explicit native execution. The last column measures the entire pair including drain. All compared outputs matched stock. The two [DeltaBlue extracts](../.cache/private68/benchmarks.py) keep its definitions but replace the final driver. They measure components only. The other two additions are independent. Each of these four moved from five worker children to child, native and three reuses. The full program still used five children.

| Program | Stock fresh / repeat | Bundled | Classes67 | Private68 | Pair with drain, Classes67 → Private68 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original DeltaBlue | 28.97 / 28.46 | 27.80 / 26.51 | 62.04 / 31.61 | 71.73 / 32.10 | 3421.05 → 3429.99 |
| Variable construction extract | 23.29 / 22.05 | 22.28 / 21.41 | 52.12 / 22.93 | 33.53 / 8.64 | 261.61 → 42.16 |
| Strength comparison extract | 34.53 / 33.42 | 32.14 / 32.25 | 64.19 / 36.33 | 29.64 / 5.45 | 333.03 → 35.33 |
| Global replacement | 34.63 / 33.90 | 34.23 / 32.63 | 48.16 / 36.68 | 23.40 / 7.23 | 281.74 → 30.94 |
| Shared field spelling | 25.10 / 25.31 | 25.39 / 21.67 | 39.07 / 20.47 | 21.55 / 5.44 | 416.87 → 27.02 |
| Richards | 40.03 / 40.41 | 39.33 / 39.95 | 34.81 / 7.92 | 33.16 / 7.74 | 42.50 → 41.01 |
| Barnes–Hut | 40.23 / 37.45 | 37.35 / 35.60 | 45.64 / 13.94 | 46.38 / 14.51 | 60.22 → 60.49 |

In [two ordinary orders](../.cache/private68/ordinary.log), DeltaBlue took 41.84 / 30.06 ms versus 44.39 / 29.92 ms on Classes67. Drain was 3,178.48 versus 3,156.46 ms and the entire pair took 3,250.38 versus 3,230.77 ms. Stock took 54.28 ms for the pair. The short foreground sample does not establish a general gain. Offline training is still the largest cost.

## Where the original program stops

The fixture SHA-256 is `906e8c50a02a2594469f8645b6fc9a58c2f23ee3972e5e186c6f4f53281c3789`. [Classes67](../.cache/private68/before.log) stopped after 12 rows on the first label at line 80. The [actual candidate planner](../.cache/private68/checkpoint.log) reaches all 12 record declarations. It detects the conflict at line 93 after 457 rows, then reaches line 467 in constraint removal and exhausts 128 slots after 1,681 rows. The ordinary instruction-overflow retry cannot fix slot exhaustion.

### Offline sizing only

These experiments deliberately relax planning limits in a separate process, approximate a private dictionary lookup, model active cycles as replay and omit the true cost of mixed numeric fields. No modeled rows were serialized or executed. The figures describe expansion pressure and cannot establish correctness, actual runtime coverage or profitability.

| Model | Rows before constant prefix | Slots | Distinct function definitions expanded |
| --- | ---: | ---: | ---: |
| [Inline](../.cache/private68/estimate2.log) | 120,021 | 183 | 62 |
| Current sharing | 55,289 | 362 | 62 |
| [Nested sharing including constructors](../.cache/private68/ctor.log) | 4,035 | 687 | 54 |
| [Version by all allocated classes](../.cache/private68/both.log) | 14,554 | 2,173 | 62 |
| [Seed all receiver and field facts](../.cache/private68/alltags.log) | 5,066 | 765 | 62 |

The small 54-definition result misses later receivers. Reusing those early dispatch tables could force replay during normal execution. The seeded model uses the first diagnostic expansion as an oracle, which would itself be too expensive in production. It identifies the need for an inexpensive prepass over constructors, field kinds and dispatch groups. The model has 60 shared bodies and 367 return-routing rows. Its [simplified frame estimate](../.cache/private68/pressure.log) still needs 250 nonconstant slots on the longest modeled call path even if sibling frames reuse storage. There are 38 more constant slots. [One common integer guard exit](../.cache/private68/guardmodel.log) removes 541 rows. Jump threading and unreachable elimination project 4,409 rows including constants, still over 4,096. [104 possible checked field loads](../.cache/private68/loadmodel.log) match a four-instruction shape before liveness validation.

## Next decision

Test a shared representation of call sites and bodies with precomputed receiver sets and a real liveness calculation across calls. Preserve values on recursive edges, separate mutable globals from private slots and check the original driver before promotion. Keep mixed numeric tags, dictionary reads, cycle recovery and late receiver coverage as explicit proof obligations. Avoid increasing the limits or issuing another release solely for isolated examples. In parallel planning, prioritize attribution of the three-second training bill without suppressing late promotion. Keep execution serial and preserve the verified archive.

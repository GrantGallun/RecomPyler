# Inherited sequence operations and default equality

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Slotguard](../.cache/slotguard/final/recompyler-0.2.0-win-amd64.zip) extends ordinary typed frame execution. The starting release was [Framepasses](NATIVE-FRAME-PASSES-2026-12-20.md). No changes to discovery, admission, retirement or explicit native recipes.

## Following the exits

The earlier [exit grouping](../.cache/exittrace/group.log) found 60 length calls and 30 iterator constructions on a list subclass among 272 exits in 16 bodies with no completions. The first [experimental build](../.cache/seqslots/capture.log) admitted inherited sequence operations alone. Its [separate instrumented copy](../.cache/seqslots/trace.log) showed execution progressing through the queue length and front removal to the next method load in `Planner.make_plan`. Other loops reached `c != determining`. DeltaBlue still recorded 515 exits and 27 retirements. More permissive comparison dispatch had already exposed thousands of later exits in another program. The next experiment checked whether the actual comparison could invoke Python.

The [combined prototype](../.cache/baseeq/capture.log) reduced those counts to 460 and 21. The production candidate also handles a negative result from the comparison API, publishing the live prefix and unwinding at the comparison. The [production capture](../.cache/slotguard/capture.log) preserved those lower counts. In [the 66 ordinary entry records](../.cache/slotguard/entries.log), the other six applications matched [the baseline](../.cache/framepasses/entries.log). DeltaBlue went from 18,128 attempts and 515 exits to 22,664 attempts and 460 exits. This adds 4,591 dispatches without a recorded deoptimization. The two backedges at offsets 72 and 120 of `add_constraints_consuming_to` accounted for 3,985 of the new total, up from 202 together. Entries can cover partial bodies or return to the interpreter. The ordinary launcher also counted other hits, including stencil calls.

## Proof at the operation

- Both length paths in [the typed emitter](../src/recompyler/ir/typed.py) use the same size and ownership logic after checking the builtin binding. On a miss in the existing exact type checks, the [frame provider](../src/recompyler/_source_frames_native.c) first requires list or tuple storage, then compares the effective sequence length slot with that base's slot. The CPython fork consults this slot before mapping length. No length result is cached.
- For a specialized sequence loop, check the iterator slot independently. Construct the normal Python iterator, check its concrete type and keep the existing index and exhaustion logic. Leave shadow storage checks intact. [Slot observations](../.cache/seqslots/slots.log) show that replacing either operation can leave the other inherited. Recheck at use. Method calls, indexing and mutation retain their own dispatch rules.
- For object operands of equality and inequality, require two exact integers or two operands with the base object comparison, including the singleton None with its base wrapper. Check both sides because a strict subtype can receive the reflected comparison first. Retain Python's comparison API. Any override, even on identical operands, can return an arbitrary object or raise. Before releasing owned operands, check for a surviving reference, counting both owned slots on alias. Exact integers need no finalizer check. Other operand combinations keep the existing numeric checks.
- The [focused tests](../tests/test_typed_sequence_slots.py) exercise both collection bases, changes to methods after installation, indexing overrides, queue mutation, reflection, NotImplemented, exceptions and finalizers. For last-reference alias and temporary length examples, Python can resume at the producer call. The separate raw-pointer test checks the ownership decision without artificially extending either lifetime.

## Whole processes

The [ordinary comparison](../.cache/slotguard/matrix.py) rotates release order across four independent cache roots per program and release. Each root contributes one fresh and three populated launches. Stock and bundled Python each contribute twelve launches. Standard output and working files must match. All times below are foreground medians in milliseconds except the last two columns, which sum time waiting for descendants after the four fresh launches in seconds. [Measurements](../.cache/slotguard/matrix.json) and [aggregation](../.cache/slotguard/analyze.py) are local. The first seven applications match the earlier background study. The last three are independent controls and excluded from those averages.

| Program | Stock | Bundled | Prior fresh | New fresh | Prior repeat | New repeat | Prior wait | New wait |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| tree | 128.24 | 114.30 | 134.42 | 133.78 | 122.94 | 129.04 | 6.38 | 6.79 |
| psro | 75.34 | 52.85 | 71.41 | 69.65 | 52.41 | 53.58 | 2.49 | 2.41 |
| _cpp_embed_headers | 49.55 | 41.12 | 51.87 | 54.30 | 48.41 | 44.18 | 3.12 | 3.14 |
| yaml | 47.56 | 35.61 | 51.22 | 44.65 | 35.42 | 37.36 | 2.53 | 2.59 |
| deltablue | 29.43 | 28.64 | 46.67 | 46.20 | 26.90 | 27.70 | 16.06 | 16.24 |
| barnes_hut | 38.94 | 35.50 | 50.24 | 51.63 | 36.72 | 40.83 | 12.98 | 12.74 |
| meteor | 86.26 | 84.73 | 97.34 | 98.24 | 86.82 | 88.86 | 6.84 | 7.05 |
| dispatch | 66.39 | 65.76 | 82.34 | 79.58 | 63.62 | 64.46 | 1.35 | 1.27 |
| buckets | 45.10 | 46.30 | 56.93 | 56.99 | 48.94 | 32.04 | 1.38 | 1.48 |
| plain | 47.06 | 45.33 | 55.13 | 66.04 | 28.96 | 29.08 | 1.46 | 1.49 |

Across the seven original applications, the geometric mean speed ratios were 1.014× fresh and 0.973× repeat against Framepasses, 0.885× and 1.101× against stock and 0.758× and 0.943× against bundled Python. Wait after exit totaled 50.40 s for Framepasses and 50.97 s for Slotguard. All seven lost fresh to bundled Python. WSL remained available to other work. These measurements show no broad speedup.

A [separate alternating comparison](../.cache/slotguard/repeat.py) measured foreground process cycles and elapsed time in [168 populated pairs](../.cache/slotguard/repeat.json). The [median paired cycle ratios](../.cache/slotguard/repeat.log) ranged from 0.980× to 1.008×. DeltaBlue used about 2% more cycles, with only six wins in 24 pairs. Its elapsed ratio was 0.992×. Moving more work into typed bodies can increase cost when those bodies frequently call back into Python.

The [bucket workload](../.cache/slotguard/buckets.py) sums lengths of varied list and tuple subclasses, moves items through a queue and consumes the result. It ran 1.53× faster than Framepasses on populated caches, 1.41× faster than stock and 1.45× faster than bundled Python. [Separate entry observations](../.cache/slotguard/observe.log) show 9,000 starts of `capacity` without an exit, replacing 16 start and 16 loop exits. The queue transfer had no entries. Only the length reduction accounts for new coverage. The [exact built-in control](../.cache/slotguard/plain.py) kept its 9,000 successful starts on both releases.

The control's four fresh launches showed an initial 20% time increase. A [follow-up](../.cache/slotguard/controls.py) alternated order over [16 new cache pairs per input](../.cache/slotguard/controls.json) with matching stdout. [Median paired speed ratios](../.cache/slotguard/controls.log) for exact built-ins were 0.990× fresh and 0.985× repeat, with cycle ratios of 1.005× and 0.989×. The original large loss did not repeat. Smaller regressions remain possible. Subclass fresh speed was 0.968×. Subclass repeat speed was 1.503×, with a 1.594× cycle ratio. The candidate won all 16 repeat pairs on both measures.

## Checks

The [portable build](../.cache/slotguard/build.log) and [archive checks](../.cache/slotguard/verified.log) passed with SHA-256 `da9f86d3228afde1f1dc0967c026f543e77cf3adaadb275fb5edbe83502e0160`. The [serial audit](../.cache/slotguard/audit.log) matched 477 outputs, all [168 function records](../.cache/slotguard/parity/work.json) and 114 checks. [Worker residency](../.cache/slotguard/all_apps.json) stayed at 145 of 159. Fourteen applications still needed Python children.

The [independent change cases](../.cache/slotguard/changes.py) include late method replacement, exceptions, queue mutation, changes to data and a subsequent plain run. [All 56 launches](../.cache/slotguard/holdouts.json) through the [comparison driver](../.cache/slotguard/holdouts.py) matched stock. In the plain populated case, the length reduction in `budget` went from 16 attempts and 16 exits to 301 attempts and no exits. Replacing the length operation triggered exits again. The mixed `count_open` still retired on both builds, and `relocate` had no installed entries. Treat those as semantic controls. The [11 focused tests](../.cache/slotguard/targeted3.log) exercise direct installation separately. The [backend and cache selection](../.cache/slotguard/backend.log) passed 100 tests including those 11. The [typed suite](../.cache/slotguard/tier.log) passed all [115 collected tests](../.cache/slotguard/cases.log) in five serial groups.

## Next work

The [object filter](../.cache/slotguard/dispatch.py) retired both entries on both builds. A [follow-up capture](../.cache/slotguard/feedback_cases.log) reproduced the problem on homogeneous list subclasses, homogeneous tuple subclasses and alternating inputs. The [stencil compiler](../src/recompyler/_stencil_compile.py) can supply numeric type hints while planning. The [feedback merger](../src/recompyler/ir/_adaptive.py) uses them at generic bytecodes. Here the original comparison remained generic but the saved hint at offset 36 was `COMPARE_OP_FLOAT`, despite every operand being a token or None.

In the [controlled replay](../.cache/slotguard/replay_variants.py), keep both observed entries and change only that hint to the generic comparison. With the original hint the emitted code lacked the object guard and the dispatcher recorded 32 attempts, zero completions, 32 exits and two retirements. Without it the same 39 calls produced 39 attempts and 39 completions with the same answers. The [dispatcher counts](../.cache/slotguard/replay_variants.log) matter here. A trace of exits from within the emitted body alone was empty in both cases. A [survey](../.cache/slotguard/survey.py) of the [seven earlier snapshots](../.cache/slotguard/survey.log) found no such generic comparison with a synthetic numeric comparison hint. The replay changed no release.

Distinguish inferred numeric types from observed specialization at the producer. Check both comparison and arithmetic hints on rejected plans and unexecuted branches. Preserve legitimate int and float fast paths, test the same source with changing runtime types, and measure the full ordinary process. For standalone work, the two remaining permutation programs still need reusable generator and consumer support.

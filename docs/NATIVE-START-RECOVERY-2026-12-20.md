# Recover checked starts when a wide phase ends

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Rearm archive](../.cache/rearm/final/recompyler-0.2.0-win-amd64.zip) · [Source manifest](../.cache/rearm/source-state.json) · [Latchwidth baseline](NATIVE-INTERMEDIATE-WIDTH-2026-12-20.md)

SHA-256 `bf403ccd291e665cec028a45752476aa11b9c5035c5d138e1414ebcb65c2f8b4`

## Two limits on the same entry

The prior [direct measurement](../.cache/latchwidth/cost.log) put a wide weighted loop on small values at 7.633 ms per 1,000 calls and its narrow start at 0.384 ms. A fresh process could use the narrow start immediately. In one process with 80 wide calls and 160 small calls, the [original regression](../.cache/rearm/before.log) found 16 unsuccessful starts and 240 clean fallback loops. No subsequent start was attempted.

The first experiment let the dispatcher resume the original guarded start. It worked on a single change. [Three changes](../.cache/rearm/focus.log) gave only 144 successful starts. Sharing completion accounting between direct returns and clean post-loop exits [did not fix it](../.cache/rearm/focus2.log). A temporary [continuation trace](../.cache/rearm/debug.log) exposed two successful reactivations followed by immediate exits at offset 2. The previous exits were at offset 98. The generated entry also had a budget of 32 exits without loop progress. Successful direct returns bypassed its reset. By the third small phase the body was declining immediately. The trace instrumentation was removed before packaging.

The [typed planner](../src/recompyler/ir/typed.py) now delegates the budget of a checked narrow start to fork dispatch when lowering offline objects with trained wide loop recovery. This removes the duplicate counter, entry check, progress updates and exit update for that start. Other bodies retain their generated budget. The [runtime](../src/recompyler/ir/_fork_entry_native.c) shares the exact integer width check with the trainer. No new cache field, monitor event or compilation is required.

## Recovery rule

A warm, non-generator start that retires after 16 consecutive misses with another live entry can observe its first fallback loop. It checks at most 64 optimized locals once. If an exact wide integer is present it remembers the first such slot and the loop entry. Future attempts examine just that slot at that same jump. A small exact integer and a successful native loop completion advance the streak. A wrong type, another wide value or a failing attempt at that site breaks it. Without a wide observation the start stays retired.

After 16 consecutive qualifying completions the next invocation can try the original guarded start. Python never repeats the current invocation. Another retirement earns this opportunity only after 16 productive starts since reactivation. The lifetime ratio guard and owner detachment are retained. An unrelated wide local can conceal a change, and a narrow first item can be followed by a wide item. The slot is a scheduling hint. Every original type, ownership and overflow check still runs.

Per-entry retirement reports current state. The aggregate retirement counter counts retirement events, including repeated retirements. Deoptimizations may move from a loop to its start. Compare the total executed work, process cost and side effects as well as the entry mix.

## Reach and controls

The [six arithmetic programs](../.cache/rearm/cancel.py) checked [672 launches](../.cache/rearm/cancel.log) across stock, bundled Python, Latchwidth and Rearm. With a wide seed, a switch after 120 calls followed by 1,430 small and 150 wide calls yielded 8,484 successful starts and 1,716 clean loop entries in Rearm. Latchwidth had zero successful starts and 10,200 clean loop entries. Both completed the same 10,200 calls through these entries. Rearm incurred 96 extra start misses as the final wide phase began.

Five cycles per process each containing 90 wide and 250 small calls yielded 7,020 successful starts across the six cases. With 80 wide calls and 1,620 small calls the total was 9,624. Steady wide and steady small counts were unchanged. A wide value every sixteenth call after the first 80 kept all six starts retired. With a small prefix followed by large values, five programs incurred one extra window of 16 misses each. The sixth never resumed. The [complete observations](../.cache/rearm/cancel.json) include visible counter updates, operator overrides and exceptions.

[392 cross-loop launches](../.cache/rearm/cross.log), [180 changed-input launches](../.cache/rearm/late.log) and [780 additional controls](../.cache/rearm/extra.log) also matched. Three additional reductions recovered 984 successful starts each when given a middle phase of 1,000 small calls. This held after both ordinary and throwing seeds. The simple sum had no typed entry records. The early-return loop had 16 failed starts and no loop attempts on the wide repeat. No gain is claimed for either.

## Fixed populated roots

[Alternating pairs](../.cache/rearm/stable.py) used wide training for both releases. Each input ran in 24 pairs with order reversed and output hashes checked. Ratios are geometric means of program medians of Latchwidth divided by Rearm within each pair. A value above one favors Rearm. Cycles apply to the foreground process. See [summary](../.cache/rearm/stable.log) and [raw pairs](../.cache/rearm/stable.json).

| Group | Input | Time ratio | Wins | Cycle ratio | Wins |
| --- | --- | ---: | ---: | ---: | ---: |
| Primary | wide | 0.990 | 71/144 | 0.996 | 66/144 |
| Primary | small | 0.986 | 65/144 | 0.992 | 62/144 |
| Primary | switch | 1.209 | 137/144 | 1.204 | 139/144 |
| Primary | shrink | 1.219 | 128/144 | 1.247 | 141/144 |
| Primary | waves | 1.151 | 132/144 | 1.156 | 140/144 |
| Primary | flip | 1.006 | 77/144 | 0.993 | 66/144 |
| Primary | noise | 0.986 | 59/144 | 0.989 | 56/144 |
| Primary | latewide | 1.008 | 77/144 | 1.011 | 85/144 |
| Primary | opaque | 1.233 | 137/144 | 1.233 | 144/144 |
| Holdout | switch | 1.132 | 63/72 | 1.132 | 71/72 |
| Holdout | wide | 1.009 | 37/72 | 1.002 | 35/72 |
| Holdout | steady | 1.011 | 42/72 | 0.985 | 30/72 |
| Holdout | rare | 1.001 | 38/72 | 0.998 | 35/72 |

The six primary cases are inverse, fold, weighted, reset, isolated difference and counter. The three holdouts are dot, lag and two separate accumulators. Switch uses a long small interval between wide phases. Shrink stays small after the first 80 calls. Waves repeats five times. Flip alternates every call. Noise interrupts each group of 15 small calls with a wide one. Latewide introduces large operands after the fifth item. Opaque adds operator callbacks and exceptions to shrink. Rare supplies a large list every 90th call and steady uses only small lists.

Weighted improved from 33.51 to 23.09 ms in switch and won all 24 cycle comparisons. Its steady small case measured 0.960 in time and 0.977 in cycles. Primary steady wide and small time ratios were both below one. The holdout steady case improved in time but lost in cycles. The steady cases require separate checks from the switching gains.

## Independent fresh caches

The [process comparison](../.cache/rearm/time.py) started with the switching input itself for eight rounds per case, each with a new cache. Stock, bundled, Latchwidth and Rearm ran in rotating and reversed order. Every sequence was switch, switch, wide, small, switch. Repeat is the mean of the second and last launches within each round. Drain is measured between foreground exit and process tree idle. The [raw observations](../.cache/rearm/timing-inverse.json) include job CPU, process cycles, module layouts and output hashes. Values below are [medians](../.cache/rearm/time.log) in ms.

| Program | Stock fresh | Bundled fresh | Prior fresh | New fresh | Prior drain | New drain | Stock repeat | Bundled repeat | Prior repeat | New repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| inverse | 31.06 | 29.19 | 38.54 | 39.04 | 493.01 | 496.64 | 28.75 | 28.44 | 29.83 | 28.92 |
| fold | 25.21 | 23.39 | 40.00 | 36.24 | 403.03 | 406.56 | 24.54 | 24.39 | 24.17 | 21.58 |
| weighted | 38.15 | 38.42 | 38.56 | 40.08 | 580.58 | 580.11 | 40.54 | 38.11 | 37.80 | 43.25 |
| reset | 27.48 | 28.21 | 34.57 | 32.91 | 442.71 | 418.67 | 28.63 | 27.71 | 26.22 | 22.96 |
| isolated | 33.63 | 33.33 | 48.40 | 44.14 | 514.01 | 510.26 | 35.09 | 35.65 | 33.91 | 28.60 |
| counter | 41.47 | 38.65 | 58.68 | 56.12 | 647.47 | 659.09 | 39.77 | 38.01 | 32.29 | 31.70 |

Against Latchwidth the geometric means of median paired ratios were 1.003 for fresh foreground time, 1.079 for switching repeats, 1.108 for repeat cycles, 1.007 for wide and 1.003 for small. Rearm won 24 of 48 fresh pairs, 31 of 48 repeat pairs and 42 of 48 repeat cycle comparisons. Post-exit wait measured 1.014, launch through drain 1.017 and total job CPU 0.997. The separate WSL workload remained available throughout.

Using ratios of process medians, the geometric means were 0.792 fresh and 1.126 repeat vs stock, 0.769 and 1.100 vs bundled Python and 1.040 and 1.057 vs Latchwidth. Weighted lost six of eight switching repeat pairs at 0.908 in elapsed time and won five at 1.049 in cycles. Both releases kept only the second loop entry for inverse and weighted in every mixed-training round. Their fixed wide roots had both entries.

## Application and release checks

All [66 entry records](../.cache/rearm/entries.log) matched across [seven ordinary applications](../.cache/rearm/rearm-capture.log), with 151,206 attempts, 805 deoptimizations and 36 retirements. [Cached modules](../.cache/rearm/reach.log) fell from 1,274,636 to 1,272,621 bytes. [24 alternating pairs per application](../.cache/rearm/repeat.log) measured 1.005 in time and 1.003 in cycles, winning 93 and 87 of 168 pairs respectively. Meteor measured 0.979 in time and 0.999 in cycles. No broad application gain is established.

The [build](../.cache/rearm/build.log) passed isolated smoke checks. The [archive comparison](../.cache/rearm/source_check.log) matched 288 packaged source files against extraction and the checkout. The package includes separate edits to the standalone planner, class and immediate operations, protocol handling, stencil compiler, frame transitions and liveness. No worker change is attributed to the typed tier. The [serial audit](../.cache/rearm/audit.log) against Latchwidth and the parity-1215 fixtures matched 477 outputs, retained 151 of 159 worker residents with no route changes, and matched 168 function records with all 114 checks passed. All [37 separate opcode cases](../.cache/rearm/opcodes.json) retained worker reuse over four rounds with three steady requests.

[47 selected CLI tests](../.cache/rearm/cli.log) passed, including exact entry counts, side effects, an interrupted streak and a misleading small prefix. The [140 checks with the packaged launcher enabled](../.cache/rearm/portable.log) also passed, including [IR budget assertions](../tests/test_typed_wide_feedback.py) for explicit compilation and offline objects with and without a recovery loop.

## Further diagnosis

The [14-program probe](../.cache/rearm/pilot.py) checked all 84 candidate outputs against stock. [Detailed observations](../.cache/rearm/pilot.log) show that sum, subtraction and squares already register 1,400 first-tier hits each. All three use a restored layout. They have no typed training record. The early-return case never takes a backward jump on wide data. Quotient, remainder, rolling average and modular accumulation each retired both entries after 32 misses total. [Profile replay](../.cache/rearm/why.log) found a wide accumulator for three of those four. Remainder has small outputs and wide inputs. The planner selects signed machine integers for floor division and integer remainder even when input width evidence is available.

An experiment with these operators must preserve operand order, negative rounding, zero division, subclasses, exceptions and the callback boundary. The local fork's Objects/longobject.c can delegate very large division to Python. Confirm the guarded path or resume before the operation. Compare fresh, populated and changing inputs. No worker gain for pidigits or decimal arithmetic is implied.

## Short loops, profile sensitivity and decision

All [167 compiler cases](../.cache/rearm/nodes.txt) passed in [17 serial groups](../.cache/rearm/batches.log), including the typed tier, native cache, wide feedback and attribute checks. Counts overlap with the earlier 140. The WSL project remained available and memory pressure varied.

The [50,000-call check](../.cache/rearm/scale.py) used nine elements per call in three programs and 24 alternating pairs per input. Each program trained on wide data. Switching used 12,500 wide and 37,500 small calls. [Results](../.cache/rearm/scale.log) were 1.276 in time and 1.272 in cycles on switches, winning 70 of 72 pairs in time and all 72 in cycles. Small inputs measured 1.038 and 1.026. Sustained wide input measured 0.981 and 0.979, with just 28 and 25 wins. There is a measurable cost for short loops on continuously wide inputs. Investigate reducing observation overhead without admitting retries on intermittent small values.

A [same-executable comparison](../.cache/rearm/seed.py) trained separate roots with either switching or wide data. With the wide seed, inverse and weighted improved on switching input by 1.267× and 1.373× across [16 alternating pairs](../.cache/rearm/seed.log) each. On small input the ratios were 1.247 and 1.635. They were 1.001 and 1.015 on steady wide data. The mixed profile completed all 1,700 calls at the wide start. Both [feedback records](../.cache/rearm/seedwhy.log) contained width bit 8. Mixed training kept only the final jump, despite the earlier width observation. The wide profiles also included the first jump. Reset has two jumps into the same header and did not exhibit this penalty.

[Offline replay](../.cache/rearm/proof.py) kept all mixed observations and hints fixed and substituted only the additional jump recorded in the wide run. It installed the resulting images separately for small and wide inputs. In [six alternating pairs after warmup](../.cache/rearm/proof.log), median times for 1,700 small calls fell from 8.167 to 0.687 ms for inverse and 12.099 to 1.020 ms for weighted. Wide calls measured 13.349 to 13.259 ms and 24.926 to 22.877 ms, including 16 start misses in each modified run. Reset measured 0.539 to 0.589 ms small and 6.572 to 7.013 ms wide. This experiment used evidence from a different run to isolate a cause. The release uses only observations from its own training.

Use Rearm as the next verified local comparison. The first follow-up is to preserve actual earlier jump observations for width-bearing calls that already qualify for training after a mixed first-tier run. The current [trainer](../src/recompyler/_run_training.py) requires misses to dominate at exit before including additional width edges. Preserve checks for modeled jumps, layouts already covering the work, no jump before an early return and profitable loop headers. Compare distinct headers and same-header jumps. Keep the steady wide and late overflow controls. No Git commit was made.

Concurrent edits after the compiler tests changed `tools/_native_run.py`, `tools/native_run.h`, `_native_bindings.py`, `_stencil_compile.py`, `_stencil_dependencies.py`, `_stencil_ops.py` and `ir/_typed_stencil_maps.h`. Use the archived Rearm build for comparisons. Rebuild the checkout adapter before the next source tests.

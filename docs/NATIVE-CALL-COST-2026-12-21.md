# Scope81 · When Python calls erase the benefit of compiling a function

December 21, 2026. The [portable Windows x64 release](../.cache/scope81/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `bee2756d1ae56d38d36041f8b7b5b75f07aa87d7c706cff4cb77e7dd3dc83e49`. Compare with [Pay80](NATIVE-TRAINING-VALUE-2026-12-21.md). This change affects the automatic compiler used by ordinary launches.

## Why count work before a call separately?

Each of the five wrappers in the [long caller](../.cache/chain74/long.py) completed 19,095 native attempts without an interpreter exit. Their combined size in the installed cache was 88,946 bytes. [Nine rotating repeats](../.cache/scope81/subsets.log) with different entries enabled showed that each wrapper slowed down the process. Statistics were collected separately to verify that the intended entries ran. Every output matched stock.

| Entries enabled in Pay80 | Median foreground ms |
| --- | ---: |
| Bypass the compiled module | 25.06 |
| No entries | 25.58 |
| Leaves only | 25.67 |
| Any single wrapper | 26.69–27.03 |
| All except one wrapper | 32.05–32.84 |
| All wrappers, no leaves | 34.76 |
| All entries | 34.74 |

The arithmetic graph behaved differently. Enabling the full module reduced the median from 23.88 to 13.62 ms. Enabling just its root took 13.64 ms. [Separate programs](../.cache/scope81/sweep.log) also exposed a risk in counting all assignments equally. Disabling a function that does its arithmetic after a callback raised the median from 21.63 to 24.37 ms. Disabling one with an optional callback raised it from 21.11 to 23.31 ms. Conversely, enabling three versions of a function that prepares locals before choosing a callback raised their medians by 1.00–1.90 ms.

## Selection rule

[Chain74](NATIVE-ENTRY-PATHS-2026-12-21.md) counted each operation on the longest path. In the long caller, one arm executes 49 operations, clearing the existing 48-operation threshold. A callback can observe previously written locals, so writing them does not necessarily save any work. The [typed compiler](../src/recompyler/ir/typed.py) now gives no credit to pure local writes before the first generic Python call. Fused stores with a load and all work after the call retain the old weights. This estimates cost. It does not remove writes, prove a local dead or change how callbacks see the frame.

Each block now receives two maximum lengths, one for paths that still have no call and one for paths that have called Python. The first call merges the two groups. This preserves an already profitable arm even if a longer call-free prefix enters the same block. A single block uses the same rule. A call-free return, a path meeting the floor, a handler, an incomplete region or unsupported control flow still prevents this proof. Loops, explicit compilation, diagnostic entries and the earlier raw size filter are unchanged. [New tests](../tests/test_ir_sync_cost.py) include 300 generated graphs checked against exhaustive enumeration.

## Cost and simultaneous correctness checks

[Training replays](../.cache/scope81/replay.py) on nine saved snapshots isolated compiler work. The [Pay80 run](../.cache/scope81/parent.log) and [staged run](../.cache/scope81/stage-replay.log) agree on the emitted sizes and structural measurements of the other 64 attempts, including retries. The five wrappers disappeared. On this input, emission took 677 → 126 ms, the generated object total fell from 137,760 to 20,048 bytes and the installed module on a separate process run shrank from 104,671 to 14,755 bytes. These are three different measurements. The original Widgets replay still did not publish a module.

[Ten additional programs](../.cache/scope81/hold.log) used four alternating orders per program, a new private cache for each build, then four repeats. Each run matched stock output. The cases were also used to choose the rule. They measure the effect on the intended family and cannot estimate prevalence in other applications.

| Total ms across 40 sequences | First foreground | Repeat foreground | All drain | Combined |
| --- | ---: | ---: | ---: | ---: |
| Pay80 | 1,245 | 4,382 | 14,451 | 20,078 |
| Scope81 | 1,240 | 4,224 | 10,999 | 16,462 |

Seven variations lost one entry each. Six of those had faster repeat medians. One linear function took 27.31 ms against 27.24 ms. The optional call, work after a call and longer arithmetic case retained their entries. The long arithmetic variation still costs more when compiled in the isolation study and the two releases measured 28.46 and 30.68 ms on repeats. The existing cutoff leaves some expensive functions eligible.

[Callback controls](../.cache/scope81/observe.log) changed inputs after training and compared stock, bundled Python and both releases. Twenty-four observations included frame edits, attempted deletion, exceptions and tracing. Stock raises ValueError on deletion through the frame proxy. The harness was corrected to compare that outcome. [Six mixed callers and lifetime checks](../.cache/scope81/check.log) retained 24,000 completions per mixed caller and matched stock in eleven lifetime cases, including finalizers and failed additions. [Aliasing](../.cache/scope81/variants.log) and [mutation and late promotion](../.cache/scope81/semantics.log) checks also passed.

## Ordinary end-to-end results

[Sixteen programs](../.cache/scope81/times.json) ran once from an empty cache, then eight times with changed arguments in rotating order. Each launch waited for the process tree before the next one. The first foreground is separate from work that continued after exit. Statistics were off for timed runs.

| Total ms | First foreground | Eight repeats | All drain | Combined |
| --- | ---: | ---: | ---: | ---: |
| Stock | 624 | 4,947 | 5 | 5,576 |
| Bundled | 599 | 4,652 | 5 | 5,255 |
| Pay80 | 669 | 4,618 | 10,538 | 15,826 |
| Scope81 | 670 | 4,489 | 9,898 | 15,057 |

The long caller's first foreground, first drain and median repeat went from 36.71, 890 and 39.50 ms to 35.86, 341 and 28.74 ms. The arithmetic graph retained all five starts. Its repeat median moved from 14.53 to 14.18 ms. The optional caller rose from 28.14 to 28.28 ms and the simulation rose from 66.75 to 69.08 ms. Small changes outside the modified functions need independent confirmation.

[Post-integration comparison](../.cache/scope81/report.log) used eleven programs, four alternating orders, separate fresh caches, a changed argument and three repeats. All 44 pairs matched expected output. Their total including drain fell from 44.330 to 41.979 s (5.30%). First foreground totaled 1.864 → 1.851 s, repeat foreground 5.086 → 4.932 s and all drain 37.380 → 35.196 s. The long caller saved 585–642 ms in each pair. [Its median first launch](../.cache/scope81/paired.log) rose from 34.97 to 36.04 ms, drain fell from 928.79 to 362.56 ms and repeat fell from 40.15 to 27.28 ms. Its median total fell from 1,085 to 483 ms. The shorter caller rose from 479 to 497 ms. The other ten programs combined, excluding only the long caller, took 39.979 → 40.064 s (+0.21%). There is no evidence here of a speedup across unrelated code. Retain the change for the independently reproduced savings in functions with mandatory callbacks.

## Native execution and the meaning of 159

[All 159 pinned sources](../.cache/scope81/routes.json) matched the recorded source and output digests on fresh and cached explicit runs. Each first launch used the complete release with a fresh cache and reported `native-cold`. Each repeat reported `native-run` using a copy of the launcher alone in a private directory. Python remains necessary for fresh planning and the fallback route. The [worker](../tools/native_engine.h) counts a child on a plan miss even when that process subsequently completes an application natively. The next request executes the plan in the worker. Later requests can reuse the loaded image. The worker reruns the program on each request.

[Fresh and repeat process timings](../.cache/scope81/portfolio.log) were collected separately after integration. One pair per program and implementation used a private cache and rotating order. Statistics were off. All 1,272 outputs matched. Totals below are seconds across 159 programs. Small differences in a single pass can be noise.

| Implementation | Fresh | Repeat | Drain | Combined |
| --- | ---: | ---: | ---: | ---: |
| Stock | 12.389 | 12.090 | 0.011 | 24.489 |
| Bundled | 12.504 | 12.323 | 0.011 | 24.838 |
| Pay80 explicit native | 4.534 | 1.302 | 0.010 | 5.845 |
| Scope81 explicit native | 4.509 | 1.313 | 0.011 | 5.833 |

Scope81 beat stock on 152 fresh and 159 repeat launches. The ratios of summed foreground times were 2.75× and 9.21×. The fresh losses were DeltaBlue, ref_sparse, barnes_hut, escaping_windows, ref_fallback, 10_ray_oop and variant_windowlen_named. The largest was DeltaBlue at 25.3 ms. [Four rotating orders](../.cache/scope81/explicit.log) also put DeltaBlue at 53.66 ms fresh against stock’s 28.00 ms. Its repeats took 7.39 vs 26.55 ms. These are explicit native results. The [previous broader comparison](NATIVE-START-ADMISSION-2026-12-21.md) includes Callguard. This change made no measurable improvement to explicit execution over Pay80.

The [serial audit](../.cache/scope81/audit.log) verified 477 outputs, all 159 application histories, 168 previous function records and 114 checks. [All 37 opcode cases](../.cache/scope81/opcodes.json) kept reuse. [Plan decisions and payload digests](../.cache/scope81/payloads.json) matched Pay80. [280 additional programs](../.cache/scope81/positive.log) and [six dependency controls](../.cache/scope81/shadow.log) passed. Each source tree passed 112 backend, 85 selected typed, 84 admission, 31 training and 1,372 launcher tests. The [historical group](../.cache/scope81/historical.log) still has the same eleven failures as Pay80. These concern cold recovery, monitoring, mixed results, loop lifetimes, literal layout and exception handling. This release does not have a clean full-suite result.

## Next decision

Measure the cost of compiling loop starts and loop backedges separately. The [Pay80 replay](../.cache/scope81/parent/cost.json) spent 243 and 240 ms emitting two entries for Meteor’s search. In the [ordinary process sample](../.cache/scope81/times.json), its start retired after 16 exits in 16 attempts and its loop entry after 40 exits in 64 attempts. Check whether shared training evidence can predict this before emission. Include independent loops that only become profitable on later inputs and cases where a useful entry prevents a second entry from ever being reached. Reject a blanket rule based on unused entries. Compare with the existing foreground layout alone, accounting for the full cost of promotion and repeat execution.

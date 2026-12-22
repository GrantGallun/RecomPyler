# Reducing LLVM work for repeated frame reloads

December 20, 2026 · Windows x64 · CPython 3.14 PGO

[Framepasses](../.cache/framepasses/final/recompyler-0.2.0-win-amd64.zip) reduced cumulative post-exit wait from 61.27 to 48.94 seconds across 28 fresh ordinary launches, **20.1% less** than [Countguard](NATIVE-PRIVATE-COUNTS-2026-12-20.md). Foreground speed was close to unchanged. The sample deliberately covers seven applications with high background compilation costs.

## Where the interpreter regained control

An [instrumented copy](../.cache/exittrace/src/recompyler/ir/_fork_entry_native.c) recorded the actual continuation and operand depth at each side exit counted as a deoptimization. It was built separately with the same compiler sources as Countguard. The [capture](../.cache/exittrace/capture.log) used the same four independent applications and three pinned programs as [the earlier frame study](NATIVE-CALLBACK-FRAME-2026-12-20.md). The [disassembly join](../.cache/exittrace/join.py) reproduced the earlier entry counts. Group by emitted loop header before drawing conclusions. For example, jumps 72 and 120 in one method share a lowering. One site can retire without a completion while another has many completions.

Among 16 bodies with attempts and no completions, [all 272 exits at 17 dispatch sites](../.cache/exittrace/group.log) resumed at a bytecode offset different from the first operation after entry. The 22 distinct continuations included 74 calls, 62 iterator constructions, 48 binary operations, 48 comparisons, 22 attribute loads and 18 stores counted by frequency. Sixty calls were length checks on list subclasses. One loop entered at offset 382 and exited at offset 158 in an enclosing loop. The offset alone cannot measure useful work or prove zero progress. The seventeenth body from the earlier study never ran.

An [isolated comparison experiment](../.cache/exittrace/cmp.log) allowed object comparisons to use the synchronized Python operation when the live stack permitted it. On meteor the diagnostic showed 60,887 completions and 6,426 deoptimizations, up from 132 and 113. [The trace](../.cache/heatmap/testcmp/meteor/repeat.log) shows many exits moved from comparison at 60 to iterator setup at 94. Per-exit logging changes the timing. No gain is claimed. The release retains the existing comparison policy, entry selection, retirement and late promotion.

## Shared optimization

The [typed lowerer](../src/recompyler/ir/typed.py) selects the shorter sequence only for offline training at the default level when at least two reload sites use the same private helper. A second call sets the helper's existing no-inline attribute. Single-use reloads, wide frames without the helper, direct JIT compilation and ordinary arithmetic kernels keep their existing pipelines. The [common LLVM backend](../src/recompyler/ir/lower_llvm.py) includes the pipeline choice in the object reuse key. Machine code generation remains at level 3.

The [shared pass manager](../src/recompyler/ir/llvm_semantics.py) verifies the input, adds the same API and strict floating-point attributes, and verifies the optimized result. Without a constrained intrinsic declaration it can skip printing every definition to find constrained calls. The shorter sequence simplifies branches, promotes stack slots, combines instructions, simplifies the graph again, removes dead stores and repeats local cleanup before eliminating dead globals. No fast math flags are added.

The [backend replay](../.cache/exittrace/pipelines.py) used the same local feedback snapshots each time. One experimental sequence containing NewGVN hit an [LLVM assertion](../.cache/exittrace/simple1.log) and was discarded. The remaining trials emitted 63 bodies in 65 attempts. [The comparison](../.cache/framepasses/compare.log) reports rounded totals for entry emission including LLVM. Object sizes are aggregate bytes before packaging.

| Trial | Emission ms | LLVM optimization ms | Object emission ms | Bytes |
| --- | ---: | ---: | ---: | ---: |
| Prior full level 3 | 13,637 | 4,984 | 5,407 | 1,495,536 |
| Full level 1 | 11,806 | 3,549 | 5,026 | 1,477,680 |
| Short sequence everywhere, target 1 | 9,414 | 1,197 | 5,004 | 1,587,048 |
| Short sequence everywhere, target 0 | 5,559 | 1,155 | 1,262 | 2,999,304 |
| Short sequence everywhere, target 3 | 9,720 | 1,170 | 5,358 | 1,604,272 |
| Framepasses, target 3 | 10,181 | 1,734 | 5,275 | 1,568,856 |

The [integrated replay](../.cache/framepasses/integrated/cost.json) used the shorter sequence 25 times and retained the same successful entries and input IR sizes. Cumulative entry emission fell 25.3% with a 4.9% object size increase. The target-0 experiment nearly doubled object size. Further reductions in code generation cost need separate execution measurements.

## Process comparisons

The [ordinary driver](../.cache/framepasses/matrix.py) ran four rounds with rotated and reversed order. Each release had its own fresh cache and three subsequent launches. Stock and bundled Python each ran three times per round. Statistics were disabled. The Windows process tree drained before the next job. All [392 launches](../.cache/framepasses/matrix.json) matched stdout, exit status, stderr and file state. The [summary](../.cache/framepasses/summary.log) reports median foreground milliseconds and cumulative post-exit seconds over four fresh launches. Prior means Countguard.

| Program | Stock | Bundled | Prior fresh | New fresh | Prior repeat | New repeat | Prior wait | New wait |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| tree | 127.14 | 113.46 | 126.99 | 127.43 | 121.92 | 122.89 | 7.17 | 6.18 |
| psro | 65.85 | 50.18 | 59.09 | 60.60 | 51.88 | 51.18 | 2.51 | 2.38 |
| _cpp_embed_headers | 46.86 | 40.74 | 54.06 | 54.17 | 45.86 | 43.80 | 4.20 | 3.09 |
| yaml | 47.57 | 35.63 | 43.80 | 44.50 | 35.92 | 37.47 | 3.20 | 2.43 |
| deltablue | 30.64 | 28.45 | 45.99 | 45.98 | 27.06 | 25.90 | 20.27 | 15.65 |
| barnes_hut | 37.58 | 35.79 | 49.24 | 48.97 | 38.76 | 37.20 | 15.73 | 12.71 |
| meteor | 84.60 | 84.04 | 101.08 | 95.20 | 88.54 | 86.80 | 8.19 | 6.51 |

The foreground geometric mean speedups were 1.003× fresh and 1.017× repeat against Countguard, 0.894× and 1.112× against stock, and 0.781× and 0.972× against bundled Python. The candidate lost all seven fresh comparisons to bundled Python. Each of the seven reduced wait after exit. The [separate repeat experiment](../.cache/framepasses/repeat.py) alternated release order for [168 pairs](../.cache/framepasses/repeat.json). Median [paired cycle ratios](../.cache/framepasses/repeat.log) ranged from 0.988× to 1.010×. Individual regressions of that order remain possible. WSL was available for other work throughout. These results do not establish a general foreground speedup.

## Verification

[Build and smoke tests](../.cache/framepasses/build.log) and [archive validation](../.cache/framepasses/verified.log) passed. SHA-256 `54e365b17d8f7e5c19091efc3705b9485868d2534b7b4fb4e1b88056b16e7f8d`. The [serial audit](../.cache/framepasses/audit.log) matched 477 outputs, all [168 function records](../.cache/framepasses/parity/work.json) and all 114 checks. [Worker residency](../.cache/framepasses/all_apps.json) stayed at 145 of 159. The [ordinary entry comparison](../.cache/framepasses/entries.log) independently matched all 66 entry records across seven applications, with 146,670 attempts, 860 deoptimizations and 42 retirements on each build.

The [independent programs](../.cache/framepasses/holdouts.py) checked changed locals, signed zero, wide integers, text replacement, deletion, exceptions and recovery. All [72 launches](../.cache/framepasses/holdouts.log) matched stock, bundled Python and both releases. The straight-line variant entered native code 120 times per prepared run with the same counters on both builds. The loop variant showed no entries for that function and serves as a fallback control. The [offline training regression](../tests/test_typed_native_cache.py) records pipeline selection, installs the emitted code, and checks changes through live frame access. The [LLVM test](../tests/test_ir_llvm_semantics.py) checks slot promotion, strict arithmetic and preservation of both observer calls in each pipeline. [89 backend and cache tests](../.cache/framepasses/backend.log) passed. The [typed suite](../.cache/framepasses/tier.log) passed all [115 selected tests](../.cache/framepasses/cases.log) in five serial groups.

## Next work

Look at the inherited list operations behind the 60 length exits and 30 iterator constructions in deltablue. Test an independent subclass with inherited, overridden and subsequently replaced special methods. Only use raw state after confirming the actual operation, storage, ownership, callback and finalizer behavior. Compare the full path, including any subsequent pop or append operation. A shifted exit is not evidence of a faster program.

For further reduction in background work, measure target-level code generation separately on the same 25 entries and keep the warm cycle controls. Fourteen programs still use Python children. The two permutation drivers share a generator, checked rotation and cardinality reductions.

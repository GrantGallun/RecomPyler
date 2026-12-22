# Frame76 · Emit list restoration only for functions that can use it

December 21, 2026 · Windows x64 · [Frame75 reference](NATIVE-IR-GRAPH-REUSE-2026-12-21.md)

## Selection and mechanism

The compiler can temporarily keep the numeric contents of a Python list in a native buffer. It must put them back before another Python operation can observe the list. The existing lowerer emitted a buffer and calls to a private wrapper in every body, then filled in the wrapper after discovering whether the body could ever use a buffer. The reduced LLVM pass sequence for shared frame operations left 1,403 calls to an empty function in 23 bodies. All 23 also kept an unused buffer allocation.

An [earlier trial](../.cache/frame76/candidate.log) shared the conversion from Python object to stack word. LLVM input shrank, but DeltaBlue's machine-code objects grew from 415,448 to 439,840 bytes with no corresponding reduction in code generation time. That trial stayed isolated. The final candidate uses the existing reference operations and stack-word conversion unchanged.

[Typed emission](../src/recompyler/ir/typed.py) now creates the buffer in the function entry block on the first emitted operation that can adopt a list. Sites that precede this discovery save their block and previous instruction. At finalization the compiler inserts a direct restoration call at each saved position, including the start of an empty block. A loop may reach an early site after a later store. Sites emitted after discovery call the same helper directly. The buffer starts with zero lists and zero occupied words. No adoption anywhere in the emitted body means no allocation, helper or calls. The compiler uses the same logic for live and offline emission. No policy changes were made to entry selection, LLVM pass levels, the object store or retirement.

[New tests](../tests/test_ir_frame_sharing.py) verify instruction order before and after a backedge, initial counts, the absence of speculative storage, and live integer and floating-point list behavior. Aliases must still refer to the original list. A short input must raise after the successful preceding writes, with the list left in a state that permits resizing.

## Emission evidence

[Frame75 replay](../.cache/frame76/shapes/cost.json) and [Frame76 replay](../.cache/frame76r/corrected/cost.json) used the same nine feedback snapshots. The [comparison](../.cache/frame76r/proof.log) checks the function, entry, stack shapes and adoption decisions across 72 attempts, of which 61 emitted object bytes. A separate replay counted direct restoration calls including LLVM's fast calling convention.

| Measure | Frame75 | Frame76 |
| --- | ---: | ---: |
| Optimized calls to empty restore wrapper | 1,403 | 0 |
| Bodies retaining a list buffer | 24 | 1 |
| Object bytes, 23 shared-frame bodies | 831,344 | 782,168 |
| Object bytes, other 38 bodies | 342,840 | 342,840 |
| Object bytes, all 61 bodies | 1,174,184 | 1,125,008 |
| Machine code generation, ms | 3,288 | 3,201 |
| Total emission, ms | 6,511 | 6,393 |

The affected bodies shrank 5.9% and the full sample shrank 4.2%. The single remaining buffer belongs to the list update in the three-arm callback control. Its [optimized body](../.cache/frame76r/corrected/body.ll) has seven direct restoration calls. Replay time is diagnostic and includes instrumentation.

## Ordinary launch and memory

[Sixteen programs](../.cache/frame76r/times.json) ran once fresh and eight times with a populated cache in rotating order. The same output hashes and 88 instrumented entry records matched, including attempts, deoptimizations and retirement. The [separate method and loop checks](../.cache/frame76r/semantics.py) exercised mutation before exceptions and zero trips followed by 90,000. Foreground times below are the fresh observation / repeat median in ms.

| Input | Stock | Bundled | Frame75 | Frame76 |
| --- | ---: | ---: | ---: | ---: |
| Simulation | 63.34 / 61.07 | 64.70 / 62.12 | 71.16 / 62.98 | 72.30 / 64.13 |
| Seven iterations | 16.98 / 14.68 | 16.08 / 12.85 | 21.92 / 14.28 | 21.20 / 14.26 |
| DeltaBlue | 27.52 / 26.00 | 27.41 / 25.03 | 42.70 / 25.32 | 42.47 / 24.89 |
| Barnes–Hut | 35.98 / 34.46 | 36.90 / 33.06 | 45.20 / 34.88 | 45.20 / 34.91 |
| FFT | 67.69 / 66.54 | 67.28 / 64.78 | 37.81 / 28.00 | 38.50 / 27.63 |
| Meteor | 82.88 / 79.48 | 81.35 / 78.53 | 92.98 / 81.57 | 93.24 / 81.43 |
| Longer alternative | 27.85 / 25.66 | 27.86 / 24.52 | 33.13 / 35.56 | 33.96 / 35.28 |

[Isolated compilation samples](../.cache/frame76r/memory.json) used two orders per input. Mean DeltaBlue time fell from 2,267 to 2,222 ms and peak working set rose from 136.94 to 138.52 MiB. Barnes–Hut fell from 1,793 to 1,760 ms and from 136.84 to 132.47 MiB. There is no consistent compiler memory reduction.

## Integrated timing

[Four alternating pairs per input](../.cache/frame76r/post.json), with new caches and three further launches before the statistics probe. Every launch waited for descendants. Foreground medians below separate the time to user-visible completion from the additional wait for background work. The total is the median of all four launches with their drains, excluding the statistics probe. All values are ms, Frame75 → Frame76. The final column counts pairs with shorter initial drain.

| Program | Fresh foreground | Fresh drain | Repeat foreground | Total | Drain wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| Seven iterations | 21.12 → 21.24 | 275 → 275 | 15.46 → 15.43 | 342 → 344 | 3/4 |
| Simulation | 70.70 → 72.79 | 374 → 374 | 64.66 → 67.22 | 641 → 648 | 1/4 |
| Four callers | 34.39 → 34.07 | 351 → 352 | 28.07 → 28.36 | 473 → 474 | 0/4 |
| Longer alternative | 33.38 → 33.22 | 907 → 896 | 37.67 → 37.20 | 1,057 → 1,045 | 3/4 |
| Two callers, same callee | 33.67 → 33.46 | 494 → 506 | 14.94 → 15.35 | 576 → 587 | 1/4 |
| Code replacement | 23.68 → 25.06 | 423 → 423 | 17.06 → 17.43 | 501 → 502 | 1/4 |
| DeltaBlue | 43.24 → 43.03 | 2,563 → 2,535 | 26.57 → 26.29 | 2,688 → 2,661 | 4/4 |
| Barnes–Hut | 45.37 → 47.33 | 2,051 → 2,002 | 38.46 → 36.53 | 2,216 → 2,161 | 4/4 |
| FFT | 36.99 → 37.58 | 896 → 880 | 29.68 → 28.34 | 1,025 → 1,008 | 4/4 |
| Meteor | 96.23 → 97.82 | 1,242 → 1,264 | 86.77 → 84.30 | 1,601 → 1,614 | 0/4 |
| Seven then 13,000 | 21.50 → 21.36 | 258 → 258 | 37.49 → 38.13 | 395 → 393 | 3/4 |

[Totals across 44 pairs](../.cache/frame76r/results.log) changed from 46.090 to 45.775 seconds including background work, down 0.68%. Fresh foreground rose from 1,851 to 1,884 ms. Initial drain fell from 39,379 to 39,051 ms. The 132 populated launches fell from 4,855 to 4,835 ms. The reduction in generated code is more consistent than any foreground effect. Meteor lost all four drain comparisons.

[Explicit native checks](../.cache/frame76r/explicit.log) used a different route. DeltaBlue moved from 54.22 / 7.49 to 54.60 / 7.70 ms fresh / repeat. Meteor moved from 45.02 / 17.04 to 45.51 / 16.87. Worker calls still used a planning child, then native execution, then resident reuse. No explicit native improvement is claimed.

The simulation lost 8 of 12 initial repeat comparisons. Median foreground cycles rose from 294.35 to 298.73 million. [Twelve additional alternating pairs](../.cache/frame76r/repeat.json) on existing populated caches gave 64.63 → 65.70 ms and 291.97 → 298.41 million cycles, with four wins. The [three replayed objects](../.cache/frame76r/diffelf.log) differed only in string and symbol tables. Code and relocation sections were identical. The slowdown remains unexplained. Recheck process variance separately from compiler emission and preserve this negative result.

## Release verification

[Frame76 archive](../.cache/frame76r/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `1874b519e2eb50f6d2d46311cb8d11141e387c6f0bc5023e0e9aaf135ddb3d49`. Use `.cache/frame76r` for the release. The earlier `.cache/frame76` contains the discarded object-to-stack experiment and baseline diagnostics. [Patch](../.cache/frame76r/frame.patch) SHA-256 `d1bfac43664d2b36fdee6cc9793b81cc9cbf271ca21dd0e48edecfaf634dc344`. The shared change contains the typed emitter, one test file and the regenerated adapters and stamp. Backups are in `previous.zip` and `previous-adapter.zip` alongside the patch.

- The [serial audit](../.cache/frame76r/audit.log) matched all 477 outputs and 168 function records. All 159 histories retained worker reuse. All 114 checks passed. [37 opcode cases](../.cache/frame76r/opcodes.json) retained reuse. The [archive check](../.cache/frame76r/verify.log) matched 2,305 files. The [member comparison](../.cache/frame76r/members.log) found no changes in packaged Python sources outside the typed emitter.
- [Offline planning](../.cache/frame76r/payloads.json) matched all 159 outcomes including declines. [280 independent programs](../.cache/frame76r/positive.log) matched stock on fresh and isolated repeat launches. Six dependency controls, an independent permutation oracle and two inverted assertion checks passed.
- [Eight alias variants](../.cache/frame76r/variants.py) checked reference counts, release order, exceptions and entry records. [Eight numeric list programs](../.cache/frame76r/lists_live.py) included lengths 3, 7, 15 and 33, aliasing, a shorter operand and a tuple in a later process. Each program ran five times per implementation with matching output. In a separate probe of the short input, both releases registered 201 attempts and one deoptimization per start.
- Both trees passed [1,372 launcher](../.cache/frame76r/shared.log), [103 backend](../.cache/frame76r/shared-backend.log), [32 admission](../.cache/frame76r/shared-admission.log) and [79 selected typed tests](../.cache/frame76r/shared-lists.log). The [historical rerun](../.cache/frame76r/historical.log) had 27 passes and the same 11 failure IDs as Frame75. All 316 inputs, test source, regenerated files and compiler stamp matched after integration.

## Next investigation

Measure the cost of crossing into Python from ordinary compiled callers against the same input on the explicit native route. The simulation still takes about 65 ms on the ordinary path and 7 ms with explicit native execution. Determine which reusable planning facts could safely connect the two routes. Preserve Python fallback, local imports, mutable bindings, source changes, stdout order and whole-process comparisons. The first worker request still uses a planning child.

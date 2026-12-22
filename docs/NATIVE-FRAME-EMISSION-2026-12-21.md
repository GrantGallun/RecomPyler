# Sharing reference operations in trained frames

December 21, 2026 · Windows x64 · Frame69 from [Classes67](NATIVE-CLASS-STATE-2026-12-21.md)

## What changed

The [DeltaBlue trace](../.cache/frame69/hosted0/deltablue/trace1) from Classes67 reported 22,904 hits, 460 deoptimizations and 21 retirements. The [first ordinary process](../.cache/frame69/observe.log) spent 44 ms in the foreground and another 3,135 ms waiting for descendants. A retired entry may still have performed useful work. Trimming the training set using the retirement count alone could discard that work or prevent promotion on a later input.

The [typed emitter](../src/recompyler/ir/typed.py) now uses the existing private frame helper mechanism for reference operations in offline trained function bodies at the default optimization level. Increments and decrements retain the same signed reference count checks, update width, zero test and deallocation call. The calls stay at the point where ownership changes. A second use marks the local helper as ineligible for inlining. LLVM remains free to inline a single use. Code already in a helper, untrained objects, nondefault levels and live compilation keep inline operations. The lowerer keys offline object reuse on the IR source. No changes to the launcher, training threshold, retirement, late promotion, numeric policy or Python dependencies.

## Compilation evidence

[Replay](../.cache/frame69r/replay.py) uses Classes67 feedback for DeltaBlue, Barnes–Hut, Meteor, FFT and Widgets, with a separate output directory for each build. The [baseline](../.cache/frame69r/base/cost.json) and [staged emitter](../.cache/frame69r/stage/cost.json) agree on all 60 attempted bodies and the 49 that produced object bytes. An emitted object may still be omitted from a published cache. Each of the 49 has at least one repeated reference operation. Their bodies contain 1,504 increment sites and 666 decrement sites. Counts exclude operations already inside helpers.

| Measure for those 49 bodies | Classes67 | Frame69 |
| --- | ---: | ---: |
| Input LLVM IR characters | 9,121,178 | 8,152,114 |
| Block labels | 22,707 | 17,367 |
| IR parsing ms | 533 | 477 |
| LLVM optimization ms | 1,133 | 994 |
| Machine code generation ms | 3,182 | 2,921 |
| Entry emission ms | 6,211 | 5,610 |
| Object bytes | 1,060,128 | 1,024,368 |

These are instrumented totals. The process comparisons below include startup and background work. The release does not depend on the exploratory instrumentation.

## Process evidence

[Four alternating pairs per case](../.cache/frame69r/paired.py) started in empty directories and repeated after waiting for all descendants. These four workloads were selected for their high training costs. Both calls had to match stock output. [Medians in ms](../.cache/frame69r/paired.log) show Classes67 → Frame69 for ordinary execution without the native flag.

| Program | Fresh foreground | Fresh drain | Populated foreground |
| --- | ---: | ---: | ---: |
| Barnes–Hut | 45.55 → 44.92 | 2,232.24 → 2,017.80 | 39.43 → 38.79 |
| DeltaBlue | 41.91 → 41.20 | 3,001.56 → 2,743.90 | 28.87 → 28.46 |
| Meteor | 92.60 → 92.36 | 1,297.20 → 1,209.45 | 85.60 → 85.63 |
| FFT | 38.10 → 37.31 | 923.78 → 868.47 | 31.88 → 31.98 |

Across the [16 pairs](../.cache/frame69r/paired.json), cumulative drain fell from 29.83 to 27.39 seconds. Total elapsed time through both process trees fell from 31.45 to 29.00 seconds, a 7.79% reduction. All 16 pairs improved on both measures. First-launch tree CPU fell 8.35%. Foreground time was mixed, down 0.61% fresh and 0.38% on the first repeat. This is evidence of lower background compilation cost on these inputs.

A separate [eight-program study](../.cache/frame69r/warm.json) includes stock, bundled Python and the two releases. Both releases registered identical counters for all 62 recorded entries with 48,037 attempts, 749 deoptimizations and 34 retirements. Typed module bytes fell from 891,834 to 855,529. Across 12 repeats per case, total wall time rose 0.19% and process cycles rose 0.18%. The median paired cycle ratio was 1.0117 for Barnes–Hut and 1.0068 for the independent rotation chain. Additional calls have a cost. The evidence supports the training improvement and leaves general steady-state speedup unproven.

[Eight generated variants](../.cache/frame69r/variants.py) covered 128 groups of alias replacements, reference counts and finalizer order, with an exceptional short-list input after warmup. Outputs matched on stock, bundled Python, Classes67 and Frame69 with empty and populated caches. Both releases recorded the same entry counters in [instrumented repeats](../.cache/frame69r/variants.json). The [new backend tests](../tests/test_ir_frame_emission.py) verify helper isolation, reference operations in order, native completions, exact release timing, stable alias counts and exception recovery.

## Release validation

[Frame69 ZIP](../.cache/frame69r/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `343c0b0cea5db6deda7540a5e869aeb8927d5f35b6e2556c69185ef18129439b`. Use the [accepted source manifest](../.cache/frame69r/accepted.json) and [adapter hashes](../.cache/frame69r/refreshed.log) to identify the integrated working tree. The original `.cache/frame69/final` package was discarded from consideration because it contained eight extra optional extensions from the checkout. Its timing samples are excluded. The Classes67 observations in that directory used the baseline executable alone.

The replacement was built from a fresh copy without compiled extensions. [Member verification](../.cache/frame69r/archive_check.log) compared both 2,297-member archives. Only the typed compiler source changed among Python sources. The launcher, source frame provider, heap and flat extensions differ only in their COFF and debug directory timestamps. The fork adapter also carries the expected compiler digest and unique build ID. An optional structure provider required by one backend test was built from source in a separate test directory after packaging. It is absent from both release archives.

The [serial application audit](../.cache/frame69r/audit.log) matched 477 outputs, 168 function records and 114 semantic checks. [All 37 opcode controls](../.cache/frame69r/opcodes.log) retained reuse. The [27 class workload plans and refusals](../.cache/frame69r/payloads.log) matched. [Archive verification](../.cache/frame69r/verify.log) confirmed the same routes on all 159. Worker reuse stays at **156/159**. DeltaBlue, Meteor and Widgets still require a child. This increment changes offline compilation on ordinary launches and does not eliminate their dependency on Python.

[Staged](../.cache/frame69r/stage.log) and [integrated](../.cache/frame69r/shared.log) launcher checks passed 1,625 selected tests apiece. Both [staged](../.cache/frame69r/stage-backend.log) and [integrated](../.cache/frame69r/shared-backend.log) backend runs passed 83 tests. The [integration](../.cache/frame69r/applied.log) retained all unrelated work. Only the typed emitter, new tests, matched adapter artifacts and documentation were updated.

The [integrated comparison](../.cache/frame69r/report.log) reversed the first-launch build order and repeated the 96 populated-cache launches. It reproduced all 62 entry counters. Repeat wall time fell from 3,688 to 3,673 ms and aggregate cycles fell 0.39%. Barnes–Hut, the independent chain, dispatch and Richards still showed small median cycle increases. Across eight fresh launches and their first repeats, the [elapsed totals including drain](../.cache/frame69r/totals.log) were 770 ms stock, 730 ms bundled, 9,067 ms Classes67 and 8,424 ms Frame69. Short jobs still pay a large training cost. In particular, DeltaBlue spent 2,739 ms draining on Frame69, versus 2,990 ms previously. Its repeat medians were 26.37 ms stock, 25.24 ms bundled, 25.59 ms Classes67 and 25.18 ms Frame69.

## Next experiment

Return to [Private68](NATIVE-PRIVATE-BINDINGS-2026-12-21.md) on top of Frame69. The typed helper result makes sharing attractive, but the standalone record compiler has a different problem. Test a prepass over class construction and field uses before choosing shared method bodies, and calculate caller state that must survive nested calls. Recheck the unmodified source, all receiver groups, recovery through cycles, and both integer and floating-point values. Do not treat the smallest simulated layout as reachable coverage. Keep training work and foreground time separate.

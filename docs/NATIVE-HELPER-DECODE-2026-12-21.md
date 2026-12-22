# Share helper instructions within a lowering attempt

December 21, 2026 · Private candidate · Gaming limits active

[helperdecode.patch](../.cache/publishcost/helperdecode.patch) SHA-256 `ab58ae7ce1878108a9dca2587eb146d8bef576b4623a99acb452d55925fe3eaf` follows [recursive cleanup](NATIVE-LOWERING-LIFETIME-2026-12-21.md) on stack-2eku4fas. [Replay](../.cache/publishcost/helperdecode/replay.log) matched 61 paths and syntax after 43 patches in stack-po1isghk. Only private copies of `src/recompyler/_stencil_compile.py` and `tests/test_native_oneshot.py` changed. TrainReach remains verified.

## Diagnosis and scope

The [parent profile](../.cache/publishcost/cleanup/profile_counts.log) showed 22 expansions of a single helper during one compilation. The long-lived body analysis already shares lexical constants. Live callees can change between attempts, so the new reuse lives only inside one lowering. Ordinary calls, map and filter use the same helper lookup. It compares code objects by identity and shares only raw operations, offsets and return position. Cell rewriting, foreign globals, live guard selection, argument slots and feedback remain per call.

A dictionary indexed by object ID adds an audit event and retains every distinct helper. An [uncapped identity list](../.cache/publishcost/helperdecode/list-memory.log) also retained every helper, adding 17,888 traced bytes on a refused 22-helper input. The selected list keeps two entries in insertion order. It covers alternating callees while bounding retention and lookup cost. Eviction can cause a later decode. In the [same tracing probe](../.cache/publishcost/helperdecode/memory.log), additional peak allocation was 1,440 bytes for the refused input and 272 bytes for 22 calls to a single helper. These are per-input differences, with cyclic collection disabled.

## Checks

- [Four regressions first failed](../.cache/publishcost/helperdecode/before.log) from redundant expansion. [148 focused tests passed](../.cache/publishcost/helperdecode/tests.log) with the candidate, including plan reuse across changed targets and separate equal code objects.
- [Comparison](../.cache/publishcost/helperdecode/compare.log) matched full compiler outputs on 25 functions across parent, dictionary and selected list. Two were refused, including the input with 22 distinct callees. All 23 accepted programs returned the original Python values at five bounds each. The mixed numeric case logged four hits and all others five per implementation.
- [Twelve installed-code checks](../.cache/publishcost/helperdecode/live.log) matched the [parent](../.cache/publishcost/helperdecode/parent_live.log) after code replacement, rebinding or aliasing. The changed calls added zero stale hits, returned the same value after removing the installation and recompiled identically under reused and fresh plans.
- [Expansion counts](../.cache/publishcost/helperdecode/profile_counts.log) fell from 22 to one on repeated calls and from four to two with alternating targets. Map, mixed numeric, branch and refused inputs each went from two to one. Separate instrumented 22-call lookup totals fell from 106.8 to 15.6 µs. The alternating comparison without internal timers measured 1,575.8 → 1,446.7 µs for the whole lowering, 1,340.1 → 1,289.9 µs for alternating helpers and 294.4 → 310.9 µs for two maps. Small changes varied.

## Whole processes

[Raw data](../.cache/publishcost/helperdecode/stack-po1isghk-pairs.json) from [four independent scripts](../.cache/publishcost/helperdecode/pairs.py). Median fresh / repeat wall milliseconds for two opposite orders using distinct caches and instrumented overlays on the TrainReach runtime. Stock and bundled Python each ran twice. One idle job at a time on one core. Timers and worker launches were intercepted.

| Case | Stock | Bundle | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Single call | 32.09 / 28.32 | 28.22 / 27.65 | 62.73 / 62.29 | 66.06 / 57.97 |
| 22 calls | 34.07 / 28.96 | 30.16 / 27.82 | 72.24 / 54.20 | 61.84 / 55.54 |
| Two maps | 32.81 / 27.87 | 28.99 / 42.00 | 62.17 / 58.47 | 61.82 / 58.47 |
| Arithmetic | 33.78 / 42.50 | 28.26 / 26.57 | 60.73 / 60.21 | 59.44 / 62.19 |

All 48 outputs matched. Both versions had one hit per runner process, six worker requests across eight fresh launches and none on repeat. Repeat skipped the compiler entirely. For 22 calls the internal runner median moved just 14.61 → 14.43 ms fresh, so the larger wall delta cannot establish a compiler win. Both overlays lost to the two Python controls on these tiny scripts. No background drain, compiler-worker publication or interpreter-free residency was measured.

Keep this as a bounded reduction in repeated compiler work pending integrated verification. Next investigate per-body setup and the caller cost outside helper lookup. Reuse existing lowering and preserve guard and feedback ordering. Check the dictionary correction first when limits lift.

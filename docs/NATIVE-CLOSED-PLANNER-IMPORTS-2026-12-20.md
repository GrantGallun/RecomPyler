# Keep the scalar compiler off the closed-frame import path

December 20, 2026. Isolated experiment following [planner retry costs](NATIVE-PLANNER-RETRY-COST-2026-12-20.md). TrainReach remains the verified release.

## Change

Closed programs and direct frames already supply instructions, output fields and visited sites. The launcher nevertheless loaded the whole scalar compiler, analysis and discovery machinery to access output types, an array limit and an optional coverage hook. Even a rejected direct frame could do this before checking its output shape.

The [candidate](../.cache/publishcost/tiny.patch) moves shared field types and the local array limit to the existing instruction ABI in `_stencil_ops`. The scalar compiler imports the same definitions and retains its exports. Both frame producers use one encoder. Only the closed-program path allows purely literal output. The encoder checks the optional audit hook on an already loaded compiler after successful encoding. Ordinary scalar lowering still imports the compiler. Direct frames check the source shape before importing the frame engine.

## Reach and semantics

The [fresh import audit](../.cache/publishcost/tiny/reach.py) recreated the relevant module set separately for each source and version in bundled Python 3.14. It used private planner AST bindings, previously pinned sources and expected recipe digests. The ordinary Python package root stayed loaded. Sources with a future import used the same provider-specific planning paths as the previous archived recipe check. This bypassed executable provider verification, cache publication and user execution.

| Inputs | Parent loaded compiler | Candidate loaded compiler | Matched recipe bytes |
| --- | ---: | ---: | ---: |
| Whole 46 | 24 | 3 | 24 |
| Other archived drivers | 80 | 49 | 80 |

[All 104 observations](../.cache/publishcost/tiny/reach.json) and [affected inputs](../.cache/publishcost/tiny/reach.log). No case added a compiler import. With the compiler deliberately loaded and the [audit hook installed](../.cache/publishcost/tiny/audit.py), the same 64 programs reported [380 events in the same order](../.cache/publishcost/tiny/audit.log). [Twelve training recipes](../.cache/publishcost/tiny/training.log) matched the previous checkpoint. No inference about native completions, cache hits or residency follows from these checks.

## Costs

[Import probe](../.cache/publishcost/tiny/fresh.py) with six alternating pairs per route, fresh private planner modules, in-memory marshalled code and identical outcomes. Timings cover a planner import and one request. The process, standard library and module records were already available. [Raw samples](../.cache/publishcost/tiny/fresh.json) and [all twelve routes](../.cache/publishcost/tiny/fresh.log).

| Route | Parent median ms | Candidate median ms | Median paired saving ms |
| --- | ---: | ---: | ---: |
| Dictionary loop | 2.502 | 1.262 | 1.228 |
| Unsupported output keyword | 2.482 | 1.394 | 1.088 |
| Exception handler | 2.334 | 1.225 | 1.108 |
| Annotated direct frame | 2.021 | 0.980 | 1.046 |
| Early direct decline | 1.838 | 0.348 | 1.486 |
| Main guard using scalar compiler | 2.696 | 2.735 | -0.087 |
| Ordinary scalar function | 2.334 | 2.388 | -0.023 |

The dictionary route avoided unmarshalling 618,690 bytes of code. The early direct decline avoided 730,336 bytes. The full scalar path gained 459 bytes. These are marshalled input sizes. Resident memory and executable size require separate measurements.

A [small process check](../.cache/publishcost/tiny/times.py) launched the bundled interpreter with JIT disabled, one idle-priority core and no workers. Both versions read the same [17-module inventory](../.cache/publishcost/tiny/prepare.py), then [imported and planned](../.cache/publishcost/tiny/launch.py) one source and printed the recipe digest, compiler presence and elapsed planning time. One priming pair per source preceded four measured pairs in alternating order. The compiler loaded on every scalar run and only the parent dictionary runs.

| Source | Parent process median ms | Candidate process median ms | Median paired change ms | Candidate wins |
| --- | ---: | ---: | ---: | ---: |
| Dictionary loop | 44.984 | 36.552 | -8.432 | 4 of 4 |
| Scalar function | 33.556 | 34.130 | +0.807 | 2 of 4 |

[Raw process times](../.cache/publishcost/tiny/times.json) and [summary](../.cache/publishcost/tiny/times.log). Median paired changes inside the timed planning section were -1.459 and +0.159 ms respectively. The much larger process spread includes scheduling noise. These small samples measure the bundled Python probe. They cannot establish an integrated launch speedup.

## Integration

31. [tiny.patch](../.cache/publishcost/tiny.patch) SHA-256 `84fd3f4bb1ba26fc47f1681ee91781bca5024d75cec2af15232c6aa98b77c8ac` on lazyplan.patch. [Manifest](../.cache/publishcost/tiny.json), [replay script](../.cache/publishcost/tinystack.py) and [53 paths verified](../.cache/publishcost/tiny/replay.log) in stack-664320. [Focused checks](../.cache/publishcost/tiny-stack-664320-tests.log) passed 517 and skipped 77 with launcher coverage disabled. Tests include the 17 output tags, literal policy, successful and failed frame paths and audit visibility.

Callguard retains integration. Check claims and source hashes again. Keep Whole 46 paired with review.patch and use siteclear only. Once gaming limits lift, verify the dictionary correction first. Check the integrated launcher on scalar, closed and mixed fallback paths with fresh and populated caches. Run the original-source worker and process probes, real promotion checks, stock and bundled comparisons and serial release audits. Include small scalar scripts to detect any import regression.

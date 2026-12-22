# Publishing a generator watch without launching the scheduler

December 20, 2026. Private follow-up to [layout recovery](NATIVE-LAYOUT-PUBLICATION-2026-12-20.md) and [foreground admission](NATIVE-FOREGROUND-ADMISSION-2026-12-20.md). [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) remains the verified release.

## Decision

A frequently taken generator backedge can accompany a peer that cannot compile. The scheduler then has a useful discovery decision but no usable compiler entry. Previously the foreground still serialized the entire job and requested a worker for that decision alone.

The [candidate](../.cache/publishcost/watchonly.patch) shares the pending-generator selector in the instruction decoder and the manifest constructor in the runner. Both publishers use the same advisory key, source restriction, generator step rule and five- or six-field record. The foreground checks all potential entries within the existing 2,304-byte snapshot budget and computes keys only after declining them all. A useful peer, a missing or unfamiliar decoder, excess bytecode or an exception keeps the complete worker job. The foreground never imports the decoder at exit. A sparse generator alone still leaves discovery open without publishing a pack.

A direct publication with watches creates a generation directory even when empty. That directory is where a later hot entry leaves a rediscovery marker. The [loss probe](../.cache/publishcost/watchmissing.py) moved the empty directory aside. The [first revision](../.cache/publishcost/watchmissing-stack-41140.log) stayed in passthrough for two dense launches with no way to signal training. The [revised validator](../.cache/publishcost/watchmissing-stack-123272.log) reopened discovery immediately and staged real resume observations. Only watched generations with no typed module or required layout pay the extra directory check. This cost needs a quiet warm-launch comparison.

## Replay and process evidence

The [capture comparison](../.cache/publishcost/watchcompare.py) checked the previous scheduler's keys and actual admission decisions against the new selection with a preloaded decoder. [20 captures and 46 entry records](../.cache/publishcost/watchcompare-stack-123272.log) went from 14 scheduled and six inline to 12 scheduled, six unchanged inline and two inline with watches. Every job with useful evidence stayed on the worker path. The two sparse profiles are historical captures. This is a selection test, not a count of live application launches saved.

The [independent process probe](../.cache/publishcost/watchpair.py) used a nested factory and filtered generator expression, a fresh cache per version and pair, and opposite launch orders. Both versions produced the same single watch key and matched stock and bundled Python on sparse and dense inputs. The first dense launch marked the generation. The next launch staged a job with resume feedback in all four sequences. No typed compilation was requested from the test machine.

[Elapsed process times](../.cache/publishcost/watchpair-stack-123272.log) in milliseconds include startup through exit. Scheduler time was measured in a separate process started serially after foreground exit. A zero means no worker request.

| Order | Version | Fresh | Scheduler | Sparse repeat | First dense | Dense rediscovery |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Parent | 95.364 | 102.407 | 37.793 | 37.872 | 78.385 |
| 1 | Candidate | 81.989 | 0 | 36.370 | 37.264 | 97.702 |
| 2 | Candidate | 77.262 | 0 | 67.395 | 89.213 | 69.980 |
| 2 | Parent | 67.488 | 77.267 | 35.845 | 35.216 | 73.280 |

The parent handed off 2,137 bytes on each fresh launch. The candidate handed off zero. Both handed off 2,161 bytes when dense rediscovery required training. Single stock and bundled controls took 58.599 and 226.678 ms for sparse input, 24.184 and 27.800 ms for dense input. First-exit changes were mixed and one candidate repeat was substantially slower. The dispersion and two pairs do not support a speedup claim.

The [layout variant](../.cache/publishcost/watchrecover2.py) ran a generator function with a 37-call reduction. [Fresh publication](../.cache/publishcost/watchrecover2-stack-123272.log) required no scheduler. After truncation, a cached stencil was reused without loading the decoder, so the fallback correctly requested a worker. It restored 37 hits on repeat and kept them on the first dense input. Rediscovery staged 2,194 bytes. Stock and bundle matched each result.

All probes used an existing bundled fork, isolated source overlays, JIT off and one idle-priority core. The adapter intercepted detached launches. The harness ran only the empty schedulers serially, with compiler launches blocked. Dense jobs stopped at handoff. No measurement of concurrent drain, worker residency or new typed completions is implied.

## Integration checkpoint

The [manifest](../.cache/publishcost/watchonly.json) pins layout.patch as parent. SHA-256 of watchonly.patch is `74b7877c47cfe3cb77292f74582596400240fb1812d60e039a250f723c551f5b`. The [disposable replay](../.cache/publishcost/watchonlystack.py) verified thirteen patches, 32 final file hashes and Python syntax in stack-123272. [56 focused checks passed](../.cache/publishcost/watchonly-123272-tests.log) and four fork-only checks skipped. In-process promotion tests used simulated typed output.

Keep Whole 46 with its correctness review. After gaming limits lift, recheck claims and hashes, build matching identities serially and run packaged late promotion. Measure foreground first and repeat launches, actual worker starts and background drain against the parent, stock, bundled Python and prior releases. Include no-watch scripts, lost generations, repeated sparse input, mixed typed peers, imported functions, a missing decoder and oversized snapshots. Investigate the slow repeat before deciding on adoption.

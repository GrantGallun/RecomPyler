# Skipping a worker when no training entry is reachable

December 20, 2026. Isolated candidate on [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) with the [scheduler](NATIVE-PUBLICATION-REVIEW-2026-12-20.md) and [mixed generator discovery](NATIVE-MIXED-RESUME-2026-12-20.md) changes. TrainReach remains the verified release.

## Decision

The foreground runner could serialize an entire feedback job and request a background process just to write an empty manifest. The scheduler had already eliminated the LLVM child on three complete programs. This change also avoids the scheduler process when the foreground can prove that no observed entry qualifies.

The [patch](../.cache/publishcost/admission.patch) moves the bytecode entry checks beside the shared instruction decoder. The adaptive module continues to export the same rules. The foreground checks only an already loaded fast decoder and keeps the scan within the existing maximum bytecode size for one function, counted across all observed records. Missing or unfamiliar decoder state, an exception or a larger snapshot keeps the ordinary worker path. No decoder import is requested by this check at application exit.

The shared rule has two uses. The worker asks whether a current entry can train. The foreground also keeps work that could require a future generator watch, including a long generator with only hot jumps. One possible entry preserves the entire job with its nested functions and callees. The worker still owns adaptive type screening and module selection. A sparse generator by itself continues to leave discovery open.

A definite decline uses the existing foreground publication lease. Recheck for a competing generation and validate source and dependency stamps before replacing the manifest. Stamped layouts can be restored on the next run. Keep the Tier-0 marker if discovery is still needed. There is no feedback file or typed module on this route.

## Evidence

The [snapshot comparison](../.cache/publishcost/admissioncompare.py) checked [20 captures and 46 entry records](../.cache/publishcost/admission-captures.log). All original entry decisions were preserved. Six snapshots from three programs qualified for inline publication when the decoder was present. The other 14 included 12 with useful training input and two needing future generator discovery. These are replay decisions. Decoder availability in the original three applications still needs packaged confirmation.

The [foreground probe](../.cache/publishcost/foreground.py) used TrainReach's bundled fork, native adapter and real monitoring with eager JIT disabled. A proxy recorded each request in place of spawning a compiler. The parent staged feedback for a [factory](../.cache/publishcost/admit-factory-parent.log), [short generator](../.cache/publishcost/admit-nested-parent.log) and [short generator with another helper](../.cache/publishcost/admit-peer-parent.log). All three had already loaded the decoder.

The [fresh-process check](../.cache/publishcost/freshadmit.py) used a separate cache per source, two independent bundled processes, normal runner file execution and actual exit callbacks. Each launch matched an independent stock Python 3.14.4 process. Each pair retained identical manifest bytes. No request reached the proxy.

| Script | First launch | Populated launch |
| --- | --- | --- |
| [Factory returning an inner function](../.cache/publishcost/fresh-factory.log) | Empty generation | Warm passthrough |
| [Short generator](../.cache/publishcost/fresh-nested.log) | 16 stencil hits | 32 layout hits, one stencil reused |
| [Short generator with a peer](../.cache/publishcost/fresh-peer.log) | 16 stencil hits | 32 layout hits, one stencil reused |

The [dense control](../.cache/publishcost/fg-admission-dense-off.log) requested a worker. The [changing control](../.cache/publishcost/fg-admission-changing-off.log) retained the generator jump alongside the factory start in its feedback. The [sparse-only case](../.cache/publishcost/fg-admission-late-off.log) stayed in discovery for both runs. The [tiny control](../.cache/publishcost/fg-admission-small-off.log) imported no decoder. No actual training child or LLVM compilation ran.

[44 tests passed](../.cache/publishcost/admission-stack-tests.log), including stale dependency, layout replacement, competing lease, prior publication, missing decoder and mixed-generator controls. Four fork CLI cases were skipped. The [private parser](../.cache/publishcost/private-admission.log) preserved the 104 reference recipes and the newer membership, output and binding selections.

## Integration and measurement

[Manifest](../.cache/publishcost/admission.json) for SHA-256 `4953aa01259b91f9b6d86551f75ad6b49e7c079388aa5a38bd43d03b06f7dbdc`. This patch follows mixed.patch and changes src/recompyler/_instruction_stream.py, src/recompyler/ir/_adaptive.py, src/recompyler/_run_training.py and tests/test_foreground_admission.py. It is independent of the closed program changes. [Disposable replay](../.cache/publishcost/admissionstack.py) verified 11 patches, 31 file hashes and Python syntax in stack-662200.

This moves some work onto application exit. Its benefit depends on avoiding enough worker launches to offset foreground screening, lease acquisition, file checks and publication. The probes used private Python modules over an existing fork and intercepted the process request. Their printed phase timings do not measure a packaged speedup. Rebuild with the matching compiler identity and rerun the four deferred CLI cases. Check the three application sources, larger unrelated jobs, decoder-free launches, sparse to dense transitions and ordinary Tier-0 restoration. Compare whole-process first and repeat time with the same parent, stock, bundled Python and earlier releases. Measure actual worker starts and background drain independently of native hits and worker residency.

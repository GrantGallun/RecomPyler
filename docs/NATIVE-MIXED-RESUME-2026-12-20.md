# Reopening generator discovery after another entry publishes

December 20, 2026. This is an isolated experiment following [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) and the [publication review](NATIVE-PUBLICATION-REVIEW-2026-12-20.md). TrainReach is still the verified release. No packaged native or timing claims are made here.

## Reproduction

A script called a small arithmetic helper 32 times. A generator scanned 256 integers and yielded one result. The generator reached the backedge threshold. Its start and resume sites stayed below the threshold. The helper caused publication for the script. Subsequent calls with a dense input yielded 256 values each, yet the validated warm generation suppressed discovery on both launches.

The [reference run](../.cache/publishcost/mixed-before.log) reproduced this for a generator function and a nested generator expression. The [test](../.cache/publishcost/mixed/test_resume_discovery.py) uses stock CPython monitoring, the actual foreground snapshot, selection, worker publication and manifest reads. It substitutes an inert compiler output and warm session. This isolates the discovery decision from whether a particular compiler can emit the peer. Each launch checks the result against a separately compiled ordinary Python execution.

## Proposed mechanism

1. The [worker](../.cache/publishcost/mixed/_run_cache_worker.py) records a pending generator only for an observed main-script generator with hot jumps alone. The [shared generator entry rule](../.cache/publishcost/mixed/_adaptive.py) excludes short steps and unsupported async frames. A sparse generator by itself still launches no training job.
2. Affected generations append a sixth field to the ordinary five-field manifest. Keys digest the qualified name, source line and bytecode. They select monitoring candidates only. They cannot authorize an object, synthesize a hot entry or bypass source validation. Ordinary manifests retain their format and require no extra marker lookup.
3. The [runner](../.cache/publishcost/mixed/_recompyler_run.py) briefly listens for the script start. It clears global monitoring at that boundary because global events would force unrelated compiled entries to exit. It then arms only uniquely matched code objects for local start and resume events. Ambiguous same-line expressions stay unmonitored. Existing layout or foreground hooks get first choice of monitoring slots. No extra probe runs when background work is disabled.
4. Count visits per code object and entry offset within one launch. The [foreground trainer](../.cache/publishcost/mixed/_run_training.py) and warm probe share the threshold of 16. On a hot entry, exit creates a marker exclusively inside the current generation if the adapter still permits cache work. Readers of that generation request full discovery and retain its module names for retraining. A marker in an older directory cannot invalidate a replacement.
5. The first dense run continues using the peer's pack. The next launch gathers fresh observations. A subsequent launch can use the new generation if training succeeds. This adds a launch before promotion. Alternating inputs can become sparse again during retraining, which may waste work. The current experiment covers main-script generator frames. Imported generator bodies, sparse-only repeat cost, a different cold resume site in an already trained generator and the cost of repeatedly replacing a generation remain open.

## Checks and limits

The [saved observation scan](../.cache/publishcost/scanpending.log) examined 20 captures across the baseline, late and trained directories. Both long sparse cases were selected, with steps of 26 and 35 instructions. Six short jump-only observations of 14 or 15 instructions stayed out. These include repeated captures of the same source. The two long cases came from historical sparse jobs. The scan establishes selection only.

The five patches applied to a [disposable copy](../.cache/publishcost/mixedstack.py). All 20 normalized output hashes matched and every changed Python file passed syntax compilation. The [stacked test driver](../.cache/publishcost/stacktests.py) verified the module origins before running. [51 tests passed and three skipped](../.cache/publishcost/stacktests.log). This includes 14 mixed discovery tests, 14 in-memory lookup tests, 13 admission tests and 10 manifest and layout tests. Neither LLVM nor the typed compiler was loaded.

Controls cover 15 versus 16 visits, separate resume sites, repeated starts without a yield, unrelated hot generators, empty peer packs, Tier 0, exhausted tool slots, same-line ambiguity, malformed metadata, source changes, disabled background work and generation isolation. Two mixed CLI cases and the protected-object process test need a matching fork build. The two CLI tests require the original generator to keep 256 native resumes without a deopt while the second one becomes hot, then both generators to do so after publication.

## Integration

[Patch](../.cache/publishcost/mixed.patch) SHA-256 `f20e0c15db3fc332db7111a69a3cd56bd3d2118f86cda25925165cdcafc831db` and [file manifest](../.cache/publishcost/mixed.json). The worker and adaptive files depend on scheduler.patch. The other three paths start at TrainReach or are new. Apply as a separate increment after the four publication review patches for attribution. Recheck input hashes and the handoff first. Rebuild the frozen launcher and matching native adapter.

After gaming limits lift, run the three skipped cases and previous source, pack, layout, tracing and tuning controls. Compare against the immediately preceding release, TrainReach, stock and bundled Python. Measure cold exit, drain, steady sparse repeats, a dense transition, the discovery launch, populated repeats and alternating inputs. Include independent yield shapes, empty and productive peers, and unaffected manifests. Check whether a real peer remains native, whether the second generator completes natively and whether the full sequence repays monitoring and retraining. Record worker residency independently.

## Follow-up · Native peer isolation on TrainReach

The [peer probe](../.cache/publishcost/peerprobe.py) used the TrainReach bundled interpreter, its unmodified native adapter and two previously published packs. It checked each saved script's stamp and generation through the release reader. The unmodified script ran under its own matching pack. A separate driver armed the proposed local monitor around an independent generator in the same process. No application command or LLVM compiler child was launched. Results matched an ordinary execution of separately compiled code in the same runtime. The saved source, manifest and native pack retained their original hashes. All markers were written under isolated scratch directories.

| Driver mode | Generator function completions | Generator expression completions | Rediscovery |
| --- | ---: | ---: | --- |
| Unmonitored control | [3,200](../.cache/publishcost/peer-yielding-plain.log) | [3,200](../.cache/publishcost/peer-expr-plain.log) | No |
| One result | [3,200](../.cache/publishcost/peer-yielding-sparse.log) | [3,200](../.cache/publishcost/peer-expr-sparse.log) | No |
| Dense | [3,200](../.cache/publishcost/peer-yielding-dense.log) | [3,200](../.cache/publishcost/peer-expr-dense.log) | Yes |
| Dense plus interleaved iteration | [3,263](../.cache/publishcost/peer-yielding-interleaved.log) | [3,263](../.cache/publishcost/peer-expr-interleaved.log) | Yes |

All 25,726 attempts completed natively with zero deoptimizations and zero retirements. Both monitoring slots returned to their prior state. This confirms coexistence with two loaded native peers. The new monitor was invoked directly. The integrated launcher's manifest handling, subsequent training, later publication and whole-process break-even still need the rebuilt CLI tests.

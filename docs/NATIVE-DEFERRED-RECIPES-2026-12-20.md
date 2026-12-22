# Reusing a short native loop while keeping training open

December 20, 2026. Private experiment after [module loop monitoring](NATIVE-MODULE-LOOP-MONITORING-2026-12-20.md). TrainReach remains the verified release. This candidate needs an integrated cold and repeat review.

## Why keep a separate recipe

The parent discarded a shared stencil on deferral. A later short run repeated planning and compilation. Publishing an ordinary recipe would mark the entry as covered on restoration, removing its observations from subsequent training.

The candidate saves a provisional version in the existing protected store only after a successful, deferred portable scalar range execution. It carries code-relative loop edges and type hints plus the proven start, stop and step. Argument placeholders in those bounds are evaluated again at the next installation. No argument values, prior hits, frame pointers or observation buffers enter the record. Entries with nested feedback, synthetic call targets, subscript samples or alternate numeric layouts do not qualify.

Ordinary readers skip provisional versions and can still restore a regular version for the same key. Automatic training can consume the immediately preceding lookup's provisional entry after a miss. It checks the current code identity and lowering key, rejects global range shadowing, uses the existing binding and portability checks, and requires an exact integer and a short traversal. The restored stencil gets a fresh observation buffer. Fresh and restored installations share the range test, measured extrema, estimated total work and exit decision. A long first call can still choose a new plan. Growth within a process uses the same synthetic entry and completed type hints as fresh compilation.

## What changed during measurement

The [first candidate](../.cache/publishcost/reuse/initial.patch) avoided loading the full compiler but still opened the planner. [Instrumentation](../.cache/publishcost/reuse/first-cost.json) measured 2.27–5.36 ms there on four repeat calls. Its [process comparison](../.cache/publishcost/reuse/first-compare.json) lost both cold comparisons and one repeat comparison.

The revised version binds immutable bounds to the same executable key as the recipe and shares the live traversal test in `_native_discovery`. In [four new repeat probes](../.cache/publishcost/reuse/cost.json), the sample restoration step took 0.083–0.099 ms. The preceding shared lookup still took 2.24–4.84 ms, including 1.24–1.90 ms in protected decoding. Cold publication cost 2.37–3.01 ms. These nested intervals must not be summed. The [cost harness](../.cache/publishcost/reuse/cost.py) preloads cache code for instrumentation.

## Checks

* [44 focused tests](../.cache/publishcost/reuse/tests.log) passed. They include cache key and immutability checks, independent observations, no publication without a completion, ordinary version selection, changed code, shadowing, eligibility boundaries and module monitoring.
* [35 bundled launches in 12 sequences](../.cache/publishcost/reuse/stack-668268-routes.json) matched stock Python output. All 16 restorations avoided both the stencil planner and full compiler modules. Ten launches requested compilation. No ready manifest was produced. The tests cover a changed global range, a wide integer, 1023 versus 1024, a tiny later call, repeated small calls and both step directions.
* [Five restored promotions](../.cache/publishcost/reuse/compare.log) matched fresh planning for observed script entries, counts and type hints. These include one larger later call, accumulated work from short calls and three forms of the existing range test. The bundled checks used equivalent inputs. The updated portable launcher test still needs the integrated package and an actual worker.
* [The runner probe](../.cache/publishcost/reuse/inside.py) used TrainReach's bundled runtime, isolated caches and private bytecode overlays. It intercepted compiler and timer requests. A foreground hit means native completion of that function. The results establish neither background completion nor standalone residency.

## Whole-process observations

Milliseconds, first launch / repeat with the same cache. [Two alternating orders](../.cache/publishcost/reuse/compare.json) per overlay and one direct observation per control position, serial idle priority with single-core affinity while gaming. The overlays include a Python harness and statistics. Each overlay cell is a median of two. The direct controls bypass the harness.

| Script | Stock | Bundled | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Module then numeric call | 72.12 / 59.70 | 55.73 / 74.44 | 101.10 / 123.00 | 115.07 / 115.42 |
| Descending stepped range | 64.21 / 37.72 | 45.46 / 45.50 | 128.40 / 117.69 | 99.32 / 106.63 |

Repeat runner intervals fell from 22.32 to 15.68 ms and 19.05 to 14.23 ms. Both process repeat medians improved against the parent. The first script regressed cold. Both direct controls beat the overlays. Resource contention, the small sample and the intercepted worker preclude a release speed claim.

## Reproduction and next gate

[reuse.patch](../.cache/publishcost/reuse.patch) SHA-256 `a7391594cd2848c3fed1897d0cfcbe09136e7118f9ade2af073ea5ed19f4b97f` follows setup.patch. The [manifest](../.cache/publishcost/reuse.json) names the six affected paths. [Replay](../.cache/publishcost/reusestack.py) checked [35 patches and 60 paths](../.cache/publishcost/reuse/replay.log) in stack-668268. Local patch and probe files are outside source control.

Run [tests.py](../.cache/publishcost/reuse/tests.py) with the replay directory name. Use [routes.py](../.cache/publishcost/reuse/routes.py) with that name and the keys `late function mixed step repeated energy0 energy1 energy2 threshold shadow tiny wide`, then [compare.py](../.cache/publishcost/reuse/compare.py) with the same directory name. Its parent is stack-666576.

Recheck the guarded dictionary corrections before integrated testing. Run the portable short-to-long cases through worker publication and a warm launch. Compare actual packaged process costs with stock, bundled Python and prior releases, reporting background drain separately. Check stale and damaged cache handling and mixed ordinary versions. Investigate the cost of publishing successful short work once, including grouping with other eligible records, before deciding whether this belongs in the release.

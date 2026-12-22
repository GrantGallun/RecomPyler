# Monitoring the main script's loops

December 20, 2026. Private candidate after [checked arithmetic](NATIVE-CHECKED-ARITHMETIC-2026-12-20.md). TrainReach remains the verified release. The measured reduction in monitoring work has yet to establish an end-to-end speedup.

## Mechanism

A module-level loop reaching 16 backedges used to request a local-width sample, search for an owning function, consume one of the 16 automatic loop slots and trigger an exit snapshot. The script frame has no installable function entry. This also overrode the normal decision to defer training for an unrelated short native call.

The jump callback checks the identity captured at script start, after independent width watches. It retires only that jump site. Local calls, return and unwind handling, generator observations and the existing eligibility checks for every other frame stay intact. In automatic mode each offset counts independently until the first hot loop. If that loop belongs to the script, record a monotonic deadline and start no thread. The first subsequent hot function loop inherits the remaining part of 250 ms or arms immediately if time has elapsed. Other JIT modes can retire the script site on first observation.

## Evidence

* [Prior tests](../.cache/publishcost/setup/red.log) failed 9 of 12 checks. [All 12 passed](../.cache/publishcost/setup/green.log) on the replay. The tests use real CPython monitoring, a controlled clock and intercepted timer and lookup calls. They cover no background training, all three JIT modes, short disjoint loops, partially elapsed and expired delays, a different code object named `<module>`, late calls and generator resumes.
* The [prior trace](../.cache/publishcost/setup/stack-665956-trace.json) and [candidate trace](../.cache/publishcost/setup/stack-666576-trace.json) each matched stock output on ten scripts. Both plain loops went from one request each for a timer, width, lookup and snapshot to zero. Calls, late calls, nested functions and a named generator retained their feedback requests. A generator expression still requested a timer and an empty scan. Its code is distinct from the script.
* The [short-to-long checks](../.cache/publishcost/setup/times.json) staged feedback on all five large inputs after two small runs on both versions. A [separate sequence](../.cache/publishcost/setup/reused.json) put 24 module iterations before one numeric call. With 72, 72 and 4096 iterations in the helper, the candidate recorded one foreground native hit on each invocation and requested compilation only on the last. The parent staged on the first invocation and reused a recipe on the second and third. The intercepted compiler leaves feedback pending, so the parent's later cache state cannot predict real worker publication.
* All runner probes used the bundled TrainReach interpreter with private bytecode overlays, CPython JIT disabled and isolated cache roots. [The harness](../.cache/publishcost/setup/inside.py) intercepted timer and compiler requests. No LLVM imports, workers, completed background publications or standalone residency are claimed. The real delayed rearming path still needs an unrestricted test.

## Short process timings

Milliseconds from [two alternating orders](../.cache/publishcost/setup/times.py) under idle priority and single-core affinity. Each process column shows first and second launch in the same directory. Stock and bundled controls each ran once per position. Each overlay value is the median of two observations per position. The last column is the median of all four runner intervals within the processes, from just before runner entry through exit training. Controls execute the script directly. The overlays include a Python harness and statistics. A second launch may still be cold.

| Script | Stock | Bundled | Parent | Candidate | Runner parent → candidate |
| --- | ---: | ---: | ---: | ---: | ---: |
| Module for, auto | 28.44 / 27.94 | 26.89 / 24.61 | 49.43 / 197.32 | 51.85 / 45.01 | 3.53 → 3.21 |
| Module while, eager | 28.43 / 25.00 | 27.09 / 25.43 | 47.66 / 54.15 | 44.56 / 47.76 | 3.82 → 3.11 |
| Module then short helper | 26.54 / 24.82 | 26.10 / 24.92 | 55.11 / 54.88 | 64.90 / 51.82 | 12.72 → 11.91 |
| Repeated calls | 26.95 / 25.20 | 25.78 / 25.13 | 48.56 / 46.73 | 46.24 / 52.22 | 3.90 → 3.76 |

The parent repeat for the module for-loop includes a 350.144 ms outlier. The helper regressed cold and the calls case regressed on repeat. Both overlays lost to direct Python on all four. With these samples and intercepted work, no release ranking is justified.

## Replay and remaining checks

[setup.patch](../.cache/publishcost/setup.patch) has SHA-256 `7264f5b23ed85455a1ab85fc7c9550934bf40a4c154d38e432eadbbcd020f054`. [File hashes](../.cache/publishcost/setup.json) bind it to arith.patch. [Replay](../.cache/publishcost/setupstack.py) checked [34 patches and 57 paths](../.cache/publishcost/setup/replay.log) in stack-666576. The previous stack was stack-665956. Use [tests.py](../.cache/publishcost/setup/tests.py) and [probe.py](../.cache/publishcost/setup/probe.py) with the replay directory name. [check.py](../.cache/publishcost/setup/check.py) checks repeat promotion after times.py. Local cache artifacts are outside source control.

Before integration, recheck the shared claims and source hashes. Verify the corrected Whole 46 dictionary indices first. Exercise delayed rearming across imports, real compiler publication and reuse, short calls followed by larger inputs, independent generator watches, layouts, unwind and repeat cache behavior. Measure the packaged executable against stock, bundled Python and the prior release with background drain reported separately. Investigate whether deferred short calls should keep a reusable recipe without closing discovery.

### Recipe reuse constraint

The deferred path in `arm_training.finish` calls `shared.finish(handle, 0)`. This consumes the pending record before the general flush. Simply publishing a successful short call instead would allow the next launch to restore a recipe, add the code to `object_bound` and skip the synthetic observations used for later promotion. The numeric helper above demonstrates the risk. A reuse experiment must recover equivalent guarded training evidence or decline restoration when that evidence is missing. Keep the two-short-then-large sequence as a regression check.

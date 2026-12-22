# Grouping script and shared stencil records

December 20, 2026. Private candidate on [deferred recipe reuse](NATIVE-DEFERRED-RECIPES-2026-12-20.md). TrainReach remains the verified release.

## Mechanism

The ordinary runner wrote each script-local recipe independently and then flushed a group of shared recipes. Eight completed list functions produced nine protected writes on first launch and eight protected opens on repeat. The two lookup paths serve different needs. A local record is bound to the script directory and exact code. A shared version can follow the same lowering across scripts.

The candidate stages local payloads in the existing protected record store under a distinct script key that includes the original full recipe key. It retains both lookup paths, the 16-entry and 512 KiB group limits, existing validation of live bindings and independent per-installation buffers. A local payload above 240 KiB or a runner without a shared store uses the individual publisher. An older individual entry remains readable with its original key. The loader reads the current file at each path and reuses a decoded group only when its content fingerprint matches. A valid group missing the requested script key declines.

Atomic path replacement can update an individual entry. Hard links share storage, so modifying a linked file in place can damage multiple paths. Grouping increases this exposure for local recipes. On volumes without hard links each alias is a complete copy. Larger groups can also increase bytes read per lookup. These are reasons to check actual deployment costs and recovery.

## Failure handling

A blocked script directory initially [prevented shared publication](../.cache/publishcost/group/unwritable.log). After addressing that case, [partial write tests](../.cache/publishcost/group/partial.log) exposed the same issue after opening a file. The publisher now starts with the first destination that accepts a complete temporary record. Both the primary writer and the copy fallback check for incomplete writes before replacement and clean up their own failed temporary files. The same sealed bytes can serve another destination.

## Verification

* [38 focused checks](../.cache/publishcost/group/test-stack-gl39hbk8.log) passed. Cases cover independent replacement, group limits, short and failed writes, unavailable hard links, blocked directories, legacy records, script and code mismatches, prior range sampling and monitoring.
* [Parent](../.cache/publishcost/group/stack-668268-trace.json) and [candidate](../.cache/publishcost/group/stack-gl39hbk8-trace.json) each matched stock Python on seven scripts across first and repeat launches. Protected writes fell from 23 to 7 and repeat opens from 17 to 7. These are adapter calls. The file paths still need independent lookups. The eight-function case retained eight local paths and eight shared paths on one file. All eight functions completed natively on repeat. A deferred range still deferred and a method still reported 72 layout hits.
* [Ten recovery launches](../.cache/publishcost/group/recovery.json) used the real bundled adapter. The legacy test kept the runner search path stable and removed the shared copy from lookup before restoration. The candidate read the parent's individual record. A truncated file and a complete record from another script each caused a miss, then successful reuse after repair. Removing the local path allowed a valid shared hit.
* The [runner harness](../.cache/publishcost/group/inside.py) intercepted timer and compiler requests, with LLVM disabled. The process checks used isolated bytecode overlays on the bundled TrainReach interpreter. A native function hit, a layout hit, a worker request and a resident process remain separate observations. No worker publication or standalone residency was measured.

## Whole-process smoke results

Milliseconds per launch, first / repeat. [Two alternating orders](../.cache/publishcost/group/pairs.json) per overlay, one observation per position for each direct Python control. The overlays include the harness and statistics. The script output and runtime counters excluding timing agreed between overlays.

| Script | Stock | Bundled | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| One list function | 111.40 / 27.40 | 41.32 / 28.60 | 65.52 / 53.91 | 69.56 / 55.53 |
| Dictionary and list functions | 27.55 / 27.30 | 33.23 / 29.24 | 58.12 / 64.67 | 64.60 / 58.65 |
| Eight list functions | 42.39 / 27.57 | 28.42 / 26.28 | 68.90 / 73.79 | 66.96 / 63.86 |

The eight-function repeat runner interval fell from 29.93 to 10.74 ms. Its whole-process median fell by 9.93 ms. One function regressed both ways and the mixed case regressed cold. Both direct Python controls won every repeat comparison. The single stock cold observation of 111.40 ms and [earlier large pauses](../.cache/publishcost/group/initial-pairs.json) illustrate scheduling noise during gaming. The operation counts are more reliable than timing here. Keep the candidate provisional.

## Replay

[group.patch](../.cache/publishcost/group.patch) SHA-256 `0195b68e6f382694a8e5d4f9a24d936ab4d62240170f55b59d99ca62f859d2a3` follows reuse.patch on stack-668268. [File manifest](../.cache/publishcost/group.json) and [replay](../.cache/publishcost/groupstack.py) cover changes to the runner, training, stencil cache and grouped stencil tests. [36 patches and 61 paths](../.cache/publishcost/group/replay.log) matched in stack-gl39hbk8. Replays now allocate a fresh temporary directory to avoid process ID reuse. Artifacts under the cache are local and outside source control.

Use the new replay name with [tests.py](../.cache/publishcost/group/tests.py), [trace.py](../.cache/publishcost/group/trace.py), [recovery.py](../.cache/publishcost/group/recovery.py) and [pairs.py](../.cache/publishcost/group/pairs.py), one at a time. The parent for recovery and timings is stack-668268.

When resource limits lift, recheck claims, verify the corrected Whole 46 dictionary entries first, then exercise real script, stencil and typed-cache publication. Include cross-process repair, local replacement, dependency changes, larger groups, copy-only storage, worker drain, cold and repeat costs against stock, bundled Python and prior packages. Investigate storing identical local and shared operands only once within a group while preserving the exact script key and the different binding requirements.

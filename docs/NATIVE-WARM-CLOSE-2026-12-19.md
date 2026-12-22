# Releasing automatic warm sessions before interpreter shutdown

December 19, 2026 · Windows x64 · CPython 3.14.4

[Warmclose](../.cache/warmclose/final/recompyler-0.2.0-win-amd64.zip) follows [listexit](NATIVE-LIST-EXTENTS-2026-12-19.md). ZIP SHA-256 `d69b2a223e0394cdbce2b63af97cd420614cf7e5051c9b138795e35ed4525410`.

## Locating the cost

With all seven entries excluded on one external tree program, opening the pack had [cost 5.82 ms](../.cache/listexit/empty.log) more through exit than bypassing it. Delivery alone took under 0.5 ms. The [phase experiment](../.cache/callphases/clockphase.py) used the Windows performance counter in both parent and child. That separates time before the first user timestamp, setup, computation, reporting and the remaining time until process exit. A GC callback measured collection inside the script. These are instrumented copies.

In the [flat control](../.cache/callphases/clockphase.log), requesting an open pack with all entries excluded took 22.50 ms after the script's last timestamp. Removing only the finder still took 20.76 ms. Closing the session took 17.22 ms, close to bypass at 17.31 ms. The corresponding recursive control measured 11.72, 12.42, 10.44 and 8.88 ms. The initial recursive fixture had no published entries. Both final controls include a separate checksum to ensure a trained pack is present.

A [second experiment](../.cache/callphases/exit.log) registered the existing close method with the interpreter's exit handlers. With all entries excluded, the median shutdown interval dropped from 26.83 to 18.79 ms on the tree, 21.65 to 15.49 ms on the flat control and 11.46 to 8.85 ms on the recursive control. The full tree still delivered 104,525 [native completions](../.cache/callphases/exit-tree/end.log).

## Ownership and ordering

The [runner](../src/_recompyler_run.py) now registers the bound close method as soon as it opens a trained pack. The [native session](../src/recompyler/ir/_typed_warm.h) already owns finder removal, watcher cleanup and handle release. Its watcher retains main globals through interpreter state. Simply removing the finder cannot clear those references. Explicit close remains idempotent. Layout-only launches keep their own cleanup.

The [host regression](../tests/test_launch_setup.py) registers a host handler before launching the script and an application handler inside the script. On listexit the application still used a trained function but the host found the session active. Both checks [failed before the change](../.cache/callphases/red.log) and [passed afterwards](../.cache/callphases/green.log). The runner registers statistics after session cleanup, so statistics run first and include the application handler's second completion. Automatic close time is outside this report.

## Fresh processes with populated caches

The [release comparison](../.cache/warmclose/phases.py) prepared isolated caches and ran 24 rotated and reversed rounds per input. Each round included stock, plain bundled Python and the two automatic launchers. Entry statistics came from separate diagnostic launches. The [table](../.cache/warmclose/clocks.log) shows median milliseconds through exit. The last two columns give the paired median saving over listexit for the full process and for the interval from the last user timestamp through exit.

| Program | Stock | Bundled | Listexit | Warmclose | Process wins | Process saving | Exit saving |
|---|---:|---:|---:|---:|---:|---:|---:|
| Tree | 114.98 | 117.63 | 134.77 | 122.93 | 22/24 | 11.15 | 6.87 |
| Flat builder | 86.37 | 88.73 | 93.44 | 90.80 | 18/24 | 3.85 | 4.59 |
| Recursive builder | 53.41 | 54.38 | 58.19 | 55.87 | 19/24 | 2.79 | 2.71 |
| Imported builder | 71.89 | 75.30 | 89.08 | 90.38 | 12/24 | −0.62 | 0.82 |
| Small checksum | 13.56 | 14.68 | 15.75 | 15.56 | 13/24 | 0.10 | 0.00 |

Shutdown improved in 23 of 24 pairs for each of the first three cases. The independent builders trained the price helper and checksum. Their constructors still ran in Python. The imported case reused a stencil for the price helper and never entered the imported checksum after module initialization. The [tree trace](../.cache/warmclose/clocks-tree/warmclose-warm.log) retained 104,525 completions, 72 deoptimizations and three retired entries. Some of the process differences come from variation outside shutdown. These programs still trailed stock.

## Release verification

The [build](../.cache/warmclose/build.log) passed the isolated portable checks. The [serial audit](../.cache/warmclose/audit.log) matched 477 process outputs, 168 function records and 114 checks. All 98 resident applications kept [identical payloads](../.cache/warmclose/payloads.log). The remaining 61 still required a Python child.

Passed [243 native and manifest tests](../.cache/warmclose/focused.log), [36 warm delivery and packing tests](../.cache/warmclose/warm.log) and [108 serial CLI tests](../.cache/warmclose/typed.log). The concurrent trainers case was excluded for serial execution. The [dispatch replay](../.cache/warmclose/variants.log) matched 32 altered cases. The [callback replay](../.cache/warmclose/callbacks.log) matched 52 cases across the two releases. It included rebinding, changed argument order, errors, different list representations and custom dictionary callbacks.

The [matched compute panel](../.cache/warmclose/matched.log) measured 1.004× listexit, 3.435× stock and 3.497× bundled Python through exit across 12 workloads. There was no clear overall change relative to listexit. Waiting for descendants after one initial launch per program took 6.84 seconds versus 6.83 seconds previously.

Across nine external applications the [two launch orders](../.cache/warmclose/combined.log) measured 0.998× listexit cold and 1.005× prepared. Relative to stock the ratios were 0.901× and 0.993×. Against plain bundled Python they were 0.870× and 0.958×. Waiting for descendants totaled 79.53 seconds for 108 cold launches versus 80.05 seconds on listexit. The shutdown improvement is concentrated in the programs that keep large structures in the main module.

## Identity issue found during follow-up

Keep this build for isolated comparisons. The [additional identity probe](../.cache/callphases/warmidentity.log) found 13 incorrect results across 23 cases that select one of two objects with positional min or max. The [previous release](../.cache/callphases/oldidentity.log) had the same failures. The numeric stencil chose the correct value but boxed it again. The original application audit cannot detect this loss of object identity. See the [selection follow-up](NATIVE-SCALAR-SELECTION-2026-12-19.md) for the correction.


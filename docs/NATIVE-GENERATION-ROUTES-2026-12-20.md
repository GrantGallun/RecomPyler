# Keeping the warm route with its cache generation

December 20, 2026. Private follow-up to [foreground watches](NATIVE-FOREGROUND-WATCHES-2026-12-20.md). [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) remains the verified release.

## Failure and change

The cache directory is stable across changes to a script at the same path. A previous generation could leave a `use-tier0` file in that directory. The foreground publisher consulted it even after rejecting the previous manifest on a source change. This suppressed publication of a new direct layout. The scheduler could also be affected by a different job writing the marker before it won the publication lease.

The [candidate](../.cache/publishcost/route.patch) carries the monitoring decision with the feedback snapshot. Both publishers record the selected route in the same atomic manifest replacement as the checked inputs. A losing job cannot change the winning route. New publications leave existing legacy files alone.

* A new empty pack has seven fields. The first five remain source stamp, generation, module names, dependencies and retry deadline. The sixth is a tuple of pending generator keys, possibly empty. The seventh selects monitor, layouts or passthrough.
* The layouts route requires a matching stamped artifact. A monitored generation can discover new entries without relying on an optional hint. Passthrough can still watch a pending generator. The new record rejects inconsistent names, routes and layout stamps.
* Typed packs retain the original five fields or six with a watch. Old five- and six-field empty packs keep their previous marker and optional hint behavior. Old feedback tasks remain readable. Rebuild with a matching compiler identity before using new artifacts outside this experiment. Older runners do not implement the new empty format.

## Process checks

The [source edit probe](../.cache/publishcost/routeedit.py) used a 16-call reduction that caused the runner to select monitoring itself. It then changed the reduction body and called it 41 times at the same script path. No cache files were manipulated. Stock Python, the bundle and both versions produced 12336 and 59368. Neither revision required a scheduler.

| Version | Second revision, first process | Second revision, repeat | Native hits on repeat |
| --- | ---: | ---: | ---: |
| [Parent](../.cache/publishcost/routeedit-16-stack-123272.log) | 72.826 ms | 55.684 ms | 25 after rediscovery |
| [Candidate](../.cache/publishcost/routeedit-16-stack-619412.log) | 72.634 ms | 49.219 ms | 41 restored |

The second revision took 29.897 and 17.822 ms on stock and bundled Python during the parent sequence, 20.154 and 18.811 ms during the candidate sequence. The [single-line definition](../.cache/publishcost/routeexact-stack-668332.log) used by the added fork test also reached 41 hits on the overlay. In a [separate control](../.cache/publishcost/routeprobe.py) with a seeded monitored generation, a 32-call replacement went from [16 hits](../.cache/publishcost/route-stale-stack-123272.log) to [32 restored](../.cache/publishcost/route-stale-stack-619412.log). The improvement in native reach is reproducible. These single process samples cannot establish a speedup.

The [worker recovery check](../.cache/publishcost/routerecover.py) truncated a layout in its own private cache. Reusing the stencil left the decoder unloaded. The foreground correctly staged a task with monitoring disabled. The real serial scheduler [restored the direct route](../.cache/publishcost/routerecover-stack-619412.log). The next repeat and the first dense input both delivered 37 layout hits. The following process staged 2,195 feedback bytes for dense training. No typed compiler was launched.

## Slow repeat investigation

A watched passthrough process wrapped the Python file and directory checks under its own cache root. The [parent](../.cache/publishcost/route-probe-stack-123272.log) spent 38.6 microseconds checking the generation directory, 17.6 checking rediscovery, 12.7 checking the monitor marker and 9.9 checking for optional layouts. The [candidate](../.cache/publishcost/route-probe-stack-619412.log) retained only the directory and rediscovery checks at 38.4 and 18.8 microseconds. These counts exclude other operations such as opening the manifest and stamping the script.

The earlier tens-of-milliseconds repeat outlier did not recur inside the directory check. Its cause remains unknown. The uninstrumented repeat here took 42.756 ms on the parent and 49.878 ms on the candidate. The route change removes two probes and fixes a stale decision. It does not establish lower end-to-end latency.

## Reproduction and remaining work

The [manifest](../.cache/publishcost/route.json) pins watchonly.patch as parent. SHA-256 of route.patch is `8e6a6acc87e43c730e250e287f99acf12c898a59a0be773b447496d0afa188e2`. [Isolated replay](../.cache/publishcost/routestack.py) verified fourteen patches, 34 final file hashes and Python syntax in stack-668332. The three runtime files were byte-identical to stack-619412 used for the process controls. The final revision added the source edit CLI regression. [63 focused tests passed](../.cache/publishcost/route-stack-668332-tests.log), including legacy reads, conflicting records, both publication paths and a losing monitor request. Five fork tests skipped. The packaged typed CLI and multi-process lease tests were updated but remain deferred.

Probes ran on one idle-priority core with the bundled fork, private Python overlays and JIT off. The adapter intercepted worker launch. The recovery harness ran its empty scheduler after foreground exit. No real concurrency, background drain, worker residency or typed promotion was measured. After gaming limits lift, reconcile claims and hashes, retain the Whole 46 correctness review, check dictionary indexing first and rebuild matching identities serially. Exercise the CLI and competing publishers, old records, automatic JIT, tuning, source reversals, optional hints and late promotion. Compare cold and repeat processes against stock, the bundle, the immediate parent and prior releases under quieter conditions.

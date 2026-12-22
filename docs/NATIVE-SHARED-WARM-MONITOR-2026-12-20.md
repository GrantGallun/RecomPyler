# Shared warm monitoring, December 20

**Decision.** Retain this private candidate for integration testing. The [watch setup parent](NATIVE-WATCH-SETUP-2026-12-20.md) could indefinitely miss growth when a script had both a layout and a watched generator. An external tool using slot 3 or 4 left one slot for layout restoration and none for discovery. [Both configurations failed](../.cache/publishcost/jointwatch-red.log) before the change. With both slots free, the parent took both.

## Implementation and limits

The [candidate](../.cache/publishcost/jointwatch.patch) gives warm restoration and generator observation one monitoring owner. A single module start switches global monitoring off and routes local events. Layout callers retain their original scope restrictions. The generator matcher also scans excluded subtrees to reject duplicate keys. Generator matching completes before its local events are enabled.

The two consumers can target the same code. Layout call resets and retirement preserve the generator's start and resume bits. A generator reaching the heat threshold leaves start events enabled when a polymorphic caller still needs to try another target. Cleanup frees the owned slot once, stages eligible feedback, then releases layout handles. A missing or empty layout leaves standalone observation available. Both slots occupied still means no warm probes.

This covers direct layout restoration with or without trained peers and the standalone warm generator watch. Active Tier-0 training has its own monitor and still competes for slots. The candidate retains the feedback import before application code. It does not solve the whole cost of watch setup.

## Independent checks

The [process probe](../.cache/publishcost/jointwatchcase.py) used a private bytecode overlay on the TrainReach runtime, JIT off, one idle-priority core and a fresh cache per sequence. The external tool occupied its slot on repeat launches only. Each process matched stock and bundled Python stdout. The probe checked slot ownership after shutdown callbacks, intercepted compiler starts and validated the staged entry against the real admission predicates.

| Layout probe | First small, ms | Repeat small, ms | First dense, ms | Dense task |
| --- | ---: | ---: | ---: | --- |
| [Parent, slot 3 occupied](../.cache/publishcost/jointwatch-stack-664552-layout-3.log) | 52.828 | 54.953 | 38.168 | No task or rediscovery marker |
| [Candidate, slot 3 occupied](../.cache/publishcost/jointwatch-stack-665832-layout-3.log) | 56.958 | 45.150 | 34.308 | Resume at 112 |
| [Parent, both free](../.cache/publishcost/jointwatch-stack-664552-layout-free.log) | 64.980 | 44.993 | 44.659 | Resume at 112 |
| [Candidate, both free](../.cache/publishcost/jointwatch-stack-665832-layout-free.log) | 55.449 | 50.094 | 36.335 | Resume at 112 |

All layout repeats and dense launches recorded 35 layout hits and one reused stencil. The 1,913-byte tasks preserved the layout bytes with a new dependency stamp. A [factory control with slot 4 occupied](../.cache/publishcost/jointwatch-stack-665832-factory-4.log) retained passthrough and staged a 1,867-byte task. These are single whole-process samples under gaming limits. The uncontended repeat was slower on the candidate. There is no end-to-end gain established.

A [separate code traversal check](../.cache/publishcost/jointwatchvisits.py) counted code identities, including an excluded coroutine and its nested function. For seven nodes, combined visits fell from 12 to seven. For 132 nodes, they fell from 262 to 132. Single-consumer counts stayed at 130 for layouts and 132 for generator observation on the wide case. With counting removed, the wide combined module execution median over nine in-process executions was [102.4 microseconds before](../.cache/publishcost/jointwatch-stack-664552-visits.log) and [90.6 after](../.cache/publishcost/jointwatch-stack-665832-visits.log). This includes creating the functions. The synthetic case never invokes its layout target.

## Reproducibility and remaining gates

[Manifest](../.cache/publishcost/jointwatch.json) follows watchsetup.patch. SHA-256 of jointwatch.patch is `71e0cc6de0f2acf26ceefc50f78c6b1eb68232d49e304649ace2d2adb358dc5c`. [Replay](../.cache/publishcost/jointwatchstack.py) verified 19 patches and 40 final file hashes with Python syntax checks in stack-665832. [118 checks passed and six skipped](../.cache/publishcost/jointwatch-stack-665832-tests.log) using the [focused harness](../.cache/publishcost/watchsetuptests.py). New cases include either occupied slot, two free slots, a generator switching call targets after hot starts, dense resumes after target retirement, a sparse control and a collision behind a pruned scope.

Recheck claims before integration. Verify the frozen executable with an independent monitoring client and real typed peers. Measure cold and populated-cache processes, compiler starts, background drain, native completions and residency independently. Check the active Tier-0 route separately before extending the shared owner to training.

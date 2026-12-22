# Sharing type evidence for observed loop jumps

December 21, 2026. Private follow-up to [recreated functions](NATIVE-RECREATED-FUNCTIONS-2026-12-21.md). TrainReach remains the verified release.

## What reaches the compiler

A loop can complete inside a native region after only one interpreted iteration. That gives the runner a real hot backward jump. CPython may still have no specialized operations to describe its operand types. The previous runner staged those jobs even when the worker could only publish an empty pack. That pack would close discovery of new typed entries on a later launch.

The [offline replay](../.cache/publishcost/nestedjump/trace.py) ran the worker's module selector and the publisher's entry selector on the 50 captured jobs. A recorder replaced code emission and the final image writer. [46 jobs reached the compiler boundary](../.cache/publishcost/nestedjump/stack-vxi62mkn-trace.json) with identical selected paths, sites and evidence before and after the change. Four had no usable type evidence. For example, the parent function dispatch had no hot site, while its nested work function was selected at constant path (0,) and jump offset 80. A peer with usable hints still selected the whole job.

## Decision and implementation

The [candidate](../.cache/publishcost/nestedjump.patch) moves the existing operation classification into the shared instruction reader. The adaptive module reexports it to the publisher and typed emitter. On CPython 3.14 the new scan uses the unquickened instruction lengths, skipping cache words. Only changed opcodes can carry type evidence. The worker avoids building a complete offset dictionary for unhinted observations. Hinted observations still use the original merge rules.

The foreground runner uses the same scan within its existing bytecode budget and only with the decoder already available. If monitoring is active and all structurally usable observations are jumps with no evidence or hints, the job is deferred. The runner leaves discovery open without writing an empty generation. A start, resume, useful peer, synthetic hint, unknown decoder or malformed input retains the worker path. Existing publication and generator watch decisions remain available for snapshots with no structurally usable entry.

## Verification

* [142 focused tests passed](../.cache/publishcost/nestedjump/test2.log) on the bundled interpreter. [Four new checks failed on the parent](../.cache/publishcost/nestedjump/initial-tests.log). The final tests include parity across every possible opcode byte at both a real operation and an inline cache slot.
* [70 captured profiles with 156 observations](../.cache/publishcost/nestedjump/audit2.log) matched full decoding. The audit retained 58 jobs for the worker, deferred four and left eight eligible for inline publication. Among four example profiles the new scan took 0.48–1.55 microseconds per check versus 4.28–7.75 for building and scanning the full dictionary. These are component medians.
* [28 paired launches across 12 scripts](../.cache/publishcost/nestedjump/stack-vxi62mkn-runs.json) matched stock output, parent completion counts and captured feedback. Worker requests fell from 26 to 14. Four input sequences, including a descending loop and a floating reduction, deferred twice on a single invocation and requested training on a subsequent invocation with three calls. Each sequence used the same private cache across launches. Worker creation and timers were intercepted.
* The [bundled warm loader probe](../.cache/publishcost/nestedjump/lazy.py) registered four captured nested jump locations using the real native adapter. The probe deliberately supplied no executable image. A function with different globals and a call with an empty traversal made no load attempt. Each matching jump [rejected the missing payload once](../.cache/publishcost/nestedjump/warm-decline.log), returned the correct Python value and closed cleanly. This verifies registration and fallback only. Successful image production, linking and native warm execution still require a real build and worker.

## Whole-process smoke timings

Milliseconds, first / repeat in the same cache. [Two alternating orders per overlay](../.cache/publishcost/nestedjump/stack-vxi62mkn-pairs.json) with one direct stock and bundled control per position. Serial idle priority on one core during gaming. The overlays include runner statistics. There was no worker drain or resident session, and repeated runs had no worker-produced pack.

| Workload | Stock | Bundled | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| One nested call | 33.19 / 53.29 | 29.49 / 27.36 | 56.91 / 64.78 | 62.00 / 56.50 |
| Nested call and peer | 60.49 / 28.45 | 189.88 / 30.38 | 62.46 / 84.03 | 63.49 / 60.59 |
| Three nested calls | 28.98 / 26.99 | 29.71 / 28.81 | 57.16 / 63.88 | 55.41 / 55.47 |
| Module function control | 28.66 / 27.30 | 28.43 / 27.00 | 59.75 / 54.52 | 60.81 / 62.99 |

The two cases that avoided requests improved on repeat and regressed cold. The unaffected control regressed in both positions. The bundled cold peer launch was an outlier. The observed request savings are reproducible. These timing samples cannot establish a net release speedup.

## Replay and next work

The [manifest](../.cache/publishcost/nestedjump.json) binds this patch to rebind.patch on stack-tcpst6y6. [Replay](../.cache/publishcost/nestedjump/replay.log) matched 41 patches across 61 paths on stack-vxi62mkn. SHA-256 of nestedjump.patch is `01d427578995b9763726611b4984cdae6921cb0a0e05433433863db7343c11c0`.

Next check exceptional cleanup and larger recursive lowering trees. After gaming, verify the dictionary correction first. Revalidate the frozen decoder, same-cache late promotion, real publication and warm nested jump dispatch. Include worker drain and the cost of leaving discovery open on repeatedly untyped workloads in the integrated comparisons.

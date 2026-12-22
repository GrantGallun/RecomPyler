# Recreated functions and compiler lifetime

December 21, 2026. Private candidate after [wrapper screening](NATIVE-WRAPPER-ADMISSION-2026-12-21.md). TrainReach remains the verified release. No shared production changes or runtime rebuild.

## Why the strategy changed

A new function created by a local definition can share a code object with its predecessor. The runtime reserves one native slot per code. Ordinary whole-function stencils also check the installed function's identity. A second simultaneous installation failed in the bundled runtime. [Closing and restoring the recipe](../.cache/publishcost/rebind/cost.log) reused 117 of 126 machine-code pages but still spent around 8 microseconds per installation on one integer loop. Interpreting 256 iterations took 6.8 microseconds. Retaining the previous owner also delayed page reuse.

The existing [range region](../src/recompyler/ir/_typed_stencil_rt.h) attaches to a code object at a backward jump. Python evaluates the prologue, iterator and first iteration. The runtime checks the live exact range iterator, ownership and accumulator before committing. It requires at least 16 iterations remaining. [Nine independent expressions](../.cache/publishcost/rebind/regions.log) each completed five native regions across fresh function objects and left a three-iteration call in Python. Two polynomial forms used closed evaluation.

## Changes

* Reuse the range bound analysis to choose a single reduction region for a nested function when the live traversal reaches the existing 1,024 backedge budget. Unknown bounds, zero steps, unusual namespaces, changed range bindings and wide or inexact first arguments cannot prove this. Existing indexed and cached opportunities still run first.
* Use the same installer for preferred and fallback regions. On a later large call, the previous function must have died and a replacement region must be proven before releasing its handle. Keep completed feedback. A still-live function keeps its own installation. Subsequent calls to a region guard their own iterators even if their globals differ.
* A completed region establishes a hot jump. It does not establish repeated function starts. Record the lower bound of 16 for that jump, consistent with the runtime's remaining-work test. Without a completion, the next eligible call can resume Python observation. [Captured snapshots](../.cache/publishcost/rebind/stack-tcpst6y6-events.json) show only the observed backward jump for the promoted loop. In the wide failure case, a real Python jump reached the threshold after a native miss. A separate peer kept its own observations.
* Release the recursive lowering closures in a finally block after the outer body returns. Each recursive lowering invocation registers one cleanup for the cycles in its own helpers. No collection is forced. Earlier attempts retained the original function through a closure, making late promotion depend on when cyclic collection happened. [Breaking only the outer recursion](../.cache/publishcost/rebind/lifetime-test.log) still failed both lifetime tests.

## Memory and semantics

[Parent](../.cache/publishcost/rebind/memory-before.log) and [candidate](../.cache/publishcost/rebind/memory-final.log) used the bundled interpreter. Cyclic collection was disabled during ten attempts per expression. Bytes are live allocations measured with Python tracemalloc, excluding process and native memory. Both versions released all source functions after explicit collection in the probe.

| Expression | Parent bytes | Candidate bytes | Functions retained before collection |
| --- | ---: | ---: | ---: |
| Integer recurrence | 456,078 | 27,980 | 10 → 0 |
| Unsupported string expression | 438,538 | 25,024 | 10 → 0 |
| Conditional refusal | 461,850 | 27,024 | 10 → 0 |
| Nested generator sum | 683,666 | 41,224 | 10 → 0 |

Component times varied. The final recurrence median was 142.4 microseconds compared with 119.8 in the parent. The generator median was 182.5 compared with 184.1. These samples establish a lifetime improvement without establishing lower compilation time.

[117 focused tests passed](../.cache/publishcost/rebind/verified.log) on replay, including two real monitoring tests with snapshot interception. [26 scripts](../.cache/publishcost/rebind/stack-tcpst6y6-check.json) matched stock output on both overlays in both positions. Monitoring slots were released and LLVM stayed unloaded. Sixteen scripts gained reported completions. None lost any. The 71-call case went from one to 71 on each launch, beyond the 64-event caller budget. A medium first input followed by two large inputs went from one to three. An initial zero step raised the stock error and two subsequent calls ran native. Controls included rebound globals, a second globals dictionary, a live retained function, a custom index conversion, negative steps, wide arithmetic and a later sibling.

The counters include completed loop regions. A native region still executes its Python prologue and epilogue. The counts do not imply full native calls, worker completion or engine residency. The parent requested training on 24 first and 20 repeat launches. The candidate requested it on 25 in each position. In particular a repeat with one restored hit can now request training again when no worker has published. Medium-only recreated functions still recorded one completion.

## Whole-process smoke timings

Milliseconds per process, first / repeat with private caches. [Two alternating orders](../.cache/publishcost/rebind/stack-tcpst6y6-pairs.json) per overlay and one direct control per position, plus a [separate holdout](../.cache/publishcost/rebind/stack-tcpst6y6-holdout.json). Idle priority, one core, serial execution during gaming. Overlays include the statistics harness. Timer and worker launches were intercepted. Repeated region-only jobs did not have a published warm pack.

| Workload | Stock | Bundled | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Three large traversals | 30.68 / 29.58 | 30.52 / 30.10 | 78.36 / 72.55 | 56.65 / 53.15 |
| Medium then large | 30.34 / 26.24 | 27.79 / 27.15 | 59.69 / 59.61 | 68.89 / 59.41 |
| 17 calls near 8,000 iterations | 35.14 / 31.95 | 33.44 / 30.60 | 63.23 / 62.54 | 60.51 / 55.43 |
| Three medium calls | 28.84 / 26.45 | 28.11 / 28.93 | 62.30 / 59.08 | 70.34 / 57.40 |
| Module function control | 30.70 / 27.33 | 29.24 / 27.32 | 68.09 / 58.00 | 60.24 / 55.29 |
| 37 calls near 38,000 iterations, changed multiplier and modulus | 97.27 / 75.99 | 76.07 / 77.71 | 111.69 / 109.56 | 61.86 / 61.65 |

The holdout completed all 37 regions. The parent completed one function. Both medium cases regressed cold. Direct Python won the five shorter workloads. The [earlier timing pass](../.cache/publishcost/rebind/stack-_4b2vyvh-pairs.json) also regressed cold on three large traversals. Treat these results as directional. The frozen launcher, worker cost, publication and warm execution remain open.

## Replay and next steps

[Patch](../.cache/publishcost/rebind.patch) SHA-256 `39e21377f25afcd113f92bb4f079800b78d268cfc59b5f98cd0cd117069f9bca` follows wrappers.patch on stack-lkrd7_od. The [manifest](../.cache/publishcost/rebind.json) and [replay](../.cache/publishcost/rebind/replay.log) cover 40 patches and 61 paths on stack-tcpst6y6.

Next check whether the worker consumes the observed nested jump through a parent function that stays in Python and whether warm restoration preserves the code-scoped benefit. Review cleanup after exceptional lowering and repeated compilation of larger helper trees. Once gaming limits lift, verify corrected dictionary indices first, then run the integrated release gates including real worker drain and cold, populated-cache and resident comparisons.

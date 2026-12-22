# Why six programs still launch Python

December 21, 2026 · Verified release [Proof59](NATIVE-SET-ORDER-2026-12-21.md) · Iter60 investigation only

## Coverage and value

The [Callguard panel](../.cache/callguard/all_apps.json) had 98 resident programs. [Proof59](../.cache/proof59/all_apps.json) has 153 using the same 159 IDs. The last addition was pidigits in [Wide55b](NATIVE-WIDE-ITERATORS-2026-12-21.md). Stream56, Depth57, Sets58 and Proof59 added no further resident programs to that panel. A warm hosted function can complete thousands of times while its application still needs a child process.

[One fresh cache and three repeats per executable](../.cache/iter60/six.py) on each remaining pinned source verified all 72 outputs. This is a short diagnostic on the shared machine. The first three timing columns show median repeat foreground milliseconds with ordinary invocation. The last column shows the single first-launch descendant wait after Proof59 exited. [Raw data](../.cache/iter60/six.json) and [summary](../.cache/iter60/six.log) are local.

| Program | Stock | Bundled | Proof59 | First drain |
| --- | ---: | ---: | ---: | ---: |
| Barnes–Hut | 42.63 | 34.98 | 45.10 | 2693 |
| DeltaBlue | 27.61 | 26.23 | 29.52 | 3580 |
| Meteor | 82.75 | 87.29 | 90.27 | 1504 |
| Richards | 47.57 | 38.47 | 43.37 | <1 |
| SciMark FFT | 69.13 | 65.96 | 28.09 | 1039 |
| Widgets | 59.38 | 45.60 | 53.04 | 270 |

Four launches of each program, including serial drain, totaled 1.38 s stock, 1.27 s bundled and 10.31 s Proof59. This is the total work window under the serial protocol. A user waiting for foreground output does not pay that entire wait. Only FFT beat both interpreters on repeat. Do not extrapolate this difficult subset to the full corpus.

## Observed refusal points

The [installed planner](../.cache/iter60/remaining.log) and [driver trace](../.cache/iter60/frontier.log) identify early rejections. These are not complete requirements for coverage.

* Barnes–Hut and Richards introduce constants before classes. The driver rejects Point and Packet as observable statements. Richards also fails Packet layout analysis. Their live programs manipulate linked mutable state.
* DeltaBlue's OrderedCollection inherits from list. The record proof accepts only plain classes with no base or object as sole base.
* Meteor's bisect import is unsupported before the set pass. Its recursive search still needs ordered solutions, nested state and output.
* The FFT fixture references Array2D through an unused registration table. Dropping only unreferenced functions and classes leaves that reference. An [offline diagnostic](../.cache/iter60/slice.log) excluding unreferenced assignments too reduced the lexical group from 23 to seven and shifted the refusal to Random. The diagnostic did not execute modified code or establish safe elimination. Class initialization, mutable floating arrays and exact output remain relevant.
* Widgets imports dataclasses, enum and typing. Record construction, enum iteration, grouping and sorting also need full semantics.

## Isolated experiment

[Exit tracing](../.cache/iter60/exits.log) attributed 48 and 32 repeated failures on two independent programs to GET_ITER and FOR_ITER. [Snapshot replay](../.cache/iter60/inspectplan.log) showed a byte iterator assumption at the inner loop. A [diagnostic prototype](../.cache/iter60/trialexits.log) let a guarded exact set iterator feed the byte-valued integer consumer. Both warm examples recorded one completion and zero deoptimizations. Initial drain was still over 300 ms on each, and no additional pinned application has been established. The trial has logging, lacks mixed-element, ownership and callback verification and is not a release. Keep it isolated.

## Priorities

Use an unchanged pinned source as a release target. Pair each traced blocker with independent variants and preserve all guards for effects, mutation, callbacks and imports. First investigate the shared top-level declaration and initialization problem across Barnes–Hut, Richards and FFT. Verify how far each complete program gets before promoting a change. Measure time to first output, repeat, background work and worker reuse independently. Do not promote a new pass solely for a gain on an independent example.

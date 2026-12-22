# Ordered class state and inherited class methods

December 21, 2026 · Windows x64 · Classes67 from [Share66](NATIVE-SHARED-BODIES-2026-12-21.md)

## Compiler changes

The [source planner](../tools/_native_run.py) recognizes a [bare classmethod decorator](../src/recompyler/_native_tree.py) as a candidate. It still excludes other decorators from record planning. [Class construction](../src/recompyler/_native_numeric.py) shares declaration order, default checks and single-inheritance validation with numeric modules. The [graph compiler](../src/recompyler/_native_graphs.py) also checks the actual class and module namespaces before accepting builtin classmethod lookup. User decorators are never evaluated by the planner.

The [record compiler](../src/recompyler/_native_records.py) uses its existing hierarchy lookup for ordinary methods and class methods. An inherited class method receives the class through which it was retrieved. An instance call checks the record tag and binds the actual class, including subclasses that inherit the same method body but have different attributes. The class argument is a compile-time binding and cannot escape as a scalar or be reassigned.

Supported class data has its own storage. Reading it copies the current scalar or reference, so later argument evaluation and later output expressions can rebind the original cell while preserving the earlier result. A copied record reference still aliases its object. Explicit reads through an instance's class dispatch on the tag. Ordinary instance reads can use class lookup when instance stores cannot shadow the field. A subsequent conflicting store declines the proof.

An existing class cell permits writes of the same proven kind. A new binding, including a subclass override of an inherited value, requires an unconditional module assignment. The class binding generation participates in shared body selection so a later override cannot reuse an earlier lookup. A method that conditionally creates a new override still needs Python. Other limits include custom descriptors, replacement of methods, classmethod recursion and arbitrary class bodies. No new runtime helpers, instruction identifiers or ordinary admission rules are needed.

## Validation

[23 focused tests](../tests/test_native_class_state.py) cover subclass and instance dispatch, class-based construction, snapshots across mutations, reference aliases, an empty instance layout, changing bindings between shared call sites, replay before output and refusals. The [generated matrix](../.cache/classes67/cases.py) compared 128 programs on stock Python and fresh and isolated native launches. The [27 pinned plans or refusals](../.cache/classes67/payloads.log) containing class and attribute syntax stayed byte-identical.

[Six fallback controls](../.cache/classes67/negative.log) remained outside native execution twice with matching stdout, exit status and exception type where applicable. The [serial audit](../.cache/classes67/audit.log) matched 477 outputs, 168 function records and 114 checks against Share66. All [37 opcode cases](../.cache/classes67/opcodes.log) retained reuse. [Archive verification](../.cache/classes67/verify.log) matched 2,297 files in the extracted tree, with 28 additional bytecode caches.

## Whole-process results

These [four independent programs](../.cache/classes67/benchmarks.py) are outside the pinned 159. The worker went from five child routes on Share66 to child, native and three reuses on Classes67. The [timings](../.cache/classes67/summarize.log) below are median foreground milliseconds for fresh / populated caches in separate processes across eight rotating orders. Both compiler releases used explicit `run --native`. The last column includes background drain across the pair, measured per pair before taking medians.

| Program | Stock | Bundled | Share66 | Classes67 | Pair including drain, Share66 → Classes67 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Dispatch | 37.75 / 37.60 | 36.68 / 36.29 | 48.51 / 43.74 | 20.13 / 5.13 | 376.18 → 25.34 |
| Rebinding | 84.54 / 82.39 | 81.57 / 81.39 | 97.49 / 85.29 | 20.24 / 5.07 | 357.85 → 25.39 |
| References | 33.79 / 33.25 | 32.03 / 31.96 | 46.58 / 35.51 | 21.02 / 5.70 | 397.87 → 26.98 |
| Inheritance | 47.39 / 47.23 | 47.32 / 47.07 | 61.03 / 51.58 | 19.40 / 4.71 | 353.52 → 24.16 |

All 32 paired comparisons against Share66 improved in each phase. A [separate cumulative comparison](../.cache/classes67/crossover.log) beat both Python builds at launch one and through launch four. The four existing native controls had mixed results against Share66. Barnes–Hut and the two smaller method workloads still lost cold to stock. The fallback control also lost on repeat. Ordinary execution showed no consistent improvement across two orders. In particular the new programs still spent roughly 175–315 ms draining background work across the ordinary pair. These results do not establish a panel-wide speedup.

The [staged](../.cache/classes67/stage.log) and [shared](../.cache/classes67/shared.log) suites passed 1,625 selected tests each. All 311 release inputs and the new test matched after [integration](../.cache/classes67/applied.log). The three generated files retained the Admit64 hashes. In four additional rotating orders on the integrated release, the four new programs beat Share66 in all 16 comparisons per phase. Their repeat medians in table order were 5.16, 5.10, 5.90 and 4.81 ms.

[Classes67 ZIP](../.cache/classes67/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `6690bf9c2a7c29970984d491915995ae25c11de9e921b6bc8e04f56133bcb2c4`. The working tree contains uncommitted changes. Use the verified archive and [input manifest](../.cache/classes67/accepted.json) to identify the release.

## What is still missing

The pinned worker count remains **156/159**. All 98 residents of the original Callguard release are retained. This metric requires worker reuse and says nothing about ordinary launch latency or complete independence from Python.

* [DeltaBlue](../.cache/parity-1215/fixtures/deltablue.py) now reaches construction of the first strength object in the [graph compiler probe](../.cache/classes67/probe.log). A string label is the first rejected argument. The [stock trace](../.cache/classes67/residual.log) at size 100 saw seven strength labels and 1,515 variable labels. The only syntactic read of `.name` is in a representation method that never ran at sizes 5, 20, 100 or 155. The trace saw 20 calls to the instance method `Strength.next_weaker` at size 100. Its dictionary of class attributes is another operation to check. Both integer and floating-point values flow through the same field. At size 100 there were 11,445 integer pairs and 165 float/integer pairs on return from the scale operation. The repeatedly rebound global planner also needs support.
* [Meteor](../.cache/parity-1215/fixtures/meteor.py) combines imported bisection, recursive search, immutable sets, ordered string insertion and a check of the solution list.
* [Widgets](../.cache/parity-1215/fixtures/widgets.py) relies on enum and dataclass definitions, nested comprehensions over records, dictionary lookups that can miss, tuple ordering and hashing.

The next experiment should measure how far the actual DeltaBlue source gets when private text fields can be proven unread. Restrict any optimization to exact types with non-escaping storage, preserve evaluation and possible formatting exceptions, and test readback, aliasing, failing conversion and fallback. A trace alone cannot justify erasing a field or method. Recheck the next refusal on the original program before investing in another release. If the remaining work cannot deliver broader wins, ordinary launch and background costs deserve priority.

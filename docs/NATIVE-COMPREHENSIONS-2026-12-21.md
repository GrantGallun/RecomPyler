# Guarded declarations and native collection comprehensions

December 21, 2026 · Windows x64 · Comprehend71 from [Nested70](NATIVE-NESTED-2026-12-21.md)

**158 of 159 applications now stay resident after planning.** [Widgets](../.cache/parity-1215/fixtures/widgets.py) gained native execution. [Meteor](../.cache/parity-1215/fixtures/meteor.py) is the only remaining child-only application. [Portable release](../.cache/comprehend71r/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `ebb0b21fbfa2c713256868f04d1cc56dc8451e84a586ff9d28a08e171e597260`.

## What the compiler proves

The [source-only planner](../tools/_native_run.py) stops at an unproved standard import. With the executable's import environment available, [declaration normalization](../src/recompyler/_native_declarations.py) now admits a narrow set of direct imports from dataclasses, enum and typing. Positional data records have no defaults, factories or inheritance. Simple enum values have distinct exact integer payloads and stay in their own comparison domain. A field annotation can suggest a forward read kind. Constructors and other stores must prove the same kind independently. The accepted operations cannot call generated record equality or representation methods. The original source is compiled for validation and stays available for replay.

The [release builder](../tools/build_release.py) binds the provider source list to the launcher ABI. The [linker](../src/recompyler/_native_link.py) checks standard origins and rejects conflicting local files and packages. It records top-level module names, including indirect imports, as one absence dependency. [Native lookup](../tools/native_dependencies.h) rechecks those names in the current script directory before every disk or resident hit. The [standalone controls](../.cache/comprehend71r/shadow.json) exercise ten shadows and moving identical input to a different directory. The [worker tests](../tests/test_native_comprehensions.py) include local modules present before planning and arriving after reuse.

[Collection lowering](../src/recompyler/_native_comprehensions.py) uses the private record heap, shared call bodies, slot allocator and existing CPython integer and nested tuple hash helpers. Plain classes without imports use this path too. Comprehension target bindings stay private, filters keep their order, and `any` stops at the first true item. Integer-key maps retain evaluated values and scan backward so the last value wins. Missing subscriptions replay. Optional reference lookups can return None. Fixed-width numeric tuple rows sort stably by moving references. Slices use positive strides and a fresh list.

For a repeated nested tuple hash, an unused induction variable alone cannot justify reuse. The emitter evaluates the first nonempty iteration at run time, records the prior heap boundary and guards every array store in the repeated computation. A write into an older object replays the original script. The accepted subset excludes global and class rebinding and other observable effects. Shared method bodies used under this guard are distinct from setup calls. Empty iteration skips the body. The outer hash still consumes every repetition. No program output is evaluated by the planner.

## Whole-process comparison

[Six rotating orders](../.cache/comprehend71r/timing.json) per input. Each pair uses a new cache and then reuses it. Values are median foreground milliseconds, fresh / repeat. Both releases use explicit `run --native`. The last column includes descendant drain for both launches and shows the median paired total. These figures do not measure default launch policy.

| Program | Stock | Bundled | Nested70 | Comprehend71 | Pair with drain, Nested70 → Comprehend71 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Widgets | 56.88 / 56.13 | 46.68 / 49.08 | 63.02 / 48.88 | 37.60 / 7.30 | 373.06 → 45.02 |
| Independent queue | 66.27 / 65.55 | 57.36 / 57.36 | 72.95 / 63.99 | 36.50 / 7.18 | 497.05 → 43.90 |
| Short queue | 41.23 / 39.55 | 32.08 / 29.28 | 38.41 / 37.32 | 35.21 / 6.12 | 75.86 → 41.33 |
| Plain class, 87 rows | 14.47 / 14.06 | 13.56 / 12.93 | 28.05 / 19.06 | 24.07 / 4.48 | 336.15 → 28.82 |
| Plain class, 750 rows | 14.68 / 14.32 | 13.02 / 13.29 | 28.14 / 19.85 | 24.75 / 4.70 | 341.34 → 29.50 |
| DeltaBlue | 26.34 / 26.28 | 25.09 / 24.96 | 65.57 / 7.62 | 64.84 / 7.33 | 73.25 → 72.49 |
| Richards | 38.64 / 38.66 | 40.46 / 37.80 | 33.36 / 7.73 | 31.78 / 7.63 | 41.15 → 39.65 |

All five new workloads improved against Nested70 in each fresh and repeat comparison. Stock still won the plain-class first launches. The [separate worker trials](../.cache/comprehend71r/timing.log) on Widgets changed from five children to one child, one native request and three reuses. First request, second request and steady median were 70.41 / 66.55 / 66.69 ms before and 53.41 / 4.59 / 0.93 ms after. The first worker request still uses Python. The [explicit launch check](../.cache/comprehend71r/check.log) verified 885 instructions and identical output including a cached repeat with only the executable available. The plan occupies 59 slots.

## Release evidence

- The [serial audit](../.cache/comprehend71r/audit.log) matched all 477 outputs, preserved all 168 function records and passed 114 checks. [37 opcode cases](../.cache/comprehend71r/opcodes.json) retained reuse. No other [worker routes](../.cache/comprehend71r/all_apps.json) changed.
- [86 differential cases](../.cache/comprehend71r/positive.json) matched stock on fresh native execution and isolated repeats. These include 40 independent queue variants, 18 ordinary-class sorts, 20 modified input sizes and eight duplicate-key variants. The pinned source was unchanged.
- [Staged](../.cache/comprehend71r/stage.log) and [integrated](../.cache/comprehend71r/shared.log) suites each passed 1,280 tests covering declarations, negative paths, owner mutation, imports, decimal, buffers, lists, shared calls and the worker. A [separate rerun](../.cache/comprehend71r/retry.log) of the 38 previously failing isolated tests under normal paths gave the same 27 passes and 11 failures as [Nested70](../.cache/nested70s/sstock.log). Those pre-existing failures remain open.
- [314 release inputs](../.cache/comprehend71r/source-state.json) and the new test matched after integration. [2,303 archive files](../.cache/comprehend71r/verify.log) matched extraction. The two new modules and their bytecode were the only [added members](../.cache/comprehend71r/members.log). Keep [the patch](../.cache/comprehend71r/comprehend.patch), [previous sources](../.cache/comprehend71r/previous.zip) and Frame69's shared adapter files. Exclude the earlier exploratory build in `.cache/comprehend71`.

## Integrated comparison and remaining work

[Four more orders](../.cache/comprehend71r/post.json) after integration reproduced the improvement. Stock / bundled / Nested70 / Comprehend71 fresh medians on Widgets were 57.73 / 47.45 / 62.67 / 38.68 ms. Repeats were 55.64 / 45.05 / 49.07 / 7.22 ms. Resident reuse was 0.95 ms. The independent queue improved from 75.92 to 37.45 ms fresh and from 63.13 to 7.54 ms on repeat. The short queue and plain class again improved on both measures against Nested70.

Current limits include linear map lookup, quadratic insertion sort, one generator clause per comprehension and conservative import checks. The next application requires ordered integer set operations, exact arithmetic on mixed integral inputs, local nested lists, function defaults and recursion, bisect, string construction and ordered output. Verify how much time Meteor spends in setup versus search before choosing new lowering work. Preserve set order wherever observable. Never use the supplied expected solutions to construct a result.

A [diagnostic split](../.cache/comprehend71r/meteor.py) retained the original driver statements and timed each top-level call with its original recursive implementation restored. [Twelve samples per interpreter](../.cache/comprehend71r/meteor.json) after warmup put search at 63.31 ms stock and 67.46 ms bundled. The three setup medians sum to 3.47 and 3.64 ms. Both produced the original 3,242-byte output. Search accounts for roughly 95% of measured function time. Prioritize recursive execution and immutable set operations. These timings exclude launch, parsing and output and are diagnostic only.

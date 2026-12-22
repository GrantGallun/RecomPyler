# Interpreter-free applications and local libraries

December 17, 2026. Windows x64 portable launcher with CPython 3.14.4 for planning and fallback. [Usage and isolation](NATIVE-ENGINE.md).

## What changed

The resident engine and one-shot launcher use the same entry compiler. A simple direct call keeps its original entry. Other eligible drivers become ordinary compiler inputs with checked argument slots. Setup expressions, nested calls, branches, loops, positional-equivalent keyword arguments and a single terminal print can now compose. Only closed stateless classes with unobservable receivers qualify for method elimination. Binary64 hexadecimal output uses the exact fraction and exponent bits at the print boundary. It does not implement arbitrary string operations.

The local linker handles ordinary declaration-only source modules, numeric constants, empty or docstring-only packages, direct and aliased imports, transitive relative imports and fixed calls. It validates declarations and resolves each helper in its own global scope. It never executes a package to discover an optimization. The launcher's new import checks require PYTHONNOUSERSITE=1. On this host the default user site installed extra import finders. Python fallback can create matching bytecode that subsequently disqualifies the source graph. The examples set PYTHONDONTWRITEBYTECODE=1 on a clean source tree.

An authenticated manifest names all dependencies relative to the driver. A separately authenticated plan binds the driver and ABI, the manifest and each file digest in order. Both launch modes check import winners and source contents on each request. Resident versions with the same manifest can share that check within one request. Edits can require planning the whole linked program again. Existing per-function pack reuse is separate. No source-only negative decision is cached for unresolved local imports.

## Evidence

One worker ran the 159 source-verified applications three times each with an empty initial cache. All 477 output hashes and return codes matched. The previous 13 fully native cases stayed native. Thirteen more went through planning, native admission and resident reuse, bringing the total to 26. The other 133 still needed children. Two separate diagnostic passes reported at least one native hit in 130 then 129 of those children. The independent profile and native audit matched the previous 168 function records and all 114 checks. The application set contains no local-package cases, so those 13 gains measure driver, method and output changes only.

Separate integration tests use identical drivers with different dependencies, moved trees, same-size edits with restored timestamps, reverts, package shadowing, changes to empty initializers, import effects, missing modules, argument failures, cross-module keywords, competing bytecode and extension modules, and workers and one-shot launchers without a Python runtime. A bare worker alternated six copies of the supplied example with distinct transitive constants for 3,000 checked resident requests. Its Windows handle count was 71 before and after. A separate four-environment check verified native admission, Python argument fallback and the effects of bytecode creation and user-site settings.

Test groups passed 417 native and protocol tests, 189 session tests and 106 CLI tests. The allocator-debug compiler selection passed 1,206 tests and 20 subtests, with one existing code-assignment deprecation warning and seven optional tracking skips. The write-watch build passed 317 tests including those seven. These groups overlap. Both existing pack probes kept the 6/0/2/0 lowering counts on initial build, relocation, edit and revert. C and D each detected 100 same-timestamp edits. The ZIP passed CRC verification and 13 key files matched the working tree or staged binary byte for byte.

## Warm-call latency

Compare the previous portable engine to this build using the same client, one worker and separate empty cache per build, with user-site packages and bytecode writes disabled. After three untimed calls per case per worker, alternate order for 24 pairs. Each timed request includes IPC, validation and output capture. Check all outputs against the bundled Python interpreter. The two control cases keep their previous routes. Numbers are local medians in milliseconds. They exclude worker startup and cold planning.

| Application | Previous | Current | Faster pairs | Route change |
| --- | ---: | ---: | ---: | --- |
| sum.py | 0.1106 | 0.1089 | 19/24 | resident both |
| calibrate.py | 35.6461 | 0.3948 | 24/24 | child to resident |
| entry_range_plain.py | 34.5285 | 0.3994 | 24/24 | child to resident |
| entry_range_bound.py | 32.2144 | 0.4008 | 24/24 | child to resident |
| entry_float_plain.py | 33.9614 | 1.3228 | 24/24 | child to resident |
| long.py | 39.7030 | 5.3576 | 24/24 | child to resident |
| pressure.py | 37.0547 | 4.4671 | 24/24 | child to resident |
| effect.py | 31.0188 | 30.0177 | 14/24 | child both |

The large differences include the cost of avoiding a Python child. These measurements do not establish a general speedup for scripts that still require one.

## Remaining coverage

First rejection in the 133 child cases, measured by tracing the planner. Further limitations can lie behind the first one.

| Condition | Count |
| --- | ---: |
| Unsupported function names, flags, exception handling or closures | 37 |
| Statements outside the driver's safe subset, often interleaved setup and definitions | 35 |
| Unsupported driver scopes, including generator expressions | 23 |
| Typed lowering declined | 20 |
| Array construction or binding | 7 |
| Import requirements | 6 |
| Output shape, function signature or record layout | 5 |

The next shared targets are immutable sequence construction and consumption and proving when definitions can move past setup without changing evaluation order. The current path still needs Python for first planning, arbitrary module initialization, dynamic dispatch, unsupported operations and failed guards. The worker isolates invocation state for trusted jobs and shares OS resources with its children.

Local evidence in `.cache/expand` includes `all_apps.json`, `declines.json`, `mixed.log`, `graph_soak.log`, `paired.json`, `audit.log`, `iso.log`, `normal.log` and the test group logs. The comparison build is in `.cache/engine/final`. The new portable build is in `.cache/expand/final`.

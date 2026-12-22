# Persistent native worker measurements

December 17, 2026. Windows x64 portable build in `.cache/engine/final`. Read the [usage and protocol guide](NATIVE-ENGINE.md) for the execution contract and limits.

## Three distinct routes through the runtime

The existing [native entry](../tools/native_run.h) can now retain a verified plan, its executable pages, recursive call descriptors, vector schedules and lazily emitted vector kernels in a private worker. The one-shot launcher uses the same verification, binding and execution paths with a disposable image. Source bytes and the compiler ABI select a plan. Each invocation still binds arguments and owns its memory. The worker never shares a Python heap across applications.

The [worker](../tools/native_engine.h) uses a 16-entry least recently used cache for verified native plans and verified declines. A cold request can launch a planner child which executes the application once. A later request admits the protected plan and builds the resident image. A hit skips disk plan loading, decryption, instruction decoding, fusion, patching and executable allocation. It still reads and hashes the source. A missing or corrupt disk record requires fresh verification in a new worker. A valid resident plan remains bound to its original input even if the disk cache is later deleted.

A failed argument guard or unsupported application runs in a [new child process](../tools/native_child.h) with private handles and a per-request Windows job. In a first experiment, known declines went directly to plain Python. This bypassed accelerated regions in mixed programs. The shipped version enables the shared foreground optimizer and existing warm packs in eligible children. It suppresses detached feedback publication because child descendants terminate with the job. Environment settings that disable native launch retain ordinary Python startup. This is state isolation for trusted workloads, not a sandbox for hostile code.

## Full application coverage

A single worker processed 159 previously recorded scripts, each three consecutive times. All 477 results matched the expected stdout SHA-256 and exit status. The driver checked the exact script SHA-256 before execution. It made no assertion about which workloads should be eligible.

- 13 scripts used the planning child first, then native execution and then the same resident image.
- 146 scripts required children on all three calls. In a separate two-pass diagnostic run of these 146 scripts, 143 reported positive native hits on the first pass and 142 on the second. All 292 instrumented outputs matched. A native hit can represent only part of the application.
- The independent compiler audit matched all 168 function records against the previous portable build. All 114 checks passed. This measures the compiler's native coverage separately from complete application residency.
- In isolated compilation probes, the original build, move, edit and revert still required 6, 0, 2 and 0 lowerings and emitted the same counts. No new cross-application reduction in those counts is claimed.

## End-to-end measurements

The [timing tool](../tools/bench_native_engine.py) used one shared worker for eight cases and alternated launch order over 24 pairs per case. It verified stdout and stderr against the bundled Python interpreter. A fresh native launch means a new process executing a primed plan with `run --native`. The tool verified its route outside timing. Cases that require a child use the bundled plain interpreter as the fresh control. Worker timing includes client framing, both pipe transfers, source checking, execution and the complete result. Planning, first binding and worker startup are excluded from these steady-state medians. No timed native call requested statistics.

| Case | Fresh mode | Fresh ms | Worker route | Worker ms | Worker wins |
| --- | --- | ---: | --- | ---: | ---: |
| Sum, 10 | Native | 8.8800 | Reused | 0.1766 | 24/24 |
| Text scan, map-42, 100 | Native | 8.5024 | Reused | 0.1489 | 24/24 |
| Graph walk, 20,000 | Native | 9.1723 | Reused | 0.9523 | 24/24 |
| Particle batch, 2,049, 3, 0.01 | Native | 8.2024 | Reused | 0.1967 | 24/24 |
| Sum, 1,000,000 | Native | 9.8747 | Reused | 1.8274 | 24/24 |
| Text lexer | Native | 13.8562 | Reused | 4.3787 | 24/24 |
| Short file and argument print | Python | 18.1647 | Child | 32.9957 | 0/24 |
| Array calls | Python | 147.4138 | Child | 45.4955 | 24/24 |

Over 24 additional workers with a primed disk cache, starting the worker and receiving the first sum result took a median 8.094 ms. The next request took 0.148 ms and closing the worker took 1.319 ms. One empty-cache planning example took 71.8 ms. A one-off job can still favor the ordinary launcher.

An alternating soak ran 10,000 changing integer and Unicode-sum requests in 1.366 seconds including client-side validation. All reported image reuse and the worker had 75 open Windows handles before and after. The initial text probe iterated over a subscript expression directly, which the current planner declined. The reuse test bound the input to a local first. The engine admission rules were left unchanged.

## Validation and reproduction

The native and protocol selection passed 264 tests. The session and foreground selection passed 189, and the CLI selection passed 106. The release smoke test exercised native reuse from an isolated executable with no adjacent runtime, a guard fallback and subsequent reuse. Tests also covered tampering between workers, eviction, changing array sizes and SIMD inputs, recursion, same-size timestamp-restored edits, conflicting modules, current directories, environment mutation, multiple callers, error paths, output overflow and timeouts. Separate session probes detected 100 timestamp-restored changes per drive on C and D.

Run the portable interpreter from the checkout with `-I tools/bench_native_engine.py PATH_TO_EXE --case examples/sum.py 10 --case examples/graph_walk.py 20000 --repeats 24`. This tool executes the scripts repeatedly. Use deterministic trusted inputs. Local evidence in `.cache/engine` includes `all_apps.py`, `all_apps.json`, `mixed.py`, `mixed.json`, `bench.log`, `soak.py`, `soak2.log`, `audit.log`, `iso.log`, `normal.log` and the test logs. The 1,675-entry archive passed CRC verification. Its SHA-256 is `50ff53081b66dbe53b5f949514b68c8701369385e420d35a116585b224567ac8`.

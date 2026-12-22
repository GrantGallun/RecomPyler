# Loop aliases and first requests

December 17, 2026 · Windows x64 · [Engine guide](NATIVE-ENGINE.md) · [Implementation](ARCHITECTURE.md)

The candidate is `.cache/lifetime/final`. Its predecessor is `.cache/owned/final`. The fixed corpus retained the same 64 resident applications out of 159. An independent set exercising loop lifetimes went from one program reusing native code to 40 of 110. These sets answer different questions. Neither is consulted by the compiler.

## When storage can be reused

The compiler records where a loop resets a sequence descriptor and which local bindings refer to it. The [backward analysis](../src/recompyler/_stencil_liveness.py) follows possible reads through normal control flow, including branches, nested loops and paths through `continue` and `break`. A binding kills the need for its previous value. If a read can reach a reset in this backward search, reusing that storage could change an observable value and the plan declines.

For example, this loop can use the returned list through two names. Each iteration establishes both names before reading them. The helper may grow the list.

```python
import sys

def make(n):
    return list(range(n))

def edit(xs, k):
    xs.append(k)
    return xs

total = 0
for i in range(int(sys.argv[1])):
    values = make(i % 201)
    alias = edit(values, i)
    alias[-1] += 2
    total += sum(values)
print(total)
```

A program that saves the first list and reads it after the next allocation needs independent storage. Such cases still use Python. The compiler also keeps its checks for zero-trip loops, unbound reads, unsupported rebindings, borrowed snapshots and mixed containers created inside loops. Returning an input preserves its existing owner. Guard failures restart the original program before any output is published.

## Startup changes

- The launcher embeds the private planner, its passes and the descriptor analysis. A private frozen name leaves the top-level `_native_run` import available to applications. The launcher continues to respect custom import paths and optimization levels.
- Shared tree operations use a breadth-first traversal and copy only parser-owned nodes and lists. The copy preserves locations and shared nodes. A clean-interpreter test checks that planning a helper and comprehension avoids importing `copy`, `weakref` and `collections`.
- The release builder now converts caches produced by smoke tests to checked source hashes. The prior archive contained 200 timestamp-based caches among 396 files of bytecode. The candidate validates all 398 by content. Extraction can change file times without forcing a recompile.
- The worker still provides a hidden Windows console by default. Set `RECOMPYLER_ENGINE_CONSOLE=0` before starting the worker for pipe-only jobs. This avoids console initialization. Console code-page queries and opening `CONOUT$` behave differently. The setting leaves stdin at EOF, captures stdout and stderr separately and keeps the child and its descendants in the job.

An instrumented copy of the mixed shallow-copy program spent 13.00 ms in imports in the previous release and 6.84 ms in the candidate. Tree planning excluding imports measured 2.17 and 1.46 ms respectively. These are separate diagnostic runs. See `.cache/start-profile/profile.log` and `.cache/lifetime/profile.log`.

## Timings

Each sample used six fresh workers per configuration per case. All six orders of previous release, candidate and candidate without a console were represented. The clock starts after worker construction. The first request includes remaining startup, child launch, planning and execution. Each worker had empty recipe caches. The second request loads a published plan or runs another child. Two subsequent requests per worker give 12 warm measurements. The harness checked routes, output, stderr and exit status on every call.

All times below are milliseconds. Each time in this summary is the median of 11 per-program first-request medians. The percentage column is the median of the individual percentage reductions with the default console. The repeat reversed the case and configuration order. The fresh sample used newly extracted ZIPs. These worker tests disabled bytecode writes to keep the installation state fixed. This matters for extractions that lose timestamps.

| Worker sample | Previous | Current | Current pipe-only | Default reduction | Faster default pairs |
|---|---:|---:|---:|---:|---:|
| Existing folders | 59.16 | 53.93 | 38.94 | 11.2% | 52 of 66 |
| Reversed order | 59.65 | 54.21 | 41.25 | 9.4% | 61 of 66 |
| Fresh ZIPs | 83.02 | 51.82 | 37.96 | 37.1% | 66 of 66 |
| Existing folders after other tests finished | 52.36 | 47.02 | 35.51 | 10.2% | 62 of 66 |

The original-folder sample follows. The first four programs switched from child to resident. The others kept their routes.

| Program | First previous | First current | Warm previous | Warm current |
|---|---:|---:|---:|---:|
| Filtered list returned to a local | 61.74 | 54.80 | 39.404 | 0.552 |
| Append and mutate through an alias | 55.16 | 51.96 | 34.472 | 0.209 |
| Tuple snapshot before mutation | 59.16 | 54.63 | 36.547 | 0.215 |
| Nested loops with continue and break | 61.74 | 55.92 | 38.805 | 0.237 |
| Retained previous list | 58.38 | 49.99 | 36.191 | 34.411 |
| Shallow mixed copy | 62.89 | 53.44 | 0.129 | 0.124 |
| Eager comprehensions | 63.86 | 55.77 | 0.208 | 0.212 |
| Scalar | 57.48 | 51.25 | 0.135 | 0.130 |
| Two print calls | 54.36 | 47.65 | 34.406 | 34.674 |
| Oversize output | 53.88 | 56.22 | 32.927 | 32.704 |
| Linked package | 62.03 | 53.93 | 0.435 | 0.357 |

The four new warm cases primarily avoid Python process startup. Unchanged warm controls varied in both directions. Oversize output regressed by 2.34 ms on the first request in the first sample and improved on repeat. The hidden console remains part of every default child launch. Disabling it saved a further median 11.6 to 13.8 ms across these samples.

A separate one-shot comparison launched each executable eight times per case with bytecode writes enabled in fresh extractions. Each launch used a new recipe cache. All seven programs had lower medians, with reductions from 15.1% to 28.0%. Some timing runs overlapped unrelated regression tests. Use the raw samples for workload-specific estimates.

## Correctness and coverage

| Candidate differential | Programs | Requests | Expected exceptions | Bare executable checks |
|---|---:|---:|---:|---:|
| Independent loop aliases | 110 | 1,760 | 201 | 40 |
| Constructor and alias combinations | 190 | 1,330 | 80 | — |
| Earlier ownership probes | 134 | 1,188 | 174 | 72 |
| Terminal output | 45 | 607 | 33 | 28 |
| Earlier sequences | 36 | 1,188 | 260 | — |
| Reductions | — | 10,940 | — | — |

All 17,013 requests matched. The loop suite recorded 1,258 child requests, 37 first native successes and 465 reused executions. Three programs first encountered a runtime guard after loading an image, then succeeded on a later request. On the previous release the same suite had 1,746 child requests, one first native success and 13 reused executions. The earlier ownership probes improved from 70 to 72 programs with reuse.

- The full audit matched 477 application outputs, all 168 function records and all 114 focused checks. The route and function snapshots are identical to the baseline. Two diagnostic passes observed partial native hits in 95 and 94 of the 95 children.
- The integrated launcher passed 1,330 native tests. CLI checks passed 127 with one optional ahead-of-time build skipped. Session checks passed 214 with two filesystem skips on D. All ten source guard checks passed on C. The debug allocator selection passed 585 tests with seven optional list epoch skips. These selections overlap.
- Five build and package tests passed with development headers and a separately compiled package initializer. The portable interpreter alone lacks those build inputs. The import test now checks the already embedded session policy, new frozen passes and a disk-loaded module across normal and custom import configurations.
- Two typed-cache checks depend on the checkout's `tools/launch_typed_cache.py`. They could not locate it relative to the isolated installation. All 31 cache and import checks passed when run against the checkout with the candidate interpreter. These environment-specific reruns are in `sdk.log`, `imports.log` and `cache-source.log`.
- The linked example detected a same-timestamp edit and passed 2,000 jobs without the interpreter. Separate runs passed 5,000 typed field and slice cases and 3,000 requests over six package versions, with 71 open handles before and after. Both compilation probes emitted six functions initially, zero after relocation, two after editing and zero on revert. Both console settings preserved binary streams, exit codes and descendant cleanup on timeout.

## Evidence and next comparison

The ZIP contains 1,795 entries and passed CRC checks. SHA-256 is `c6b4ff0035dea4025187fdae52edbcd8d14fdae5a811371413e0f35aed4cb6e2`. Under `.cache/lifetime`, see `audit.log`, `signatures.log`, the differential scripts and logs, `timings.py`, `paired.json`, `repeat.json`, `fresh.json`, `quiet.json` and `oneshot.json`. Earlier profiling is under `.cache/start-profile`.

Build a future candidate into a fresh sibling directory. From the repository root, run

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/lifetime --candidate .cache/next
```

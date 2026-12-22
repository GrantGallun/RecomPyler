# Application initialization, object ownership and process startup

December 18, 2026 · Windows x64 · CPython 3.14

The candidate is in `.cache/owners/final`. The comparison uses the [previous release](NATIVE-PROGRAMS-2026-12-18.md) in `.cache/programs/final`. The earlier `.cache/init` build failed a loop ownership test and is excluded from the final measurements.

## Shared analysis

A class contributes a group of methods to the [same declaration-order analysis](../src/recompyler/_native_order.py) as ordinary helpers. Construction requires their dependencies to be available at that point. The pass can follow private owners through aliases and simple single-return factories. It keeps initializers and updates in their original order. Unknown owners, unproven method captures, observable class bodies, decorators and unsupported bases stay in Python. Among 11,520 generated declaration permutations, 3,096 passed the source proof. All accepted transformations matched the original execution, including 1,404 exceptions.

The [planner](../tools/_native_run.py) reads literal defaults and field declarations from syntax and builds functions from code objects. It does not execute a user class to learn its layout. A record may have a builtin `object` base and string, list or tuple slots. Initializers can call closed helpers and constructors without passing a partially built receiver. Mutable defaults and reference field reassignment are outside this proof.

The [compiler](../src/recompyler/_stencil_compile.py) uses the same extent checks, traversal, indexing and repetition rules for rows and lists of fresh scalar records. A projection keeps the original column allocation and normalized row position. Indexing checks the logical length even when the program discards the result. An append cannot retarget an earlier negative index. Numeric and Boolean fields can use column storage. A nested reference stays attached to its original owner and cannot be packed by copying the referent's bits.

```python
class Counter:
    def __init__(self, n):
        self.n = n

class View:
    def __init__(self, counter):
        self.counter = counter

items = [Counter(i) for i in range(3)]
repeated = items * 2
view = View(repeated[-1])
items.append(Counter(10))
view.counter.n += 4
print(items[2].n)
```

This prints 6. Even though the original list now has four entries, the view still refers to its third counter.

The [loop proof](../src/recompyler/_stencil_liveness.py) checks each binding against the set of allocations reachable through its fields. Forwarding a caller's record through a helper preserves its allocation site. An earlier attempt incorrectly marked such a return as a new allocation and declined a two-record loop. The fix distinguishes slots allocated in the inlined call from earlier slots. Separate nested owners can now be live through the same iteration. See the [record ownership tests](../tests/test_native_record_owners.py) and [application setup tests](../tests/test_native_record_setup.py).

The 23 measured planner files grew from 14,934 to 15,128 normalized lines and from 11,857 to 12,005 statements. Five files changed. Unifying traversal removed a separate record subscript path. Ownership and declaration proofs increased the total size. Of 87 previously resident applications, 85 emitted byte-identical payloads. The two changed payloads went from 351 to 366 instructions and from 172 to 170.

## Distribution

The [builder](../tools/build_release.py) runs the bundled interpreter's checked-hash compilation over the standard library and compiler before optional package installation. CPython validates each source when it loads the cache. The [tests](../tests/test_portable_bytecode.py) cover a moved directory, a same-size edit with the original timestamp, and the bundled standard-library headers.

The ZIP grew from 73,133,619 to 76,980,862 bytes. Standard-library bytecode coverage rose from 93 to 556 files. All 862 bytecode files in the candidate use checked hashes. The unpacked baseline already contained three additional standard-library caches created during earlier use. The timing comparison keeps those files. The isolated [startup study](../.cache/process-init/README.md) therefore measures 460 additional caches with otherwise identical launchers.

- Archive SHA-256 `7c22215ad39487e673736e74562642e1b20394871e7141201ffd4ec584b30a90`
- Launcher SHA-256 `8b64a171eac336085258f6704a4668928d5420dfdba6b75f0081a14b9df78e19`

## Correctness and route coverage

All 477 outputs from the fixed 159-application panel matched, with 87 resident applications in both releases. All 168 function records and 114 checks agreed. The unchanged panel and the independent studies below measure different populations. The generated programs include closely related variants, so their gains do not estimate overall Python coverage.

The [independent object suite](../.cache/objects-study/README.md) ran six requests for each of 191 scripts and compared status, stdout and stderr to isolated CPython. On exceptions it compared the last diagnostic line, excluding traceback frames. All 1,146 requests matched, including 114 errors. The candidate retained all 30 reusable programs and added 74. It handled 104 requests by loading a plan, 412 by reusing it and 630 through a child.

| Program family | Scripts | Previous reuse | Candidate reuse |
| --- | ---: | ---: | ---: |
| Numeric | 24 | 10 | 20 |
| Helper calls | 20 | 10 | 20 |
| Nullable fields | 36 | 0 | 16 |
| Object setup | 28 | 0 | 20 |
| Construction | 20 | 4 | 20 |
| Lists | 14 | 4 | 4 |
| Edge conditions | 22 | 2 | 2 |
| Declaration order and guards | 27 | 0 | 2 |
| Total | 191 | 30 | 104 |

The two gains in the declaration-order group were numeric control cases. The 36 additional setup programs went from zero to 36 with reuse across 180 requests and 36 expected exceptions. A separate generated sample combined field reads, mutations, aliases, repeated collections and nested references. All 186 programs reached reuse and matched Python on 1,302 requests, including 62 exceptions. All 60 earlier setup programs and 126 of 127 prior composition programs retained reuse.

The worker kept 70 handles before and after 3,000 reused jobs. The isolated package check verified 2,260 files. The packaged guide and measured planner sources matched the workspace.

The two portable native shards passed 1,094 and 1,429 tests with four expected failures. The separate composition group passed 37. A later rerun of the record ownership file passed 38 including three additional unit cases for multi-owner invalidation. The stencil, view and epoch sweep passed 571 with seven optional write-watch skips. Client and protocol checks passed 36. The host CLI and packaging group passed 28 tests and 14 subtests.

In all, 37,228 differential requests matched CPython across overlapping studies. This includes the earlier mix of 34,600 requests plus 1,146 object, 180 setup and 1,302 alias requests. Prior dynamic reuse stayed at 497 of 636. The three row suites retained 128 of 207, 82 of 126 and 96 of 96. These counts exclude the separate 5,000-request product reload check.

## Startup with standard-library imports

The first request starts before worker creation and ends at the response. Each side uses a fresh worker and an empty plan cache. The second request uses the same worker. The instrument disables bytecode writes, discards one warmup pair per program and alternates the order of the two releases. Each observation must match isolated CPython and both releases must take the same route. Speedups below are geometric means of ratios between per-program medians, with values above one favoring the candidate.

| Integrated release comparison | First request | First wins | Second request | Second wins |
| --- | ---: | ---: | ---: | ---: |
| 10 import examples | 1.2086× | 130/160 | 1.2451× | 130/160 |
| Two controls | 1.0040× | 18/32 | 1.0213× | 17/32 |
| Combined | 1.1718× | 148/192 | 1.2047× | 147/192 |

The median paired savings on first requests were 71.91 ms for the coroutine example, 44.98 ms for HTTP, 13.98 ms for XML and 11.66 ms for URL parsing. The in-memory database example cost 0.18 ms more. These short programs emphasize imports. The separate identical-launcher study found a 1.177× first-request speedup with writes disabled. With fresh writable copies it found 1.209× on first requests and 1.021× on second requests as the earlier release populated its own bytecode caches.

## First request across the application panel

The two balanced orders supplied four pairs per application, each with a new worker and empty plan cache. The table reports the median of paired differences and paired percentage savings. The 95% bootstrap interval resamples whole applications. The first-response clock starts after creating the worker. The combined clock also includes worker creation.

| Population | Pairs | Candidate wins | Median saving | Paired saving | Interval |
| --- | ---: | ---: | ---: | ---: | ---: |
| All first responses | 636 | 330 | 0.0941 ms | 0.206% | −0.183% to 0.648% |
| Including worker creation | 636 | 329 | 0.0784 ms | 0.177% | −0.280% to 0.550% |
| First responses with eventual reuse | 348 | 179 | 0.0381 ms | 0.098% | −0.439% to 0.603% |
| First responses always using a child | 288 | 151 | 0.1730 ms | 0.387% | −0.226% to 1.070% |

All intervals include zero. The panel provides no evidence of a general reduction in first-request cost. An instrumentation pass over its imports found only one program retaining a newly precompiled module at shutdown. This is a limited measure of import activity because modules can also be unloaded.

## Previously resident applications

Each order ran 12 steady pairs per application. Across 87 resident applications, the geometric means were 1.0008× and 1.0029×. The candidate won 553 and 563 of 1,044 pairs. The larger changed payload measured 3.9391 to 3.9832 ms in one order and 3.9777 to 3.8956 ms in the other. The smaller one measured 0.3896 to 0.3826 ms and 0.3780 to 0.3653 ms. There was no consistent slowdown on either.

With an existing disk cache and a new worker per application, the median time through first response including worker creation went from 7.1132 to 7.3678 ms. The candidate won 91 of 174 pairs. Measuring from the request alone, it won exactly half. The comparison does not demonstrate a warm-cache startup gain.

A separate four-pair comparison including all 159 applications yielded a 0.9933× geometric mean, a 1.0007× median and 322 wins in 636 pairs. The 72 applications always requiring a child averaged 0.9982× geometrically.

The [nine external programs](../.cache/external-whole/README.md) ran unmodified in all six orders of stock CPython and both releases. All 270 requests per release agreed with Python, including output file bytes. All used a child. The geometric mean speedups were 1.0043× on first requests (four program wins) and 1.0200× on later requests (five wins). This small sample shows no convincing general gain.

## Time to recover planning cost

The independent suite also ran two ordered comparisons per script, each with a fresh worker and cache per release. The first response includes worker creation. Subsequent response times measure just the request. Each observation checked the CPython result and the previously recorded route. These are medians over the 148 pairs from the 74 newly reusable programs.

| Time through response | Previous median | Candidate median | Paired median saving | Candidate wins |
| --- | ---: | ---: | ---: | ---: |
| First | 39.06 ms | 41.57 ms | −1.84 ms | 40/148 |
| Second, cumulative | 72.16 ms | 43.21 ms | 28.45 ms | 148/148 |
| Third, cumulative | 104.10 ms | 43.34 ms | 59.47 ms | 148/148 |

The second request alone went from 31.87 to 1.60 ms and the third from 30.79 to 0.126 ms. Avoiding another process accounts for much of the change. Across all 191 programs, including the 87 still requiring Python, median time through three responses fell from 103.61 to 53.81 ms. The candidate won 257 of 382 comparisons.

A separate trace on disposable release copies measured 27.48 ms from the start of the request to the first Python entry probe and 13.53 ms within the entry script on the median candidate application. This interval before entry includes worker readiness and child startup. Split those costs before attributing the delay to interpreter initialization. The trace adds overhead and is excluded from paired speedups.

## Reproduction

The comparison scripts and raw logs are local to this workspace. Preserve the recorded directories and use new output names for repeated runs. The example commands run from the project root. The order, alias and composition probes and the timing scripts use the same recorded inputs across releases.

```powershell
python -I -B tools/kernel_lab/verify_native_release.py --baseline .cache/programs --candidate .cache/owners
python -I -B .cache/objects-study/check.py --run-root .cache/owners --label repeat
python -I -B .cache/objects-study/compare.py repeat
python -B -I .cache/consolidate-init/probe.py .cache/owners/final repeat
python -I -B .cache/owners/process.py 16 repeat-process.json
python -I -B tools/kernel_lab/compare_native_latency.py --baseline .cache/programs --candidate .cache/owners --pairs 6 --repeat 2 --output .cache/owners/repeat.json
python -I -B .cache/external-whole/check_init.py --candidate .cache/owners/final --out repeat-owners.json
```

See `.cache/owners/{audit,signatures,payloads,reuse,summary,process,objects_timing,report}.log`. The empty-cache harness is `.cache/start-owners/compare.py` with arguments `owners 2` and `owners 2 reverse`. The full-panel comparison adds `--group all --pairs 4 --repeat 1`. The object timing script reads the baseline and finalowners CPython oracles. The 186 additional cases are in `.cache/owners/aliases.py` and use the isolated portable interpreter. No selection rule uses application names, timing results or expected outputs.

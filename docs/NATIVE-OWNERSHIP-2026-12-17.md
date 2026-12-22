# Sequence ownership and mixed containers

December 17, 2026 · Windows x64 · [Engine guide and example](NATIVE-ENGINE.md)

The release in `.cache/owned/final` keeps 64 of 159 pinned applications resident, exactly the set in `.cache/terminal`. In a separate set of 134 programs exercising ownership and mixed values, 70 reused native code, up from one. Those programs deliberately exercise the new semantics. Their coverage and timings do not estimate the gain across typical applications.

## What changed

- An inlined helper can return a fresh numeric list or tuple to a local, or return an alias of its input. Independent calls get independent allocations. Aliases of a list follow the same descriptor through growth. A list or tuple constructor can take over the storage of a directly returned list when the allocation belongs to that call and no other alias escapes. Converting a named mutable list preserves a separate snapshot.
- A fixed list or tuple can mix integers, binary64 values, Booleans, `None` and supported nested containers. Constant indexing, unpacking, slices and shallow copies preserve field types. A copied scalar retains its value when the original changes. A nested list remains shared. In-place scalar writes require a mutable field of the same type. List identities, `None` and bare `object()` markers can be compared when the answer follows from known allocations.
- The compiler now saves pending right-hand values before overwriting a local during assignment. Four of nine swap probes had incorrect results before the fix. For example, swapping two locals could give both the same value. All nine passed after the fix. The regression tests also exercise later subscript targets and deferred single-element lists.
- The local linker recognizes the scope of a simple synchronous comprehension in a helper. The iteration variable is local to the filters and element. A reference in the iterable or after the comprehension still needs its own binding. An imported helper returning a mixed result with a fresh nested list correctly invalidated after a same-timestamp edit.

The [compiler](../src/recompyler/_stencil_compile.py) and [field representation](../src/recompyler/_stencil_products.py) use control flow, allocation sites, type and use. No program names, expected results, timing values or corpus inputs participate in these decisions.

## Boundaries

An allocation site can run more than once in a loop. Returned sequences there require an immediate scalar consumer or iteration that finishes before reuse. Retaining the previous result, changing a mixed layout, dynamically indexing mixed fields, exposing marker representations or depending on unproven numeric or tuple identity can require Python. Identity markers never put Python pointers into persisted code.

Both launch modes use the same bounded output recipe. It supports up to 12 encoded fields and 512 recipe bytes. The planner also bounds nesting and expansion of repeated references. The launcher validates each numeric owner and checks the space for each fragment before publishing a complete result. More than 4,607 bytes before the newline requires Python. A failed guard can therefore cost both the native attempt and the child.

## Verification

The application audit matched 477 outputs, 168 function records and 114 focused checks. The 95 applications requiring children stayed on that route. Separate diagnostic passes saw partial native hits in 95 and 94 of them respectively. These counters describe work inside children. Only a fully reused application counts toward the 64.

| Independent differential | Requests | Child | First native | Reused | Mismatches |
|---|---:|---:|---:|---:|---:|
| Ownership against terminal release | 1,188 | 1,182 | 1 | 5 | 0 |
| Ownership against this release | 1,188 | 661 | 70 | 457 | 0 |
| Previous terminal results | 607 | 218 | 28 | 361 | 0 |
| Earlier sequence checks | 1,188 | 386 | 28 | 774 | 0 |
| Numeric reductions | 10,940 | 39 | 33 | 10,868 | 0 |

The four candidate runs matched 13,923 requests. Each ownership run included 174 expected exceptions. The candidate also passed 70 ownership and 28 terminal one-shot checks with only the executable available. The earlier integrated build in `.cache/ownership` passed another 223 alias, iteration and effect cases, including 11 expected index errors. That build preceded the linker change. See `.cache/owner-audit` for the swap and alias logs.

- The final launcher passed 1,292 native tests and 106 CLI tests. Session tests passed 224 with two filesystem skips on D. All ten source guard tests passed on C. The debug allocator run passed 962 stencil tests with seven optional list epoch skips. A separate tracking run passed 427 tests. These selections overlap.
- The isolated executable handled 5,000 randomized requests involving typed fields and signed slices. The linked example passed in one-shot mode and for 2,000 reused requests without the bundled interpreter. Six package versions ran for 3,000 reused requests with 71 open handles before and after.
- Both compilation probes lowered and emitted six functions on initial use, zero after relocation, two after an edit and zero on revert. The normal launcher detected 100 of 100 same-timestamp changes on each drive. The archive passed CRC checks for 1,791 entries.

## Timings

Each sample used six pairs of fresh workers per program with separate empty application and library caches. The first request includes startup, planning and a Python child. After one untimed request, two requests per worker yielded 12 warm pairs in alternating order. The harness checked stdout, stderr and exit status, plus routes on timed requests. The repeat reversed case and worker order. The third sample used fresh extractions of both archives.

The first four numeric columns give median milliseconds from the original folders. Ratios divide the terminal release's warm median by this release's warm median. The first seven programs moved from child to resident. The next four stayed native and the last two stayed in children.

| Operation | First previous | First current | Warm previous | Warm current | Warm ratio | Repeat | Fresh ZIPs |
|---|---:|---:|---:|---:|---:|---:|---:|
| Mutate a returned alias | 48.11 | 52.00 | 31.160 | 0.156 | 200.25× | 199.44× | 202.95× |
| Two filtered lists | 46.89 | 52.76 | 34.010 | 0.220 | 154.49× | 159.59× | 145.75× |
| Fresh list into tuple | 47.05 | 49.46 | 33.286 | 0.184 | 180.56× | 179.14× | 194.79× |
| Explicit list copy | 49.04 | 52.35 | 32.459 | 0.239 | 135.73× | 131.09× | 140.44× |
| Shallow mixed copy and identity | 46.74 | 51.39 | 33.202 | 0.158 | 210.47× | 230.55× | 232.72× |
| Mixed fields updated in a loop | 58.85 | 58.64 | 38.277 | 0.311 | 123.20× | 140.00× | 134.92× |
| Module markers | 54.59 | 59.82 | 33.691 | 0.158 | 213.91× | 239.22× | 235.55× |
| Integer output | 60.65 | 62.74 | 0.147 | 0.142 | 1.03× | 0.99× | 1.11× |
| Float output | 59.30 | 62.18 | 0.174 | 0.165 | 1.05× | 0.96× | 0.98× |
| Scalar | 53.51 | 55.32 | 0.117 | 0.120 | 0.97× | 0.91× | 0.98× |
| Float reduction | 59.13 | 61.30 | 0.151 | 0.146 | 1.03× | 0.96× | 0.97× |
| Two print calls | 49.81 | 51.87 | 34.579 | 33.556 | 1.03× | 1.02× | 1.03× |
| Oversize output | 57.36 | 59.68 | 34.371 | 35.845 | 0.96× | 0.99× | 1.01× |

All seven newly resident programs won every warm pair in all three samples. Avoiding a Python child dominates these small workloads. The ratios include IPC and validation and say little about arithmetic throughput. The unchanged controls varied in both directions. First requests were slower in 12 of 13 cases in each original-folder sample and in every fresh extraction case. The seven newly resident programs cost an additional 3.04 to 6.99 ms on the first request from fresh ZIPs.

## Reproduction

The ZIP SHA-256 is `a1483e0b212967195caf34e52ca21c3e7dca256a05360483ec0d0b58aaa2794c`. In `.cache/owned`, see `audit.log`, `all_apps.json`, `parity/work.json`, `mixed.json`, `declines.json`, the differential scripts and logs, and the raw samples in `paired.json`, `repeat.json` and `fresh.json`. The original ownership comparison is in `.cache/ownership/baseline.log`.

For a future release, build into a fresh sibling under `.cache` and run the verifier from the repository root.

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/owned --candidate .cache/next
```

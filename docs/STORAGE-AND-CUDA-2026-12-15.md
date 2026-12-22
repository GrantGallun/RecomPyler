# Storage across loops and calls, Python list returns and CUDA scheduling

Tested on Windows x64 against the previous portable build (`storage-entry-1215`, source baseline `eab15ea4`). The new portable build is `priority-verified-1215`. These are targeted changes. The standard 12-program suite showed no material overall change.

## Where the compiler can use these paths

- Each known private list gets its own storage decision. Two histories can stay in scalar slots during a single traversal. A list with a later arbitrary lookup can keep its storage while another uses scalars. Separate loops can share temporary slots when no reference or branch crosses a lifetime boundary.
- For a standalone direct call immediately following a checked store, a leaf that reads the same array only at that index can receive the stored scalar. A separate function variant preserves the original calling convention for other sites. Unobserved array contents can disappear while allocation, negative indices and bounds checks remain. This works before any LLVM inlining. It does not extend to arbitrary Python callbacks.
- A private integer or float list can stay unboxed up to return if a complete traversal writes one fresh value per element. The runtime builds a new Python list and publishes it only after all elements succeed. Skipped writes, shared references and mismatched element types block this transformation. Other containers and arbitrary escapes still require the original representation.
- With array mode enabled, eligible NumPy recurrences can use CUDA alongside the existing CPU paths. The choice charges for driver startup, kernel compilation, copies, operations and expected reuse. Only supported finite, contiguous FP64 operations with default floating-point behavior qualify. A separately rounded PTX operation emits no fused multiply-add. A nonfinite arithmetic result discards the private outputs and lets Python replay the loop. Driver unavailability keeps execution on the CPU. Estimates are calibrated on one RTX 5080 and can mispredict elsewhere.

To run an eligible repeated NumPy script, use `recompyler.exe session --arrays --stats --repeat 12 script.py`. Check the backend in stderr. Use `RECOMPYLER_ARRAY_CUDA=0` to compare CPU execution. The overall array mode remains opt-in.

## Native session timings

Each job makes 250 calls with 20,000 elements. The second traversal of the sequential workload uses 18,000. These are medians of ten alternating pairs after a warm-up pair, with stdout checked against CPython. The ratio divides the previous median by the new median.

| Workload | Previous job ms | Final job ms | Ratio | Job wins | Whole process ratio |
|---|---:|---:|---:|---:|---:|
| Coupled histories | 14.508 | 8.775 | 1.653x | 10/10 | 1.138x |
| Scalar history plus random reads | 11.653 | 9.218 | 1.264x | 8/10 | 1.118x |
| Two disjoint lifetimes | 15.434 | 9.402 | 1.641x | 9/10 | 1.146x |
| Integer list | 152.804 | 60.857 | 2.511x | 10/10 | 2.000x |
| Float list | 153.998 | 93.547 | 1.646x | 10/10 | 1.466x |
| Scratch feeding a result list | 286.465 | 67.029 | 4.274x | 10/10 | 3.126x |

Both releases recorded 250 native calls per job on the first three workloads. For the last three, the previous release recorded zero and the new release recorded 250. Those gains include moving execution out of Python. Absolute timings varied between runs. For example, the earlier build measured 3.429x on coupled histories, largely because the baseline took 28.907 ms. The table uses the final build throughout.

## Array scheduling

Six paired sessions on the RTX 5080 each ran 12 jobs of 1,048,576 doubles and 2,048 multiply/add iterations. CPU-only execution selected AVX2 on all jobs. Automatic selection used CUDA for all 12 jobs. The median process time including startup, transfers and output hashing dropped from 1,157.715 to 543.348 ms (2.131x, 6/6 wins). The output digest and final induction variable matched stock NumPy on every job. Small, single-use or unsupported loops can stay on the CPU.

## Ordinary warm launches

These are process medians for `run`, after the two versions separately populate their caches. The first build forced reuse of a list-return recipe even when no scratch storage had been eliminated. In 30 pairs, that cost 4-5% for the simple integer and float producers. The final release keeps the existing selection policy for these cases.

| Workload | Previous ms | Final ms | Ratio | Final wins |
|---|---:|---:|---:|---:|
| Integer list | 106.816 | 110.385 | 0.968x | 18/30 |
| Float list | 122.192 | 120.166 | 1.017x | 16/30 |
| Scratch feeding a result list | 177.680 | 97.000 | 1.832x | 30/30 |

The first two workloads reported the same warm-cache mode, 16 deoptimizations and one retired specialization on both builds. Neither shows a reliable warm-launch gain. The third now reuses a checked stencil for all 250 calls.

## Standalone direct calls

A separate Windows x64 executable test repeatedly stores `a[i] = i + 1` and adds the return from a non-inlined source helper computing `a[i] * 3 + 1`. Both linked programs returned `3*n*(n+1)//2 + n`. With the baseline linker from `eab15ea4` and the new linker, 12 alternating pairs had these median process times, excluding compilation.

| Iterations | Previous ms | Final ms | Ratio | Final wins |
|---:|---:|---:|---:|---:|
| 200,000 | 3.664 | 2.930 | 1.251x | 11/12 |
| 5,000,000 | 9.056 | 3.997 | 2.266x | 12/12 |

## Validation

The 12 standard programs ran in 14 alternating pairs each. Across these programs the geometric mean was 1.002x for whole processes and 1.011x for native job time. The same counters were observed on both builds. Individual timings varied. The largest decline was N-body (7.627 to 8.572 ms per job). In a separate 60-pair rerun, N-body took 7.466 vs 7.481 ms (0.998x), so the large decline did not repeat. Array math took 12.302 vs 12.485 ms (0.985x) in the same rerun.

- 1,260 tests and 14 subtests passed in the selected compiler, runtime, CLI, standalone, storage, NumPy and release suites with the patched CPython 3.14 build.
- 2,279 additional differential comparisons passed across numeric, text, container, object, vector and graph programs.
- The portable ZIP passed CRC, uniqueness and byte-for-byte staging checks for 1,712 entries. After extraction all 12 standard programs matched CPython on both the initial native launch and a cached launch using a standalone copy of the launcher. Three additional examples passed on both paths.
- Archive size is 71,980,569 bytes. SHA-256 is `a4b5f3a4a44d9bfda5e29bae42eb0a46fb539fec740978b790e32f8d602b6bb0`.

## Reproduction

Run from the repository root with the two portable builds present. The timings above use separate benchmark runs without a concurrent test suite.

```powershell
$prev = "dist/storage-entry-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/priority-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/bench_storage.py $prev $new --pairs 10 --cases coupled mixed result numerical staged sequential
python tools/kernel_lab/bench_storage.py $prev $new --warm --pairs 30 --cases result numerical staged
python tools/kernel_lab/bench_array_schedule.py $new
python tools/kernel_lab/bench_stencil_fusion.py --suite --previous $prev --launcher $new --pairs 14
python tools/kernel_lab/bench_stencil_fusion.py --suite --previous $prev --launcher $new --pairs 60 --cases 01_nbody 12_array_math
```

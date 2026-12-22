# Record planning and portable guards

## What changed

Scalar replacement and numeric specialization now query the same escape
summaries for local allocations, fresh factory returns, parameter capture,
identity observation and mutation. Passing a private record as fields still
allows explicit mutation with writeback. A captured or mutated input fails
the read-only proof. Unknown call results remain unknown at a join with a
fresh allocation. Each caller still checks the uses of a fresh result.

Constructor checks trace receiver arguments back through the checked call
graph. Every reachable forwarding cycle needs a known allocation source,
and an external or unresolved origin blocks the optimization. The check
uses the escape pass's indexed syntax trees. The scalar pass reads those
same trees and makes private copies before transformation. It emits code
once after selection and retains the call edges for each emitted body.

This work applies to the checked heap compiler. Stencil containers and
NumPy buffers still have independent representation rules.

## Measurement

Compare stock Python planning against the previous package from
boot-cost-1214. Swap only the escape, scalar and numeric passes, use fresh
regions with a source-only target and require identical generated source,
scalar reports and numeric reports. Timings exclude collection, code
generation by the backend and execution. Use two warm-up pairs followed
by 20 alternating pairs. The first run overlapped regression testing and
gave a geometric mean of 1.255×.

```powershell
$env:PYTHONPATH = "src"
python tools/kernel_lab/bench_record_planning.py --previous "$old/runtime/Lib/site-packages/recompyler" --pairs 20
```

Here $old is the previous unpacked release directory. The benchmark needs
a local source checkout with tests and a matching native heap extension.

## Portable build

The stock and patched interpreters both identify as 3.14.4 but have
different build signatures. Copying a stock heap extension into the
patched runtime made its guarded built-in lookup return None for len and
float. This accounted for widespread fallback in the heap tests. The
release builder now stages the heap and flat extensions with the patched
interpreter's signature and preserves the developer's stock extensions.
It checks built-in identity inside the bundle. It also retains the public
numpy.testing module while excluding package test directories.

The new graph source participates in the native cache digest. Editing it
now invalidates the stamp, including when a built-in adapter is present.

## Final planning results

After other test runs finished, the geometric mean was **1.240×**.
These are planning times in milliseconds on the Windows test machine.

| Case | Previous | Current | Ratio | Wins |
| --- | ---: | ---: | ---: | ---: |
| Loops without records | 7.401 | 7.144 | 1.036× | 18/20 |
| Local alias | 13.658 | 11.572 | 1.180× | 20/20 |
| Distinct call | 27.332 | 23.213 | 1.177× | 20/20 |
| Recursive local use | 36.096 | 29.977 | 1.204× | 19/20 |
| Shared child | 24.241 | 21.181 | 1.144× | 20/20 |
| Two factory calls | 26.846 | 17.517 | 1.533× | 20/20 |
| Factory chain | 26.686 | 18.770 | 1.422× | 20/20 |
| Triple sum | 48.931 | 37.785 | 1.295× | 20/20 |

The stock interpreter and patched interpreter with the final package
each passed the 515-test heap, scalar, numeric and escape selection plus
14 subtests and two additional call graph checks. The patched interpreter
used the development test environment, including Numba. Numba is absent
from the portable ZIP. Release smoke tests ran separately inside the bundle.

## End-to-end checks

Compare the boot-cost-1214 and records-1214 launchers on the literal loop
described in [the SIMD report](ELEMENT-GRAPH-2026-12-14.md).
The final native session took 49.115 vs 71.054 ms per process (1.447×)
and 16.669 vs 36.787 ms per job (2.207×), winning 16/16 pairs.
On the broader 12-workload session suite, the geometric means were
0.988× process and 1.013× job with eight pairs per workload.
The array math workload had a 0.882× process result in that run,
versus 1.013× in the earlier graph build. Both launchers recorded
100 SIMD hits there. The suite shows no reliable overall gain.

```powershell
python tools/kernel_lab/bench_element_graph.py --launchers $oldExe $newExe --runs --pairs 16
```

The normal run benchmark gives each side a separate empty cache per pair,
checks the output against Python, waits for the worker outside timing and
then measures the first cached repeat. Cold dispatch had 0 vs 1,000 SIMD
hits. Both launchers used the compiled module cache on repeat.

| Pairs | Path | Previous ms | Current ms | Ratio | Wins |
| ---: | --- | ---: | ---: | ---: | ---: |
| 16 | Cold | 82.971 | 64.801 | 1.280× | 16 |
| 16 | Warm | 47.009 | 49.454 | 0.951× | 5 |
| 24 | Cold | 83.124 | 60.477 | 1.374× | 24 |
| 24 | Warm | 47.814 | 48.165 | 0.993× | 10 |

Both runs favor cold dispatch. Cached repeats were slower in both runs
with a much smaller gap in the second run. No cached speedup is established.
The measurements exclude background compiler CPU cost and do not prove a
cause for the repeat difference.

Final ZIP SHA-256 is
`1312676119e42c3cff4575ffead775ec7991bcac86e45011c29636baaaafd8d4`.
All 1,683 archive files passed CRC checks. The two staged guard binaries,
native adapter, stamp, executable and changed package sources matched their
build inputs or extracted counterparts.

# Ordered mapping values and reusable integer totals

December 20, 2026. Private candidates above [checked generator sums](NATIVE-PRIVATE-GENERATOR-SUMS-2026-12-20.md). TrainReach remains the verified package. Ordinary launch, training policy and the existing dictionary subscription correction are unchanged.

## Why the last input declined

The remaining [mapping input](../.cache/trainreach/inputs/mapping.py) constructs a dictionary of integer squares. A helper traverses its keys to sum the corresponding values. An outer generator calls the helper repeatedly. The list planner can execute the construction and reduction when the mapping is known to be private and no key is observed.

[Before](../.cache/publishcost/maptotal/stack-665364-training.log) and [after](../.cache/publishcost/maptotal/stack-472048-training.log) private-parser logs cover the same twelve training sources. The final candidate produces twelve explicit native plans. Only mapping changed. Native completion still depends on runtime guards for each argument. The [104 archived results](../.cache/publishcost/digitpanel-maptotal.log) retained the preceding recipe hashes.

## Two representations

1. **Ordered values.** One synchronous range, one exact integer target and that same target as the key prove unique insertion in iteration order. Keep the range, filters and value computations eager. Track bindings with the shared scope and fixed-call utilities. Forward the proof to a parameter only if every actual argument at that position comes from a proved owner. Check all references for mutation, rebinding and escape. Replace an iteration index only when every use is a direct read of the current entry from its own dictionary. Preserve length and supported values-view consumers. An unfiltered generator reading only that entry can pass the ordered values directly to sum.
2. **Reusable total.** If every consumer only takes the sum of all values, and the range target and exact integer literals account for the entire value and filter computation, compute one checked sum at construction. Pass the total through the original calls. Keep construction errors observable even for zero subsequent scans. Retain the ordered-list candidate for other reads or a planning decline. Overflow of the selected recipe still uses normal Python replay. A single short scan may not benefit.

These rewrites only run on a planning miss. Duplicate keys, altered indices, keys in predicates, unknown calls, exposed views, aliases and mixed mapping/list callers are outside the proof. The compiler still compiles the original tree for scope errors before accepting an alternative.

## Verification

- The [initial 18 controls](../.cache/publishcost/mapflow/parent.log) had two plans. The [ordered projection](../.cache/publishcost/mapflow/verifiedplans.log) added 16 while retaining both earlier recipes. Removing the identity generator reduced the mapping recipe from [1,140](../.cache/publishcost/mapflow/initial.log) to [944 bytes](../.cache/publishcost/mapflow/direct.log). The scalar variant takes 996 bytes.
- [Final decisions](../.cache/publishcost/maptotal/verified.log) selected 16 totals and seven ordered lists. The [candidate](../.cache/publishcost/maptotal/candidate-private.log) and [TrainReach](../.cache/publishcost/maptotal/release-private.log) private parsers produced identical recipe lengths and hashes for original and equivalent lowered source respectively. TrainReach published the equivalent recipes in a fresh private cache.
- [76 serial worker requests](../.cache/publishcost/maptotal/check.log) matched stock Python. Two equivalent controls shared one identical script, so 23 cases produced 22 distinct worker scripts. Malformed inputs, zero range step, wide sums and eager division by zero fell back. The next valid request reused native code in each sequence. The [worker harness](../.cache/publishcost/maptotal/check.py) also checked the saved stock digest for the mapping program.
- [Independent checks](../.cache/publishcost/maptotal/independent.log) matched 36 generated inputs across signed ranges, filters and forwarding. All planned. Eighteen also matched as scalar totals. The rewrite rejected 108 invalid projections. All nine earlier dictionary index controls stayed on the existing planner. Integrated executable coverage of those indices remains mandatory.

## Performance bounds

The [worker diagnostic](../.cache/publishcost/maptotal/repeat.log) alternated equivalent value-list and total scripts for six requests after publication and entry. Times are median resident request milliseconds, with gaming limits active.

| Input | Ordered values | Total |
| --- | ---: | ---: |
| Saved mapping program | 0.2361 | 0.2268 |
| 90 values, one scan | 0.2296 | 0.2412 |
| 100 values, 1,800 scans | 0.2901 | 0.2321 |
| 513 values, 400 scans | 0.3079 | 0.2289 |
| 8,000 values, three scans | 0.2513 | 0.2413 |

[Single process pairs](../.cache/publishcost/maptotal/process.log) used the private child flag to suppress detached training. These observations use the released launcher with equivalent lowered source in the last column. Each cell gives fresh / repeat milliseconds.

| Input | Stock | Bundled | Original on TrainReach | Equivalent on TrainReach |
| --- | ---: | ---: | ---: | ---: |
| Saved mapping | 22.88 / 21.50 | 19.95 / 16.66 | 40.95 / 20.23 | 24.66 / 47.93 |
| 513 values, 400 scans | 36.39 / 47.29 | 26.54 / 23.00 | 36.50 / 41.93 | 38.24 / 6.48 |

Both equivalent programs reported native-cold followed by native-run with only the executable in its directory. The first isolated mapping repeat was slow. [Three further launches per script](../.cache/publishcost/maptotal/recheck.log) with public explicit native flags gave medians of 6.17 and 6.12 ms. Different source, launch flags and noisy single observations prevent an integrated speedup claim. Planning overhead and short single scans deserve separate measurements.

## Integration

27. [mapflow.patch](../.cache/publishcost/mapflow.patch) SHA-256 `468d5fd514f5fd9f7a0bac2d84caaa7d147eb900357e1967353c12bee500bf9d`. [Manifest](../.cache/publishcost/mapflow.json), [replay](../.cache/publishcost/mapflowstack.py), [423 passes and 53 skips](../.cache/publishcost/mapflow-stack-392432-tests.log).
28. [maptotal.patch](../.cache/publishcost/maptotal.patch) SHA-256 `dbf975b0e267d900ffa134e1163c897313ef17db42968de83e1915e6267a1db4`. [Manifest](../.cache/publishcost/maptotal.json), [replay](../.cache/publishcost/maptotalstack.py), [49 files verified](../.cache/publishcost/maptotal/replay.log) in stack-472048. [435 passes, 53 skips](../.cache/publishcost/mapflow-stack-472048-tests.log).

Recheck claims and hashes before applying the stack. Retain reviewed Whole 46 and siteclear. Check the corrected dictionary indices first on the integrated build. Pass its executable path to both the [worker](../.cache/publishcost/maptotal/check.py) and [short process](../.cache/publishcost/maptotal/process.py) scripts to switch to original sources. Complete the serial release gates, stock/bundled/prior process comparisons and real promotion checks before advancing the baseline.

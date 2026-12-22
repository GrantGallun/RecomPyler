# Windows integration checkpoint, December 21

Gate47 is a local release candidate. TrainReach remains the shared baseline. The two staged trees leave the live compiler and unrelated work intact. Git HEAD `9e14059ab316e4c38e80641c87c687e642a62602` alone cannot reproduce this checkout.

## Inputs and scope

The [staging script](../.cache/gate46/stage.py) checked the TrainReach archive SHA-256 `5de1507bb6f12071712091ad61950bbb814f6fea23f4f43a3129b8b1258b2887` and its 297 source and launcher inputs. It staged two Windows builds with the sibling PGO runtime. The first staging attempt omitted three guides. After including the guides the complete release builds and smoke checks passed.

* [Gate46](../.cache/gate46/build.log) isolates Whole 46 with its dictionary review correction. Keep these together. [Source verification](../.cache/gate46/source_check.log) covered 293 packaged sources, with six [launcher inputs](../.cache/gate46/inputs.json). ZIP SHA-256 `1e2c1790bd7feb26bd4085c5533218a7c22423951d7edc59728d6896321ddc6e`. The [11 dictionary tests](../.cache/gate46/dictionary2.log) and [155 broader tests including those 11](../.cache/gate46/whole.log) passed.
* [Gate47](../.cache/gate47/build.log) combines the reviewed changes with the remaining work on native planning, helper lowering, training, cached calls, default arguments and imports. The [full replay](../.cache/gate46/stage47.log) covers 47 patches across 62 paths. [Source verification](../.cache/gate47/source_check.log) covered 296 packaged sources, with six [launcher inputs](../.cache/gate47/inputs.json). [ZIP](../.cache/gate47/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `fff458b1187c6ebe3ed361c6ee6b79da643cec61b664655964711373cfc2105d`.

## Semantics and native execution

The [last patch](../.cache/publishcost/importguard.patch) defers a cold compile if the import hook changed since monitoring began. It preserves cached hits and permits another attempt after restoration. A successful native entry clears RecomPyler's local call probe. [Focused checks](../.cache/publishcost/importguard/tests.log) passed 184 tests and [holdouts](../.cache/publishcost/importguard/holdouts.log) preserved another tool's monitoring. The existing 64-call limit still prevents late promotion at the same site after 65 deferrals.

The combined build passed [162 focused checks](../.cache/gate47/whole.log). Five [real worker scripts](../.cache/gate47/controls.py) each ran with a fresh and a populated cache. [Gate47 matched all ten stock outputs](../.cache/gate47/controls.log). TrainReach missed seven. Two tuple subclass cases returned 136000 instead of 8512 on both launches and invoked extra methods. Gate47 produced 8512 with no extra callbacks and reused the compiled entry on repeat. The other corrections avoid observable truth tests or imports. The explicit math import remained observable and restoring the importer enabled two native hits on the first launch.

The [serial release audit](../.cache/gate47/audit.log) used `tools/kernel_lab/verify_native_release.py --baseline .cache/trainreach --candidate .cache/gate47 --fixtures .cache/parity-1215/fixtures --serial`. All 477 outputs matched, all 168 function records were unchanged and all 114 checks passed. Worker residency stayed at 151 of 159 applications. Residency alone does not establish native completion or independence from the interpreter.

All [37 opcode controls](../.cache/gate47/opcodes.json) retained native reuse with four rounds and three steady executions.

## Whole-process results

The [driver](../.cache/gate47/bench.py) rotated stock Python, bundled Python, TrainReach and Gate47. Each trial started in an empty directory. Each launch ran in a fresh process without statistics and waited for descendants before the next launch. All 1,632 launches agreed on stdout within each trial. The [observations](../.cache/gate47/bench.json) and [summary](../.cache/gate47/stats.log) use the [TrainReach method](NATIVE-TRAINING-ENTRIES-2026-12-20.md). Geometric means of ratios of program medians follow. Above 1 means Gate47 took less time. The first four columns of ratios compare with TrainReach. Through exit and sequence include background work. Foreground measurements exclude it.

| Group | Fresh foreground | First through exit | Repeat foreground | Full sequence | Repeat vs stock | Repeat vs bundled |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Three digit workloads | 1.031 | 1.151 | 1.012 | 1.051 | 1.048 | 0.999 |
| Four short generators | 1.094 | 3.018 | 0.995 | 1.852 | 0.942 | 0.836 |
| Five controls | 1.000 | 1.378 | 0.985 | 1.216 | 0.926 | 0.835 |
| Six changing generators | 0.977 | 0.977 | 0.989 | 1.031 | 1.377 | 1.326 |
| Three consistently sparse generators | 1.046 | 1.021 | 0.979 | 0.996 | 0.896 | 0.788 |

First launch through worker exit improved in 31 of 32 short generator pairs. Even so, stock took only 56% of Gate47's time on that measure. Changing inputs ran sparse, dense, dense, dense, sparse. The first dense process through worker exit improved in 23 of 24 pairs, but stock took only 46% of Gate47's total sequence time. Dense repeat wins against Python were already present on TrainReach. Individual [timings](../.cache/gate47/bench.log) include a reverse loop whose repeat median increased from 50.76 to 55.40 ms. Small differences need replication.

Keep the staged build separate pending repeat checks, native completion counts for changing inputs, the remaining integrated holdouts and a fresh handoff and input check before promotion. No broad performance claim follows from this targeted set.

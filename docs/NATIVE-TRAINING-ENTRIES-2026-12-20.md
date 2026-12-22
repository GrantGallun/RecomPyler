# TrainReach · train only reachable native entries

December 20, 2026. Starting point [Join51](NATIVE-INTEGER-REDUCTIONS-2026-12-20.md). The [TrainReach release](../.cache/trainreach/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `5de1507bb6f12071712091ad61950bbb814f6fea23f4f43a3129b8b1258b2887`. Its [manifest](../.cache/trainreach/source-state.json) records 292 packaged source files and the launcher inputs. Historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602` predates both releases. Preserve local changes and the release directories together.

## Where the work went

The [Join51 feedback captures](../.cache/trainreach/entries.log) show four of the eight full programs spent 164–183 ms after first exit to deliver zero usable typed entries. The [instruction trace](../.cache/trainreach/shape.log) explains three of them. The outer generator crossed the hot threshold at a backward jump. Its resume was cold. The helper constructed a nested function before reaching a useful return. The inner generator's resume step was too small. The scheduler saw specialized instructions in all three places and started a compiler child. The emitter had no useful entry to install.

The [late-input control](../.cache/trainreach/late.log) exposed another cost. With a generator function or expression, consume one result in 3,200 iterations, then change the argument to consume every result. Join51 delivered an empty cache and skipped discovery on the dense follow-up. With dense input first, the same source completed 3,200 native resumes without a miss. A source-wide negative decision was premature.

## Shared rules

* The [foreground monitor](../src/recompyler/_run_training.py) retains generator backedges for accounting and discovery. A backedge alone no longer triggers an exit job. A hot start, resume, ordinary loop, first-tier observation or existing layout can still trigger publication. This decision is specific to the current observations.
* The [worker](../src/recompyler/_run_cache_worker.py) and [publisher](../src/recompyler/ir/typed_cache.py) share [entry eligibility](../src/recompyler/ir/_adaptive.py) before type evidence. Coroutine and async-generator frames have no supported trained entry. Generator frames need a start or resume, and retain the existing minimum of 16 instructions in the innermost loop around a yield. Unknown step lengths remain eligible.
* For a short ordinary start without exception regions, an unconditional `MAKE_FUNCTION` before any branch or return stops the [typed compiler](../src/recompyler/ir/typed.py). The screen uses the shared 48-operation threshold with bytecode words as a conservative size bound. A possible bypass or observed ordinary loop keeps the candidate. Keep nested observations and cold callees intact when any entry qualifies. The lightweight worker still validates dependencies even when no compiler subprocess is needed.

The launcher and whole-program planner are unchanged. Ordinary scripts keep the Python startup contract. Explicit native runs still require opt-in. These results concern hosted frame entries, separate from executable-only runs and resident worker routes.

## Validation

[Two worker regressions](../.cache/trainreach/red.log) and [two CLI regressions](../.cache/trainreach/sparse-red.log) reproduced before their fixes. A first CLI rerun after changing compiler sources could not load the existing adapter. After rebuilding the adapter and package, both [promotion cases](../.cache/trainreach/sparse-release.log), [21 focused checks](../.cache/trainreach/focus.log), [58 selected CLI tests](../.cache/trainreach/cli.log) and [160 related tests](../.cache/trainreach/portable.log) passed. The selections overlap. See the [worker tests](../tests/test_worker_admission.py) for dependency invalidation and the [process tests](../tests/test_typed_run_cli.py) for late promotion and sparse reuse after training.

The [packaged replay](../.cache/trainreach/again.log) left no ready marker after the first sparse launch, trained on the next dense input and completed 3,200 native resumes on repeat for both generators. [The eight earlier programs](../.cache/trainreach/newentries.log) retained all four populated entry sets. The three digit reductions skipped LLVM compilation and delivered no typed module. Mixed tilings still emitted an empty pack. Its ordinary loop has a valid backedge and needs a deeper profitability check.

The [independent controls](../.cache/trainreach/controls.py) exercised six changing generators, four small generators, an empty input and a factory with a branch around it. All 192 launches matched across stock Python, bundled Python, Join51 and TrainReach. On the first dense repeat, [four cases](../.cache/trainreach/controls.log) completed 420,000 native resumes each and two completed 210,000 each. All six had zero misses. Join51 used warm passthrough after the sparse first run.

The [serial audit](../.cache/trainreach/audit.log) compared `--baseline .cache/join51 --candidate .cache/trainreach --fixtures .cache/parity-1215/fixtures --serial`. All 477 application outputs and 168 function records matched. All 114 checks passed. Worker residency stayed at 151 of 159. All [37 opcode controls](../.cache/trainreach/opcodes.json) retained native reuse.

The [first 50 checks](../.cache/trainreach/batches.log) and [final generator resume](../.cache/trainreach/last-resume.log) passed in small processes. A [mixed test group](../.cache/trainreach/batch-50.log) initially failed eight assertions about compiled calls, with correct Python values. The [build signatures](../.cache/trainreach/abi.log) showed that the checkout's optional heap extension matches stock Python. The PGO fork correctly declined its built-in guards. Per the [release builder](../tools/build_release.py), keep that extension untouched. All 12 generator loop-else tests passed with [stock plus checkout](../.cache/trainreach/heap-stock.log), [PGO plus Join51](../.cache/trainreach/join51-heap.log) and [PGO plus TrainReach](../.cache/trainreach/trainreach-heap.log). Both packaged versions also passed the same mixed group.

## Ordinary launches

The [timing driver](../.cache/trainreach/bench.py) rotates stock and bundled Python with Join51 and TrainReach. Each trial uses one fresh directory per build and checks output digests against all other executables. Every launch starts a separate process with no diagnostic flags. Each process tree drains before the next launch. The Windows job tracker polls every 10 ms, so small drain differences include polling noise. The separate WSL project was left alone.

Use four rotations for the three digit workloads and changing inputs. Use eight for the shorter controls. Times below are medians in milliseconds. Fresh measures the first foreground process. Through exit includes waiting for descendants of that process. Repeat averages the two repeat foreground processes per trial. For changing inputs, the first launch is sparse, the second is dense and eligible for training, the next two are dense repeats and the last returns to sparse. The three `_thin` rows stay sparse throughout. The [raw observations](../.cache/trainreach/bench.json) and [group summaries](../.cache/trainreach/stats.log) use geometric means of program median ratios.

All 1,632 launches matched. Across the three digit workloads, foreground measured 0.998× fresh and 0.984× repeat vs Join51. Counting first launch through trainer exit measured 1.190×, with all 12 pairs faster. The corresponding first-launch CPU ratio was 1.160×. The four independent short generators measured 0.998× fresh, 1.014× repeat and 2.558× through trainer exit, winning all 32 pairs on the latter measure. Both groups still lost to stock and bundled Python through trainer exit. The five controls measured 1.025× fresh, 1.000× repeat and 0.973× through trainer exit vs Join51.

For the six changing generators the first sparse process measured 1.295× vs Join51 and 11.858× through trainer exit. The first dense process then cost 319–415 ms through trainer exit vs 44–86 ms on Join51. **Dense repeats measured 1.314× vs Join51, 1.379× vs stock and 1.306× vs bundled Python.** All 24 repeat pairs beat Join51. Charging all five launches including drain measured 0.852× vs Join51, losing all 24 pairs. The later compilation is a real cost even when the user sees it asynchronously.

The three consistently sparse variants measured 4.524× for the entire three-process sequence including drain vs Join51. With no cache marker each subsequent sparse process still discovers candidates, so individual sparse repeats measured 0.878×. These cases favor a cheaper way to detect a later increase in yield frequency.

| Program | Fresh Join51 | Fresh TrainReach | Through exit Join51 | Through exit TrainReach | Repeat stock | Repeat bundled | Repeat Join51 | Repeat TrainReach |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| n030 | 575.57 | 585.01 | 764.31 | 639.35 | 603.13 | 575.35 | 571.90 | 582.38 |
| a0301 | 397.97 | 411.83 | 577.06 | 476.17 | 394.42 | 386.92 | 376.69 | 384.82 |
| a0341 | 1045.33 | 999.33 | 1225.27 | 1052.97 | 1025.78 | 1028.34 | 1025.52 | 1033.49 |
| squares | 27.11 | 26.09 | 203.51 | 81.28 | 15.92 | 14.12 | 17.17 | 16.71 |
| product | 25.01 | 24.77 | 203.63 | 79.65 | 16.62 | 13.83 | 20.02 | 18.52 |
| count | 20.88 | 20.71 | 194.57 | 74.71 | 15.78 | 13.92 | 14.54 | 14.68 |
| mapping | 24.55 | 26.15 | 208.71 | 81.32 | 16.39 | 14.63 | 15.45 | 16.06 |
| empty | 27.84 | 25.88 | 82.70 | 89.44 | 15.90 | 14.24 | 17.50 | 17.78 |
| branch | 24.26 | 24.24 | 24.29 | 24.27 | 16.72 | 14.97 | 17.51 | 18.01 |
| n120 | 22.96 | 22.78 | 278.11 | 281.41 | 15.38 | 14.06 | 17.26 | 17.08 |
| n116 | 24.34 | 23.94 | 344.67 | 354.98 | 16.04 | 15.01 | 18.06 | 17.80 |
| n117 | 26.17 | 25.55 | 224.95 | 229.43 | 16.49 | 14.64 | 16.02 | 15.76 |
| filter | 23.13 | 16.68 | 217.68 | 16.70 | 85.38 | 80.56 | 81.01 | 71.86 |
| expr | 23.71 | 18.05 | 198.04 | 18.07 | 65.03 | 61.72 | 62.67 | 43.48 |
| reverse | 20.80 | 17.19 | 207.35 | 17.22 | 76.79 | 72.51 | 78.36 | 51.84 |
| bounds | 20.79 | 16.94 | 210.57 | 16.97 | 91.56 | 88.06 | 82.81 | 62.53 |
| noresume | 24.22 | 18.32 | 208.83 | 18.34 | 46.56 | 42.69 | 42.33 | 35.07 |
| odd | 24.15 | 18.29 | 209.53 | 18.32 | 46.90 | 45.43 | 45.82 | 34.95 |
| filter_thin | 22.25 | 15.78 | 215.74 | 15.80 | 16.02 | 15.07 | 15.56 | 16.34 |
| expr_thin | 23.22 | 18.98 | 198.49 | 19.01 | 15.61 | 13.63 | 14.26 | 17.65 |
| odd_thin | 24.54 | 19.33 | 214.51 | 19.35 | 16.69 | 14.28 | 16.26 | 18.49 |

## When does training pay for itself?

The [longer sequences](../.cache/trainreach/runs.py) start from a new directory with the sparse input, then use one dense training opportunity and 16 more dense processes. Each of four trials alternates the order of Join51 and TrainReach. The [864 processes](../.cache/trainreach/runs.json) matched between releases. Total time sums foreground and background drain on every launch. The two time columns show milliseconds for all 18 launches by median. Ratios are medians of paired totals at the indicated count of dense repeats after the first dense run. Break-even is the earliest repeat with a median win sustained through all remaining measurements in this experiment.

| Program | Break-even | Join51 ms | TrainReach ms | 0 repeats | 2 | 4 | 8 | 16 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| filter | Over 16 | 1501.5 | 1543.25 | 0.6394 | 0.7512 | 0.8296 | 0.9212 | 0.9633 |
| expr | 6 | 1312.93 | 1097.95 | 0.7131 | 0.8436 | 0.9426 | 1.0754 | 1.1935 |
| reverse | 6 | 1474.27 | 1263.28 | 0.7176 | 0.8665 | 0.9551 | 1.0704 | 1.1647 |
| bounds | 5 | 1758.58 | 1415.89 | 0.7354 | 0.8903 | 0.9985 | 1.1258 | 1.2309 |
| noresume | 9 | 1062.17 | 975.54 | 0.7319 | 0.8246 | 0.8953 | 0.9989 | 1.0891 |
| odd | 8 | 1065.46 | 973.63 | 0.7305 | 0.8323 | 0.9269 | 1.0183 | 1.0963 |

Five programs broke even after five to nine dense repeats. The filter still lost after sixteen. The geometric mean of [paired medians](../.cache/trainreach/runs.log) reached 1.033× at eight repeats and 1.119× at sixteen, with 21 of 24 wins at sixteen. These comparisons describe the measured inputs, with background work charged before starting the next process. They cannot predict the number of future calls.

## Follow-up

Measure how much of dense publication is spent importing the compiler, planning, generating the object and preparing the cache. Compare the value of reusing an existing object before paying another compiler startup. Investigate a lighter way to notice hot resumes without monitoring every sparse invocation. Check mixed modules where a different hot function, dependency or layout can still complete publication before the generator is ready. Keep first-tier work and useful late promotions. Differentiate cold script startup, training CPU, warm entries and interpreter-free worker routes in each comparison.

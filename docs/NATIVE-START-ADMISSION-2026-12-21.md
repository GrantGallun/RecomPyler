# Start77 · Ordinary call admission · December 21, 2026

[Release](../.cache/start77/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `36e9408c5578f8972ed275e04d499146eae0f9c44b4c724fe9a5acf4f2124e0e`. Reference [Frame76](NATIVE-FRAME-SHARING-2026-12-21.md). The only packaged source change is in [automatic training](../src/recompyler/_run_training.py). The native launcher remains opt-in. Ordinary scripts retain interpreter startup, Python hooks and Python fallback.

## Why wait for more calls

[One independent example](../.cache/start77/later.py) begins with 23 calls to a scalar helper. Frame76 trains a pack containing just that helper. Loading the pack on the next input closes discovery for the entire script. Even a loop of 1.8 million iterations then runs in Python. [Process traces](../.cache/start77/probe.log) show how the prior pack registers one function and the new pack registers two.

For initial automatic training, an ordinary function start still becomes eligible at 16. Keep observing that site up to the existing 64-start threshold if it is the only kind of evidence so far. A sustained site admits the full snapshot, including peers that reached only 16. A qualifying loop, generator start, resume or other established training candidate also admits the job. Width sampling, early helper installation and loop accounting still run at the original threshold. If only brief calls qualify, report the number of deferred start sites under `--stats` and leave discovery open. The rule is independent of the script name, source and arguments.

This decision leaves the prior handling for eager and disabled JIT, full dependency mode, retraining, generator watches, synthetic observations, installed handles and attempted compilation. The [regressions](../tests/test_run_start_admission.py) exercise 15, 16, 17, 23, 63, 64 and 65 calls, both peer orders, later promotion, warm use, changing back to short inputs and explicit policy controls. The cost is up to 48 additional monitoring callbacks per eligible site and renewed discovery on repeated small launches.

## Ordinary processes

[Four rotating orders](../.cache/start77/series.py) per sequence. Each order starts with an empty private cache. Each process finishes, including its descendants, before the next launch. Timed runs have statistics disabled. All output digests matched stock, including later inputs. [Median sequence times](../.cache/start77/series.log) in ms include background drain.

| Sequence | Stock | Bundled | Frame76 | Start77 |
| --- | ---: | ---: | ---: | ---: |
| Two short, five numeric loops, one short | 439.2 | 440.3 | 659.3 | 413.3 |
| Eight tiny simulations | 116.9 | 104.1 | 387.3 | 130.6 |
| One tiny simulation then five larger | 191.4 | 189.1 | 455.5 | 548.8 |
| Five runs at 64 calls | 70.1 | 61.6 | 283.5 | 283.4 |
| Four large numeric loops from the outset | 317.5 | 324.3 | 358.8 | 356.6 |

The first large numeric loop took 80.5 → 24.4 ms in the foreground. Later repeats reached 14.2 ms. Training moved from 208.5 ms on the first short run to 285.6 ms on the first large run. The tiny simulation avoided 263.5 ms of initial drain but repeated in roughly 16.1 ms instead of 14.2 ms. An indefinitely repeated small input can lose.

The changing simulation is a counterexample. On large input [Frame76](../.cache/start77/times/late/frame76r/trace) had 20 successful calls before retiring the wrapper. [Start77](../.cache/start77/times/late/start77/trace) had 26,000 successful calls across the wrapper and two methods. Steady repeats stayed near 36 ms and training cost rose from 252.1 to 340.7 ms. The extra native completions had little value. At 64 calls both releases also spend over 200 ms on a helper with no obvious repeat payoff. This admission rule addresses premature closure, and a count alone cannot establish profitability.

[Post-integration comparisons](../.cache/start77/paired.log) used four alternating release pairs per program on eleven ordinary workloads, one fresh process and three repeats per release per pair. [Totals](../.cache/start77/report.log) include drain on **every** process, which matters when training moves to a later input. Fresh foreground fell from 1,815.76 to 1,810.63 ms. Repeat foreground rose from 4,736.50 to 4,840.98 ms (+2.2%). Combined drain fell from 37,873.30 to 37,192.97 ms. Total elapsed time fell 1.31%, from 44,425.57 to 43,844.57 ms. Avoided work on the small runs drove the saving. The larger simulation saw little change. Meteor's repeat median increased from 81.82 to 87.44 ms despite unchanged admission and entry records. The 16-program [trace comparison](../.cache/start77/times.log) matched 86 other records exactly.

The improvement is worth keeping for later discovery and lower total cost on short runs. It is a small overall result with a real tradeoff for repeated short scripts. Measurements on this machine do not establish a general repeat win.

## What 159 means in practice

The worker histories reached 159/159 with [Sequence72](NATIVE-SEQUENCES-2026-12-21.md). The first worker request still uses a child. The second completes natively and the third reuses the plan while running the application again. The worker test does not measure ordinary script startup or universal Python support.

The [integrated process comparison](../.cache/start77/portfolio.py) used all 159 original fixtures. It rotated implementation order by script and used one fresh and one repeat process per implementation with statistics disabled. The [independent digest check](../.cache/start77/score.py) confirmed 159 source and 1,590 stdout digests. All three compiler releases used explicit `run --native`. The [totals](../.cache/start77/score.log) below are seconds summed across programs. Drain covers both processes and is outside foreground time.

| Implementation | Fresh | Repeat | Drain | Both with drain |
| --- | ---: | ---: | ---: | ---: |
| Stock | 11.918 | 11.587 | 0.010 | 23.515 |
| Bundled | 12.141 | 11.756 | 0.010 | 23.908 |
| Callguard | 5.175 | 2.849 | 28.412 | 36.436 |
| Frame76 | 4.318 | 1.248 | 0.010 | 5.576 |
| Start77 | 4.294 | 1.249 | 0.010 | 5.553 |

Start77 beat stock on 152 fresh launches and all 159 repeats. Ratios of summed foreground times were 2.78× and 9.28×. Geometric means were 2.27× and 8.43×. The explicit route is effectively unchanged from Frame76. This single pass provides direction, with insufficient precision to attribute small changes. The 61 programs outside Callguard's reuse set accounted for 28.406 s of its drain. Their combined fresh and repeat time including drain fell from 32.961 s under Callguard to 2.172 s here. On the original set of 98, performance was mixed.

[Fresh losses](../.cache/start77/portfolio.log) against stock were DeltaBlue, ref_sparse, ref_fallback, escaping_windows, barnes_hut, variant_windowlen_direct and 10_ray_oop. The largest was 22 ms on DeltaBlue. [Four additional orders](../.cache/start77/explicit.log) put DeltaBlue at 49.00 ms fresh and 7.22 ms repeat versus 25.97 and 25.70 ms for stock. For the larger simulation those times were 31.33 and 6.86 ms versus 61.21 and 60.91 ms. Interpreter-free repeats require a compatible plan and trusted-script opt-in.

## Verification and integration

- [Serial audit](../.cache/start77/audit.log) against Frame76 using [.cache/parity-1215/fixtures](../.cache/parity-1215/fixtures). All 477 outputs, 159 worker histories, 168 function records and 114 checks held. All [37 opcode controls](../.cache/start77/opcodes.log) retained reuse. The [direct planner comparison](../.cache/start77/payloads.log) preserved prior decisions and payloads.
- [280 separate variants](../.cache/start77/positive.log) passed fresh and isolated repeat. The [independent permutation checks](../.cache/start77/oracle.log), two inverted assertions and [six dependency checks](../.cache/start77/shadow.log) passed. [Eight alias controls](../.cache/start77/variants.log) preserved reference counts, exceptions, release order and entry records. [Mutation and loop probes](../.cache/start77/semantics.log) matched Python.
- The isolated and shared trees each passed [38 admission tests](../.cache/start77/shared-admission.log), [26 targeted training tests](../.cache/start77/shared-training.log) and [1,372 launcher tests](../.cache/start77/shared.log). The [38 historical cases](../.cache/start77/historical.log) returned the same 11 failure IDs as Frame76 and 27 passes. Six monitor tests use a mock with no builtins module. A [diagnostic copy](../.cache/start77/monitor_probe.py) supplying only that missing module [passed all six](../.cache/start77/monitor_probe.log). The original tests were left intact.
- [Patch](../.cache/start77/start.patch) SHA-256 `51772ef6eeb2d24158804b67411a6584e32f3ba3e2d19e73c8bda56f1b8e13d5`. [Prior source](../.cache/start77/previous.zip) retained. All 316 release inputs and the new test match after integration. Compare with `python -I -B .cache/start77/integrate.py --check` and `python -I -B .cache/start77/identity.py --shared`. The shared tree keeps Frame76's generated adapters and stamp. The release rebuild embeds its own provider timestamp and corresponding compiler digest. [Member comparison](../.cache/start77/members.log) checked the native libraries after normalizing timestamps, that digest and the build identity. The launcher recipe ABI is unchanged.

## Next investigation

Profile the ordinary compiler's high-cost, low-return training jobs. DeltaBlue still spent about 2.46 s training for roughly 26 ms repeat launches. Separate expensive analysis from native code generation and process startup. Look for a shared screen that can rule out unprofitable work while preserving useful peer entries, changed inputs and revisable assumptions. Check the Meteor repeat gap independently. Keep explicit native planning and ordinary startup contracts distinct.

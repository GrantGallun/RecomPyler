# WideProof · guarded integer floor division and remainder

December 20, 2026. The [MixedEdges](NATIVE-MIXED-RECOVERY-2026-12-20.md) release supplied both the physical baseline and the starting source manifest. WideProof uses the same Windows CPython 3.14 fork. The [ZIP](../.cache/wideproof/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `95a722d3c3b90c529ff94ec43515b1cc5be0c89c87711e49072241e9d38823aa`. The [source check](../.cache/wideproof/source_check.log) matched 290 packaged source files in the ZIP, extraction and working tree. The [manifest](../.cache/wideproof/source-state.json) records the five additional launcher build inputs. The only production deltas from MixedEdges are the typed planner and the frame provider. Git HEAD `9e14059ab316e4c38e80641c87c687e642a62602` is historical. Keep this local release and the uncommitted checkout together.

## One integer path

The [typed planner](../src/recompyler/ir/typed.py) now follows floor division and remainder when tracing real width observations back to source operands. Neither operation has an integer-specific adaptive opcode in the fork. Feedback still restricts propagation across addition, subtraction and multiplication. Range variables keep their checked narrow representation. A second use of a proven wide local can reach the same guard even when that use produces a small result. Width is evidence for choosing a representation. Each boxed operand still needs an exact integer type check.

The [frame provider](../src/recompyler/_source_frames_native.c) resolves all five integer slots by name from the current runtime. Ordinary and augmented operators share operand order, boxing, release and error handling. After type checks, require a nonzero divisor with magnitude strictly below 2³⁰. Check signed bounds for an unboxed divisor and a digit count of one for a boxed divisor. This includes negative divisors and excludes zero. Check before boxing or consuming operands, so a miss resumes at the original operator with both inputs live. The fork's multidigit paths can check signals or call Python for very large division. The one-digit path avoids those callbacks. Direct integer slots still depend on the fork's object representation and arithmetic implementation.

## Regression found before promotion

The [first candidate](../.cache/widediv/cli.log) matched the worker panel but retired a checked start after 16 misses on a bounded sum of powers. The planner already marks integer powers as potentially wide. Following this prediction through a remainder changed the reduction's representation even when no wide integer was observed. The [isolated regression](../.cache/widediv/focus.log) also reproduced this with a wide local unrelated to the reduction. WideProof keeps the observed source closure separate from predicted growth. Only a connected input or result can trigger the new path. WideDiv is rejected.

[Direct checks](../tests/test_typed_wide_feedback.py) cover both assignment forms, positive and negative boundaries for constant and variable divisors, integer subclasses, reflected calls, non-integers, large divisors and original exception arguments. [CLI checks](../tests/test_typed_run_cli.py) train on ordinary wide inputs, reuse the same cache for small values and run a reflected method followed by division by zero after a successful prefix. The [focused rerun](../.cache/wideproof/focus.log) passed all 19 checks.

## Independent program behavior

The [probe](../.cache/wideproof/probe.py) launched ten programs without injecting any width hints. [All 492 runs](../.cache/wideproof/probe.log) matched across stock Python, bundled Python, MixedEdges and WideProof. The [full record](../.cache/wideproof/probe.json) includes signed divisor boundaries, huge values, changing widths, reflected methods, exceptions, zero, floats, booleans and missing operands.

In eight programs, MixedEdges retired both the start and the loop after 16 misses each on wide repeats. WideProof completed all 1,400 loop entries with zero loop misses after the small start retired. The [switching quotient](../.cache/wideproof/probe/quot/wideproof/3-switch.log) finished 984 calls through the small start and 416 through the loop. The separate [rolling remainder](../.cache/wideproof/probe/rolling/wideproof/2-small.log) still used the loop on small data on both builds.

Two controls retained fallback. A sum of bounded remainders taken directly from indexed values never exposes a wide local. Iterating over the same wide integers with a named local does provide evidence. A constant divisor of 2³⁰ + 1 exceeds the slot guard. Neither control earns credit as a native improvement.

## Validation and integration

[Serial verification](../.cache/wideproof/audit.log) used `--serial --baseline .cache/mixededges --candidate .cache/wideproof --fixtures .cache/parity-1215/fixtures`. It matched 477 outputs and 168 function records. All 114 checks passed. The resident worker retained 151 of 159 applications. [All 37 opcode controls](../.cache/wideproof/opcodes.json) retained reuse over four rounds with three steady requests per round. These are worker results. They do not imply standalone execution or measure foreground launches.

The selected [CLI suite](../.cache/wideproof/cli.log) passed 52 checks and the [related suite](../.cache/wideproof/portable.log) passed 147. The related suite includes the direct width checks. The [174 compiler checks](../.cache/wideproof/batches.log) passed in groups of at most ten. These suites overlap.

[Version changes](../.cache/wideproof/versions.log) covered quotient, remainder and the paired reduction in both installation orders. On each shared cache root the second version published its own typed module. Switching back selected the original behavior in both directions. All 36 release launches matched the stock output including calls that used a reflected method before a later exception.

[Seven ordinary applications](../.cache/wideproof/entries.log) retained all 66 entry records with 151,206 attempts, 805 misses and 36 retirements. All 15 distinct multi-entry payloads remained, with [aggregate module size](../.cache/wideproof/reach.log) changing from 1,274,636 to 1,274,233 bytes. The [24 paired repeats](../.cache/wideproof/repeat.log) per application measured 0.998× wall time and 0.995× cycles against MixedEdges on the geometric mean of paired medians. WideProof won 85 of 168 elapsed-time comparisons. Treat the result as parity.

## Whole-process measurements

Each row uses the same input script on stock CPython 3.14.4, bundled Python, MixedEdges and WideProof. [Fresh roots](../.cache/wideproof/time.py) rotate the launch order in eight rounds and wait for each child process tree to exit before starting another launch. The first column group measures elapsed foreground time on an empty cache. Drain measures the additional time after the foreground exits. Repeat uses the mean of two wide launches on the trained root, separated by a switching launch and a small-input launch. Table entries are medians in milliseconds. The [measurements](../.cache/wideproof/time.log) include both control cases. The user's separate WSL workload was left running. Small differences can be scheduling noise.

| Program | Fresh stock | Bundled | MixedEdges | WideProof | Drain MixedEdges | Drain WideProof | Repeat stock | Bundled | MixedEdges | WideProof |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| quot | 36.85 | 34.28 | 50.36 | 55.55 | 548.42 | 531.28 | 36.31 | 34.94 | 42.17 | 36.14 |
| average | 34.78 | 31.57 | 45.07 | 48.05 | 432.42 | 471.25 | 40.24 | 32.43 | 36.37 | 34.07 |
| rem | 32.59 | 29.92 | 46.67 | 47.14 | 486.59 | 474.76 | 34.10 | 31.51 | 34.09 | 33.12 |
| rolling | 37.00 | 35.01 | 54.39 | 54.64 | 499.29 | 512.26 | 37.41 | 37.13 | 41.00 | 36.84 |
| weighted | 44.18 | 43.23 | 62.35 | 59.49 | 436.03 | 452.50 | 45.57 | 43.14 | 46.80 | 45.91 |
| divmodpair | 41.14 | 37.63 | 51.87 | 58.40 | 469.14 | 474.50 | 39.18 | 41.29 | 44.75 | 38.03 |
| index | 29.25 | 28.08 | 41.18 | 41.66 | 411.58 | 410.39 | 29.31 | 29.70 | 34.38 | 30.12 |
| walk | 27.50 | 24.37 | 37.79 | 37.52 | 395.44 | 398.41 | 24.82 | 23.57 | 26.08 | 25.48 |
| bounded | 30.20 | 25.77 | 41.98 | 39.61 | 424.09 | 429.31 | 28.06 | 25.62 | 29.89 | 31.60 |
| multi | 42.57 | 40.02 | 51.84 | 54.19 | 410.29 | 399.57 | 40.22 | 39.65 | 44.41 | 41.77 |

Speedups below divide reference time by WideProof time. Across the eight recovered programs, the geometric mean of per-program ratios of medians was 1.091× on repeat against MixedEdges, 1.023× against stock and 0.976× against bundled Python. The paired median comparison against MixedEdges was 1.101× with 51 of 64 wins. Foreground repeat cycles measured 1.114× by ratios of medians. Switching inputs measured 1.195× against MixedEdges.

Fresh foreground time measured 0.969× vs MixedEdges, 0.704× vs stock and 0.655× vs bundled Python. Through trainer exit the comparison with MixedEdges was 0.989×. Fresh foreground cycles were 0.992× and whole-tree CPU was 0.987×. Training takes hundreds of milliseconds beyond the first process, so the arithmetic gains do little for one-off runs.

Including both fallback controls, all ten programs measured 1.072× on repeat vs MixedEdges, 1.003× vs stock and 0.955× vs bundled Python. Fresh time for all ten was 0.976× vs MixedEdges. [Raw data](../.cache/wideproof/timing-quot.json) includes foreground time, foreground cycles, drain, tree CPU, output digests and typed payload sizes.

[Fixed populated roots](../.cache/wideproof/stable.log) use 24 alternating pairs per program per input mode, without diagnostic switches. Each launch includes process creation, runtime startup, loading code, running the program and exiting. The geometric mean of median paired ratios for the eight recovered programs was 1.085× on wide inputs with 130 wins in 192 pairs and 1.078× in foreground cycles. Mixed inputs with one long small interval measured 1.170× with 155 wins and 1.177× in cycles. Frequent width changes measured 1.116×. Negative inputs measured 1.076×. All-small inputs measured 0.999× with 94 wins. The quotient plus remainder reduction had the largest wide effect at 1.209×. The isolated remainder sum was close at 1.016×. The two controls together measured 0.998× on wide inputs. All ten measured 1.067× on wide, 1.130× switching and 0.995× on small inputs.

The [longer check](../.cache/wideproof/long.py) changes only the number of calls from 1,400 to 7,000. Each of the four runtimes has one untimed launch before eight rotated repeat measurements. Across the eight recovered programs, [ratios of medians](../.cache/wideproof/long.log) measured 1.178× vs MixedEdges, 1.162× vs stock and 1.117× vs bundled Python. WideProof won 53, 50 and 51 of the 64 elapsed pairs respectively. Against MixedEdges, quotient plus remainder fell from 126.22 to 94.39 ms and the named iteration remainder from 53.23 to 40.26 ms. The weighted quotient was slower at 143.86 ms vs 142.49 ms for MixedEdges, 136.28 ms for stock and 133.46 ms for bundled Python. Native completion alone cannot establish a speedup.

## Next work

The [isolated arithmetic experiment](../.cache/wideproof/isolated.py) postpones the numerator's unboxing for indexed remainder, then takes a digit-wise remainder on the wide branch for an exact one-digit divisor. Each stage shifts the previous unsigned remainder by 30 bits and includes one digit. The intermediate fits in 60 bits. Adjust signs once at the end. A [control run](../.cache/wideproof/digit_checks.log) matched 100 randomized arrays and 11 miss cases. [Fresh functions per input mode](../.cache/wideproof/isolated.log) gave 1.171 ms for 1,000 warm calls on wide data vs 5.946 ms on WideProof and 5.143 ms uncompiled. Small values regressed from 0.338 to 0.447 ms and large divisors stayed on fallback. The initial [sequential test](../.cache/wideproof/digits.log) had already retired the small baseline. Use the isolated measurement. This is a direct compilation experiment outside the release. Preserve the small path, guard model and sequence ownership before considering adoption.

The private Coverage 41 patch arrived after this build. Integrate it separately after checking the exact manifest, then revalidate worker and foreground behavior against WideProof. Its private package comparisons are independent of this release.

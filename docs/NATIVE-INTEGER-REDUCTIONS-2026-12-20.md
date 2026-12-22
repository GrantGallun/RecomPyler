# Join51 · closed integer reductions in complete programs

December 20, 2026. Integrated the frozen Whole 51 changes over [DigitRem](NATIVE-INDEXED-REMAINDER-2026-12-20.md) in the shared checkout. The [verified release](../.cache/join51/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `d3622a214bba69bf23353f15788003ca924073f3e392eb4a4c83f91799fff758`. The [source manifest](../.cache/join51/source-state.json) covers 292 packaged files and the launcher inputs. Historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602` predates both releases. Preserve the working tree and artifacts.

The [private measurements](whole51.md) used different archives. At integration the [frozen patch](../.cache/join51/whole51.patch) matched SHA-256 `1451204ec941006534f43de79fd97a5dc63215c2b11a055223a2935e4e14201e`. The sole existing file matched the expected preimage and the six new paths were vacant. The [applied files](../.cache/join51/integration.log) matched all seven normalized hashes. The measurements here use the shared releases only.

## What the compiler proves

The [planner](../tools/_native_run.py) first tries the existing recipe. Only consider a retry for a function-based driver with a possible generator reduction, import or list seed. Reject local dependencies, unsupported imports and known failures. The [new pass](../src/recompyler/_native_reductions.py) requires a closed program with one final print. It checks direct bindings and uses [shared tree operations](../src/recompyler/_native_tree.py) for driver recognition, generator inputs, fresh symbols and replacement. Compile the original tree to retain scope errors before sending the transformed tree through ordinary planning and checked code generation.

* Keep the outer iterable in its defining scope. Rename range targets privately. Preserve nested bounds, filter order and captures. Refuse ambiguous forward reads. Limit branch splitting to an isolated scalar choice.
* Build a literal prefix followed by a repeated integer with one allocation. Evaluate the count once and retain a prefix even when the repetition count is negative.
* Require nonnegative exact range inputs before replacing decimal strings with repeated quotient and remainder. Include one digit for zero. Admit bounded powers and complete, read-only decimal lookup tables.
* Only accept unshadowed direct calls from the built-in math module. Lower two-argument integer gcd to checked Euclidean arithmetic and fold literal factorials from zero through twenty. Preserve Python replay on a guard failure.

## Integrated checks

[394 focused tests](../.cache/join51/focus.log) passed, including the [new semantic tests](../tests/test_whole51.py) and closed-frame regressions. The [independent driver](../.cache/join51/hold.py) compared 48 responses with stock for output, exit code and the last error line. [Nine programs](../.cache/join51/hold.log) reached native reuse, including reversed loops, captures, zero raised to zero, negative repetition and signed gcd. Two overflow cases and five exceptions stayed on the child route. [35 earlier programs](../.cache/join51/prior.json) retained child, native and reused routes in order across 105 responses.

For each [pinned program](../tools/kernel_lab/whole51.json) the [executable-only check](../.cache/join51/bare.py) first used the installed package to create a fresh cache with `run --native`. An isolated copy of the launcher then ran the script twice with that cache. [All 16 repeats](../.cache/join51/bare.log) reported `native-run` and matched stock. The initial publication still needs the packaged runtime. A cache hit does not establish worker residency or a runtime-free cold launch.

The [serial audit](../.cache/join51/audit.log) compared `--baseline .cache/digitrem --candidate .cache/join51 --fixtures .cache/parity-1215/fixtures --serial`. All 477 application outputs and 168 function records matched. All 114 checks passed. The 151 resident applications out of 159 were unchanged. The eight new full programs are separate from this corpus. All [37 earlier opcode controls](../.cache/join51/opcodes.json) retained reuse. The [31 integrated arithmetic checks](../.cache/join51/width.log) passed, including indexed remainder and cached division guards.

## What changed in the worker

The [integrated comparison](../.cache/join51/whole51.json) used four alternating rounds per program. Each worker received a first request, a second request and two repeats. DigitRem started a child for all four. Join51 started one child, entered native code, then reused it twice. All 256 production responses matched stock. The median across the eight program medians fell from 484.82 to 94.71 ms on the first request and from 486.87 to 50.78 ms on repeat. Join51 won 26 of 32 cold pairs and 32 of 32 repeat pairs. The maximum-remainders program lost 2.01 ms on its first request by median.

The last three columns isolate computation. The [runner](../tools/kernel_lab/whole51.py) measures warmed calls in DigitRem's bundled Python and checks the answers. It times the outermost invocation of the native image with QueryPerformanceCounter in a disposable build of the Join51 launcher. Startup, planning, worker communication and output are excluded from those columns. All 476 probe responses matched stock. The five longer computations improved by 1.56× to 11.48×. The three tiny native computations take around one microsecond and are sensitive to timer quantization.

| Program | First DigitRem ms | First Join51 ms | Repeat DigitRem ms | Repeat Join51 ms | Python compute ms | Native compute ms | Compute ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Grid triangles (n091) | 766.26 | 150.80 | 737.51 | 105.54 | 720.26187 | 100.12800 | 7.19 |
| Maximum remainders (n120) | 37.43 | 39.44 | 30.18 | 0.28 | 0.04040 | 0.00110 | 36.73 |
| Single-colour tilings (n116) | 43.43 | 41.22 | 29.71 | 0.31 | 0.00935 | 0.00070 | 13.36 |
| Mixed tilings (n117) | 39.29 | 37.97 | 30.61 | 0.28 | 0.00645 | 0.00060 | 10.75 |
| Reduced fractions (a0731) | 792.03 | 385.77 | 786.83 | 346.39 | 523.24533 | 334.88293 | 1.56 |
| Digit powers (n030) | 571.95 | 115.80 | 576.50 | 68.91 | 539.07413 | 70.22465 | 7.68 |
| Power lookup (a0301) | 397.70 | 73.62 | 397.24 | 32.64 | 377.23198 | 32.87315 | 11.48 |
| Digit factorials (a0341) | 1013.62 | 141.89 | 1035.58 | 95.13 | 1015.38852 | 94.46177 | 10.75 |

The executed source profiles included `LOAD_NAME`, `STORE_NAME`, `STORE_DEREF`, `IMPORT_NAME` and `IMPORT_FROM` from the 51-instruction inventory. Only these closed program shapes have been demonstrated here. For example, a guarded import from built-in math gives no evidence of support for arbitrary module initialization.

## Whole-process comparisons

[Explicit native](../.cache/join51/native.py) and [ordinary script](../.cache/join51/ordinary.py) timings are separate. Each compares stock Python, the bundled Python executable, DigitRem and Join51. Rotate the four commands across four trials, each with a new cache and working directory per build. Run the same complete file three times per directory. Compare stdout digests across all twelve executions per trial, require success and empty stderr, and wait for descendants to finish after each process.

The tables show foreground milliseconds. Fresh times take the median of the four first launches. Repeat times average the next two processes within each directory and then take the median across directories. Aggregate ratios are geometric means of the eight per-program reference medians divided by Join51 medians. A paired win compares matching trials within the same program. Fresh means a new application cache, with no attempt to flush the OS file cache. The [summary script](../.cache/join51/stats.py) also measures first launch through descendant exit, with background completion polled every 10 ms. Small residuals include measurement overhead. The separate WSL project could add timing noise.

### Explicit native launch

Over all 384 [process launches](../.cache/join51/native.json) using `run --native` for both releases, Join51 measured **2.964× cold and 5.143× on repeat against DigitRem**. It measured 2.305× cold and 4.578× on repeat vs stock, and 2.175× cold and 4.395× on repeat vs bundled Python. All eight median repeats beat all three references. The five longer programs beat Python cold. The three shorter programs still lost to both Python builds on a fresh cache. The 0.36 ms fresh median advantage on single-colour tilings over DigitRem is within noise.

Fresh DigitRem foreground completion left 175–453 ms of background work by case median. Join51 recorded less than 0.1 ms per case median after exit on this route. These figures are separate from the foreground comparisons. The [paired counts](../.cache/join51/stats.log) show 29 of 32 fresh wins vs DigitRem and 32 of 32 repeat wins against each reference. Including drain, the first launch measured 8.503× vs DigitRem. Against stock, the five long cases measured 4.792× fresh and 5.807× on repeat. The three short ones measured 0.680× fresh and 3.080× on repeat.

| Input | Fresh stock | Bundled | DigitRem | Join51 | Repeat stock | Bundled | DigitRem | Join51 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Grid triangles (n091) | 676.97 | 721.95 | 721.77 | 126.56 | 696.25 | 737.14 | 738.45 | 105.50 |
| Maximum remainders (n120) | 19.15 | 16.29 | 30.35 | 26.56 | 16.05 | 13.79 | 21.48 | 5.17 |
| Single-colour tilings (n116) | 18.33 | 15.94 | 29.99 | 29.63 | 15.91 | 14.43 | 20.82 | 5.18 |
| Mixed tilings (n117) | 17.28 | 14.73 | 29.82 | 24.45 | 15.39 | 13.42 | 15.85 | 5.02 |
| Reduced fractions (a0731) | 531.00 | 558.56 | 807.65 | 378.77 | 546.14 | 557.05 | 694.82 | 349.68 |
| Digit powers (n030) | 588.48 | 551.38 | 582.59 | 97.71 | 573.83 | 548.41 | 567.33 | 76.25 |
| Power lookup (a0301) | 381.39 | 374.33 | 404.23 | 58.95 | 377.22 | 385.80 | 388.64 | 42.86 |
| Digit factorials (a0341) | 1019.72 | 986.67 | 1001.27 | 117.88 | 978.86 | 984.98 | 1002.18 | 101.25 |

### Ordinary script launch

All 384 [ordinary launches](../.cache/join51/ordinary.json) matched. The same programs with no switches measured 1.003× cold and 0.996× on repeat vs DigitRem, consistent with foreground parity. They measured 0.841× cold and 0.966× on repeat vs stock, and 0.786× cold and 0.929× on repeat vs bundled Python. The explicit native gains do not carry over to the default invocation.

Join51 left 174–503 ms of background work after the first ordinary process by program median. First launch through drain measured 0.964× vs DigitRem and lost 20 of 32 pairs. Four rounds with variable background load cannot distinguish a small change in training cost from noise. Avoid attributing a benefit to ordinary training on these data.

| Input | Fresh stock | Bundled | DigitRem | Join51 | Repeat stock | Bundled | DigitRem | Join51 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Grid triangles (n091) | 692.37 | 728.71 | 731.36 | 724.56 | 681.76 | 723.51 | 742.02 | 750.19 |
| Maximum remainders (n120) | 17.17 | 13.43 | 22.89 | 24.33 | 16.41 | 14.85 | 16.56 | 16.96 |
| Single-colour tilings (n116) | 18.25 | 15.47 | 27.06 | 25.04 | 16.40 | 14.49 | 17.54 | 17.99 |
| Mixed tilings (n117) | 16.66 | 14.32 | 23.74 | 23.12 | 15.94 | 13.93 | 14.95 | 14.48 |
| Reduced fractions (a0731) | 536.66 | 551.62 | 762.66 | 804.39 | 544.71 | 562.97 | 688.02 | 685.14 |
| Digit powers (n030) | 575.52 | 545.89 | 558.85 | 563.67 | 569.10 | 558.94 | 560.21 | 544.26 |
| Power lookup (a0301) | 382.25 | 384.63 | 385.55 | 383.36 | 380.86 | 378.63 | 368.44 | 375.24 |
| Digit factorials (a0341) | 1012.79 | 999.24 | 1001.20 | 975.97 | 1011.55 | 990.35 | 974.20 | 995.07 |

## Next work

Ordinary launches are the largest unresolved gap on this sample. [Startup dispatch](../tools/build_release.py) selects whole-program planning through an explicit flag or environment opt-in. A default launch can spend time training typed entries while missing a profitable whole-program plan. Measure how often the existing training pass could share its source and eligibility decisions with the whole-program planner, keeping that work off the cold foreground path. Compare discovery cost, time to first usable publication, repeat benefit and background CPU on supported and unsupported inputs. Include dependency changes, late promotion after unproductive inputs, already fast typed loops and tiny jobs. Keep the current default until that tradeoff and the semantic boundary are verified.

For compiler consolidation, compare generator binding and filter-order proofs across the reduction, predicate and collection passes. Share the proofs where they coincide. Retain distinct checks for short circuiting, numeric order and escapes.

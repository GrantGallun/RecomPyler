# Training a complete set of native entries

December 19, 2026 · Windows x64 · CPython 3.14.4

[Tripbatch](../.cache/tripbatch/final/recompyler-0.2.0-win-amd64.zip) follows [shortcalls](NATIVE-SHORT-CALLS-2026-12-19.md). ZIP SHA-256 `8a72bf8175d44c85b901abb00720e8e2dac4be997efc44e04bbc503119226e37`.

## When did training help?

The [control](../.cache/tripwork/control.py) used shortcalls to train two functions. The comparison copied only their shared recipes into a separate private cache. A diagnostic launch verified a warm typed entry and a restored native stencil for each. On eight alternating pairs with an argument of 950, the trained negative-stride function took 16.56 ms through process exit, compared with 18.40 ms for the restored stencil. The masked recurrence took 16.92 versus 18.20 ms. The two initial trainers ran for roughly 597 and 302 ms after foreground exit in this [small study](../.cache/tripwork/control.log). The trainer can improve a repeat process, but its cost is substantial for occasional use.

## Sharing the decision

The [range analysis](../src/recompyler/_stencil_ops.py) now keeps one decoded start, stop and step for both first-call admission and exit training. Each operand can be a small exact integer constant or the unchanged first parameter. No user index conversion is needed. The [runtime](../src/recompyler/ir/_typed_stencil_rt.h) records the minimum and maximum signed first argument across completed calls in an optional extension of the existing observation buffer. Capture the value before a native slot can be reused. Update the extrema only on a successful return with the GIL held. The buffer belongs to the installation and never enters a portable recipe.

The [runner](../src/recompyler/_run_training.py) keeps synthetic hot locations separate from actual starts and jumps. In automatic mode, a scalar entry with a direct bounded traversal can defer training when the observed completion count is below the normal start sampling limit and even the conservative trip estimate is below the existing automatic JIT backedge budget. The estimate multiplies the largest possible traversal over the argument interval by the number of completions. Reverse the bounds for negative strides. A changing step, missing feedback or unknown operand keeps training eligible. This estimates work, without counting executed instructions.

A script with only qualifying entries can skip the whole job. In that case the runner also discards their staged shared recipes. A restored recipe bypasses training, so caching it could prevent promotion when a subsequent process receives a larger input. The tradeoff is that another short process may pay for stencil installation again. Existing recipes are still restored first.

The first attempt under `.cache/tripwork` deferred entries individually. It passed the fixed serial audit but lost a warm entry in [both orders of a mixed program](../.cache/tripwork/mixed.log). Publishing a trained pack replaces discovery for that script. When any entry needs training or the runner already has an observed training candidate, tripbatch preserves the entire set. Do not advance the baseline to the individual-entry build.

## Whole processes

The [paired harness](../.cache/tripbatch/pairs.py) ran 12 rounds per input. Each round compared stock, bundled Python, shortcalls and tripbatch. CLI order alternated. For each CLI the second process used the first process's cache after the trainer finished. All processes had matching output and empty stderr. The [log](../.cache/tripbatch/final-pairs.log) shows median elapsed milliseconds through exit. The final column gives the median paired saving across the two foreground launches combined. Post-exit wait is separate.

| Input | Stock | Bundled | Prior cold | New cold | Prior repeat | New repeat | Saved over two |
|---|---:|---:|---:|---:|---:|---:|---:|
| Negative stride, inputs 17, 950, 2 | 18.80 | 18.11 | 31.44 | 23.00 | 22.63 | 20.64 | 12.00 |
| Masked recurrence, 900 iterations | 19.48 | 19.11 | 31.01 | 23.06 | 23.69 | 20.98 | 11.22 |
| Eight calls of 110 iterations | 18.47 | 19.65 | 31.10 | 22.75 | 21.09 | 21.84 | 7.92 |
| Inputs 23, 2 million, 1 | 128.29 | 124.70 | 33.49 | 33.62 | 25.41 | 25.19 | −0.32 |
| 3 million iterations | 189.57 | 185.61 | 34.96 | 38.26 | 26.60 | 25.19 | −2.66 |

The first three inputs improved on all 36 cold pairs and 33 of 36 two-launch pairs. The [raw records](../.cache/tripbatch/final-pairs.json) show 36 trained modules becoming zero. Median post-exit waits fell from 302–324 ms to under 0.02 ms. All three cold medians remain slower than both interpreter controls. Both releases trained all 24 large-input cases. The initial long control lost 3.02 ms at the paired cold median.

The [follow-up](../.cache/tripbatch/long.log) ran 20 additional pairs for each large input, alternating CLI order and checking against the first stock output. All 40 cases still trained in both builds. The 3 million control split cold wins 10–10 with 0.18 ms saved at the paired median. Over both launches the candidate lost 0.31 ms. The promotion case gained 0.26 ms over both launches. The earlier cold loss did not repeat. There is no strong evidence of a change on large loops.

## Correctness and reach

The [build](../.cache/tripbatch/build.log) passed isolated package, SIMD, module, resident and fallback smoke checks. The [archive check](../.cache/tripbatch/files.log) verified the ZIP and compared six Python modules with both the tree and unpacked release. The unpacked adapter matched the rebuilt checkout binary. The [focused selection](../.cache/tripbatch/focused.log) passed 225 tests and the [typed selection](../.cache/tripbatch/typed.log) passed 24. The [serial audit](../.cache/tripbatch/audit.log) matched all 477 application outputs, 168 function records and 114 focused checks. All 98 resident plans had [identical payloads](../.cache/tripbatch/payloads.log). The same 61 applications require Python children.

[Independent probes](../.cache/tripbatch/variants.py) compared sequences of four fresh processes sharing one cache per input family and mode. All [80 comparisons](../.cache/tripbatch/variants.log) matched stock Python on stdout, stderr and successful exit, including caught errors, zero and negative steps, wide integers and visible index hooks. Both default and explicit native CLI modes ran.

The [external diagnostic](../.cache/tripbatch/external.log) used one round with statistics on nine external applications. It checked stdout, generated files and exit status after separating the statistics stream. None reported deferred training. This is a reach check only. One application reported 14,250 cold completions but only 22 warm completions with 42 deoptimizations and one retirement. A different level of compilation can change the number of completed calls. Compare actual work and process time with and without the trained pack before treating that difference as a regression.

## Reproduction

Use separate directories under `.cache` for every candidate. Run one job at a time. Build with `python -I -B tools/build_release.py --out-dir .cache/<candidate>/final`. Use `tools/kernel_lab/verify_native_release.py --serial` with the previous baseline and new candidate. Set `RECOMPYLER_TEST_LAUNCHER` to the new executable for [admission tests](../tests/test_native_oneshot.py).

Copy the [timing](../.cache/tripbatch/pairs.py), [long control](../.cache/tripbatch/long.py), [variant](../.cache/tripbatch/variants.py) and [diagnostic](../.cache/tripbatch/diagnose.py) scripts before reuse. They depend on the local shortcalls inputs and external fixtures. Their arguments were `final 12`, `final 20`, no arguments and `default`, respectively. The diagnostic emits a file named `full-default.json` with statistics enabled. Keep it separate from uninstrumented timings.

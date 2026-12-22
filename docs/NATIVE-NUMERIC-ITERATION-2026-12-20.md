# Reusing guarded numeric iteration across launches

December 20, 2026 · Windows x64 · CPython 3.14 PGO

## Reproduction and change

The [spanmove diagnostic](../.cache/spanmove/direct.log) recorded successful guarded list and tuple iteration on first use. The next launch retired the entry after 17 deoptimizations in all six direct cases. Both new [process tests](../tests/test_typed_run_cli.py) reproduced the issue [before the change](../.cache/seqkeep/before.log).

The compiler emits a sequence step for an exact numeric input. That instruction does not specify a Python list or tuple iterator. The synthetic training snapshot lacked the iterator feedback required by the higher tier. A successful single numeric signature could therefore lose its working layout at exit.

The [shared plan](../src/recompyler/_stencil_ops.py) now identifies direct iteration by matching the sequence step's base to the argument slot. Object-list length sampling uses the same check. For read-only integer, floating-point and mixed numeric arguments, [exit training](../src/recompyler/_run_training.py) keeps the existing guarded layout on successful completion at a known call site. Existing guards recheck the live inputs. No type is inferred from the first container for future calls. Scalar ranges and indexed access alone do not satisfy this test.

## Build and validation

The first [broad source run](../.cache/seqkeep/broad.log) had 50 failures. The source compiler digest had changed while the previous adapter was still installed. The runtime rejected the signature and disabled trained entries. Rebuilding produced a matching adapter. Leave the digest check in place and rebuild after changing any file in [the compiler input list](../src/recompyler/ir/_fork_entry_build.py).

The [seqkeep archive](../.cache/seqkeep/final/recompyler-0.2.0-win-amd64.zip) passed [build and smoke checks](../.cache/seqkeep/build.log) and [source identity and ZIP validation](../.cache/seqkeep/verified.log). SHA-256 `ec14c9ed6ed49155760748e2d298b2cfa1e607e1713f53eb12b4396404d70b7c`. The [five targeted checks](../.cache/seqkeep/recheck.log) passed against the matching runtime, including warm training and shared profile publication.

The [matched run](../.cache/seqkeep/matched.log) passed all 292 checks from the same eight test files. These include the new list and tuple tests, numeric and reference variants, changed inputs, profile reuse, launch setup, packed layouts and mixed warm packs. The [release probe](../.cache/seqkeep/direct.py) reproduced stock output across [all 24 launches](../.cache/seqkeep/direct.log). All six direct repeats recorded a cache reuse and one native completion. Indexed and scalar variants retained later promotion.

## Ordinary process times

The [process driver](../.cache/seqkeep/process.py) ran six rounds with rotating order, new caches per pair and statistics disabled. [All 252 timed launches](../.cache/seqkeep/process.json) matched stock. The table gives median foreground milliseconds. The [diagnostic log](../.cache/seqkeep/process.log) records separate cold and repeat counters. All comparisons ran serially while other work could use WSL.

| Program | Stock | Bundled | Spanmove fresh | Seqkeep fresh | Spanmove repeat | Seqkeep repeat |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Five elements | 18.10 | 16.03 | 28.39 | 22.94 | 19.02 | 16.42 |
| Integer squares | 69.91 | 70.59 | 33.96 | 30.36 | 81.34 | 22.44 |
| Signed tuple | 79.27 | 82.44 | 35.14 | 33.71 | 93.27 | 24.46 |
| Float squares | 45.66 | 46.96 | 33.19 | 31.91 | 24.00 | 24.47 |
| Remainder product | 31.38 | 28.47 | 27.65 | 25.39 | 38.76 | 18.10 |
| Indexed control | 30.93 | 29.99 | 29.61 | 30.42 | 20.39 | 19.98 |
| Scalar range control | 32.86 | 29.84 | 28.15 | 26.74 | 19.85 | 19.07 |

Across the first five rows, geometric mean speedups were 1.10× fresh and 2.02× repeat against spanmove, 1.50× and 2.05× against stock and 1.46× and 1.99× against bundled Python. Four cases recovered lost completions. The float case already retained its layout and showed a small repeat loss. Five elements still cost more than either Python fresh. Total fresh post-exit waits for these five cases across six rounds fell from 7.580 s to 0.49 ms. The indexed and range controls still trained and retained their completions. This targeted panel does not establish an overall ordinary-mode gain.

The [serial audit against spanmove](../.cache/seqkeep/audit.log) matched 477 outputs. [Resident applications](../.cache/seqkeep/all_apps.json) remained at 143 of 159, with no route changes. All [168 function records](../.cache/seqkeep/parity/work.json) matched and all 114 checks passed. This change improves ordinary launch reuse. It does not move any additional application out of the Python child.

## Ordinary external programs

The [external driver](../.cache/seqkeep/paired.py) ran six rounds on nine pinned applications. All [324 process observations](../.cache/seqkeep/full-default.json) matched, including file state. [Results](../.cache/seqkeep/default.log) give geometric mean foreground speedups of 1.109× fresh and 1.190× repeat against stock, 0.879× and 0.943× against bundled Python, and 1.002× and 1.013× against spanmove. Four of nine repeat medians improved over spanmove. The small aggregate change under variable load is inconclusive. The [stricter cache reuse assertions](../.cache/seqkeep/reuse.log) also passed after explicitly requiring the saved stencil on the second launch.

Total post-exit waiting across the 54 fresh launches grew from 35.52 s to 36.78 s. Four programs accounted for essentially all of it. Sum of elapsed seconds after the foreground exit includes scheduling delays and polling.

| Program | Spanmove | Seqkeep |
| --- | ---: | ---: |
| tree.py | 14.32 | 14.72 |
| _cpp_embed_headers.py | 9.11 | 9.50 |
| yaml.py | 7.09 | 7.45 |
| psro.py | 5.00 | 5.11 |

Next, compare the functions selected at exit with actual completions on repeat for these programs and the three costly native-mode fallbacks recorded in [the preceding audit](NATIVE-SLICE-EXCHANGE-2026-12-20.md). Look for common reasons to avoid low-value compilation while preserving later discovery, imported dependencies and larger inputs.

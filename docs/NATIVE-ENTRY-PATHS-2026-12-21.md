# Chain74 · Cost of short callers on the ordinary launcher

December 21, 2026 · Windows x64 · [Plan73 baseline](NATIVE-PLANNING-COST-2026-12-21.md)

## The problem

The [previous diagnostic](../.cache/plan73/training.json) took 117.31 ms on warm ordinary runs of a generated object simulation, compared with 61.93 ms on stock Python. Each of thirteen callers reported 32,009 native attempts without a single deoptimization. The explicit native program took 6.81 ms and followed a separate route.

In a [controlled replay](../.cache/chain74/plan73-subsets.json), seven rotating orders with entry statistics checked separately isolated the warm cost. Bypassing entries took 61.83 ms. Installing only the leaf functions took 63.25 ms, only the outermost caller 65.70 ms, alternating callers with leaves 87.19 ms, only the thirteen callers 116.48 ms and all entries 117.47 ms. Successful entry counts alone reward repeated transitions that make the program slower.

## What changed

[Typed entry selection](../src/recompyler/ir/typed.py) previously counted all reachable operations, including mutually exclusive alternatives. Each caller had [37 common operations and two alternatives of ten each](../.cache/chain74/probe.log). The old count of 57 cleared the existing threshold of 48. A single path executes 47.

For a trained cached start with generic operations, multiple blocks and no loop, the compiler checks whether **every** path returns after a generic call and **every** path falls below the existing threshold. In forward order it carries the longest prefix and, independently, whether any prefix remains free of generic calls. A join can inherit the two facts from different predecessors. The analysis visits each edge once after sorting blocks. It does not enumerate paths or use training frequencies to rule out a longer arm.

An unsupported operation, missing successor, backward edge, exception handler, resume edge, incomplete return, long alternative or call-free return preserves the previous decision. Explicit compilation, automatic loop entries, promotion, retirement, generated instructions and the threshold are unchanged. [Eleven tests](../tests/test_ir_entry_paths.py) include 250 generated forward graphs compared with exhaustive traversal.

## Ordinary launcher

[Four implementations](../.cache/chain74/times.json) with one fresh run, eight rotating populated launches and a separate instrumented repeat. All output hashes matched stock. Repeat foreground medians in ms. The last column counts installed entry records in the two releases.

| Program | Stock | Bundled | Plan73 | Chain74 | Entries |
| --- | ---: | ---: | ---: | ---: | ---: |
| Generated simulation | 64.14 | 69.67 | 122.11 | 69.93 | 16 → 3 |
| Seven iterations | 15.81 | 13.23 | 15.96 | 14.30 | 13 → 1 |
| DeltaBlue | 28.90 | 25.19 | 26.67 | 25.94 | 34 → 33 |
| Straight-line control | 15.80 | 14.11 | 15.58 | 15.00 | 0 → 0 |
| Four callers, changed arithmetic and stride | 29.08 | 26.49 | 35.33 | 28.42 | 7 → 3 |
| Longer alternative | 29.18 | 27.48 | 40.90 | 39.85 | 8 → 8 |
| Two callers with an optional callback | 28.56 | 25.93 | 36.51 | 30.82 | 8 → 5 |
| Three arms joining before return | 36.82 | 34.84 | 37.60 | 36.61 | 2 → 1 |
| Seven iterations, then 13,000 | 38.67 | 35.41 | 63.16 | 36.33 | 8 → 1 |

The [variants](../.cache/chain74/variants.py) retained both optional callers. Only their three unconditional callers were removed. DeltaBlue lost one start, `Constraint.satisfy`, which previously retired after 16 deoptimizations in 48 attempts. The simulation's typed cache fell from 244,276 to 15,872 bytes. The three remaining entries had unchanged counters.

[Independent checks](../.cache/chain74/semantics.py) exercised replacing a method during execution, a later exception with visible mutation, a new process restoring the original method, and zero loop trips followed by 90,000. Outputs matched across four implementations. Both releases installed the same loop start and backedge on the larger run.

## Integrated comparison

[Four alternating pairs per input](../.cache/chain74/post.json) each used an empty cache followed by three launches of the same file. The [driver](../.cache/chain74/paired.py) waited for all descendants between launches and checked stock output hashes. The table gives medians in ms, Plan73 → Chain74. The total includes the four processes and their drains, excluding the separate instrumented probe. Win counts compare corresponding repeat positions.

| Program | Fresh foreground | Fresh drain | Repeat foreground | Total | Repeat wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| Simulation | 72.54 → 75.76 | 1,988 → 500 | 123.50 → 69.00 | 2,426 → 784 | 12/12 |
| Seven iterations | 21.92 → 22.07 | 1,740 → 376 | 16.72 → 16.19 | 1,812 → 446 | 7/12 |
| Four callers | 35.05 → 33.95 | 833 → 390 | 35.71 → 28.06 | 977 → 511 | 12/12 |
| Longer alternative | 32.76 → 32.95 | 928 → 933 | 35.81 → 36.12 | 1,072 → 1,080 | 4/12 |
| Three arms | 42.31 → 41.50 | 360 → 250 | 36.30 → 33.68 | 516 → 394 | 12/12 |
| DeltaBlue | 41.90 → 42.48 | 2,759 → 2,588 | 25.59 → 25.68 | 2,881 → 2,712 | 7/12 |
| Seven then 13,000 | 20.44 → 21.04 | 1,036 → 294 | 57.60 → 36.28 | 1,234 → 426 | 12/12 |

Simulation foreground cycles on repeats fell from 553 million to 297 million. The first launch lost three of four comparisons, while drain improved on all four. Longer alternatives still cost more than stock on repeat. DeltaBlue repeat performance was essentially flat.

[Explicit native checks](../.cache/chain74/explicit.log) covered a separate execution mode with four rotating orders. The simulation moved from 32.25 / 6.91 to 32.20 / 7.15 ms fresh / repeat. Meteor moved from 40.95 / 16.08 to 40.60 / 16.03 ms. DeltaBlue took 50.08 / 7.20 ms versus stock at 26.32 / 25.84. No explicit native speedup is claimed. A persistent worker used a child on its first call, native execution on its second and a resident image on subsequent calls.

## Release and limits

[Chain74 archive](../.cache/chain74/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `669c4f73b636578450b384d4a70dda899c90ec252b31cf3f6bf673a18bfa066f`. Reference [Plan73](../.cache/plan73/final). The [serial audit](../.cache/chain74/audit.log) matched all 477 outputs and all 168 function records, with 114 checks passing. All 159 worker histories stayed identical and [37 opcode controls](../.cache/chain74/opcodes.json) kept reuse. [Offline planner results](../.cache/chain74/payloads.json) matched byte for byte where available and preserved refusals. [280 generated programs](../.cache/chain74/positive.log) matched stock on fresh and isolated repeat launches. Six standalone dependency controls, independent permutation checks and both assertion failures passed.

The [archive check](../.cache/chain74/verify.log) matched all 2,305 extracted files. [Member comparison](../.cache/chain74/members.log) found the compiler source and bytecode, generated stamp, fork adapter, rebuilt extensions and launcher artifacts. The runtime hash and launcher recipe identity stayed constant. Before integration, the shared generated files matched the Frame69 archive that had supplied them. The [validated patch](../.cache/chain74/chain.patch) has SHA-256 `580b48b88f0496b540f1021f982e9c27f3832d53422b73323d05bab21863c198`. Previous source and generated files are in `previous.zip` and `previous-adapter.zip` beside it.

The stock interpreter's optional fork import produced a Windows missing-entry-point diagnostic during an exploratory pytest run. It recovered and passed the eleven tests. Both [staged](../.cache/chain74/stage-backend.log) and [integrated](../.cache/chain74/shared-backend.log) backend runs used the bundled fork and passed all 94 tests. Another 32 worker and foreground admission tests passed on each tree, including later qualification after an empty observation. The [stage](../.cache/chain74/stage.log) and [shared](../.cache/chain74/shared.log) launcher groups each passed 1,372 tests. A separate [historical rerun](../.cache/chain74/historical.log) passed 27 of 38 with exactly the previous eleven failure IDs. All 316 release inputs, the new test, three generated files, compiler stamp and recipe ABI were rechecked after integration.

## Next investigation

Ordinary launch still spends 376 ms training the seven-iteration case and 2.59 s on DeltaBlue. Identify which remaining entries repay compilation on changed inputs. Separate work needed for feedback and dependency tracking from object emission. Compare the longer arm with individual callers disabled and measure the risk of suppressing useful native work before changing any threshold. Keep closure, alias, exception and late-promotion controls. Treat 159/159 as a regression check, with independent programs and full-process timing driving further development.

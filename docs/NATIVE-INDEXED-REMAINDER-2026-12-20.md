# DigitRem · indexed integer remainder

December 20, 2026. [Join41](NATIVE-CLOSED-FRAMES-2026-12-20.md) was the starting release. The DigitRem [ZIP](../.cache/digitrem/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `a439e0135c2b409fd8b2ee4f2080f10db5ac0f54048f0c2afe102234acef4b3d`. The [manifest](../.cache/digitrem/source-state.json) matched the 291 packaged sources against extraction and checkout at build. The only production source change from Join41 is [typed.py](../src/recompyler/ir/typed.py). Keep the archives and uncommitted checkout together. Historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602` predates these changes.

## Why this stopped early

The previous [wide arithmetic release](NATIVE-WIDE-DIVISION-2026-12-20.md) needs width feedback on a live local. A sum of bounded remainders can read arbitrarily large indexed values without storing them in a local. In that case the compiler unpacked each numerator at the subscript and stopped on the first value with more than two digits. [Seven checks](../.cache/digitrem/red.log) reproduced retirement or unnecessary fallback with lists, tuples, signed constants and indexed divisors. An early [in-memory experiment](../.cache/wideproof/isolated.log) widened the start too, slowing the compact case from 0.338 to 0.447 ms for 1,000 calls.

## Shared integer lowering

Keep the existing compact start. In the loop reached after fallback, use the existing single-use analysis to defer unpacking a dividend until its remainder operation. Require a checked list or tuple read from a live local, a single use as the left operand and a straight path within one block. Only local reads, constants and checked sequence reads may intervene. Do not borrow from an owned temporary, through a call or store, or from a region using unboxed list storage. A guard miss still has the real operand available for frame reconstruction.

The exact integer guard comes before reading the object tag. For zero, one and two digits use the shared compact decoder and signed remainder. Larger numerators use a checked divisor with magnitude between 1 and 2³⁰ − 1 inclusive. Fold digits from most significant to least significant. The running unsigned remainder is smaller than the divisor, so appending a 30-bit digit keeps the intermediate below 2⁶⁰. Apply the dividend sign, then use the same floor correction as ordinary signed remainder and floor division. A constant power of two in the accepted range needs only the low digit. The emitted arithmetic avoids Python integer allocation and operator dispatch on that path. The loop still depends on the runtime's object layout, frame entry and fallback.

The [direct tests](../tests/test_typed_wide_feedback.py) use a fresh loop entry for each exceptional input. A float can change the running sum and consume the miss budget during the rest of a call. Reusing that retired entry would leave subsequent guards untested. [CLI tests](../tests/test_typed_run_cli.py) reuse one trained cache while changing the input width, a divisor's type and the behavior of a list read. The diagnostic [first implementation](../.cache/digitrem/direct.log) measured 0.332 ms for 1,000 compact calls and 1.363 ms for wide inputs. Treat the packaged comparisons below as the performance evidence.

## Validation

The [ten program drivers](../.cache/digitrem/probe.py) use indexed divisor lists, positive and negative constants, a power of two, subtraction, two independent remainders, reversed and strided loops, and a while loop. Two controls cover a divisor just over one digit and a previously supported quotient. [All 704 runs](../.cache/digitrem/probe.log) matched across stock Python, bundled Python, Join41 and DigitRem. The [per-run evidence](../.cache/digitrem/probe.json) includes changing widths, tuple inputs, exceptions, overrides, altered extents, negatives and both sides of the divisor boundary.

On the eight newly recovered cases the small start still retired after 16 consecutive misses on wide data. Join41 also retired the loop after 16 misses. DigitRem completed all 1,400 loop entries without a miss. On small data both builds completed 1,400 starts each. When a wide phase came first the [indexed reduction](../.cache/digitrem/probe/indexed/digitrem/3-switch.log) stayed in its fast loop across the small phase. No wide local was available to trigger start recovery. The multidigit divisor retained fallback. The quotient kept its previous 1,400 loop completions.

[Randomized loop checks](../.cache/digitrem/randomized.py) ran inside the packaged interpreter with an uncompiled reference code object. All [1,120 calls](../.cache/digitrem/randomized.log) completed natively, matching results, exact integer type and sampled element reference counts for both lists and tuples. The tests cover signed operands, up to 9,151 bits, seven divisor forms and zero numerators. The [54 CLI tests](../.cache/digitrem/cli.log) and [157 related tests](../.cache/digitrem/portable.log) passed. The [184 compiler checks](../.cache/digitrem/batches.log) passed in groups of up to ten. The suites overlap.

The [serial release audit](../.cache/digitrem/audit.log) used `--baseline .cache/join41 --candidate .cache/digitrem --fixtures .cache/parity-1215/fixtures --serial`. All 477 application outputs and 168 function records matched. All 114 checks passed. Resident worker coverage stayed at 151 of 159. All [37 opcode cases](../.cache/digitrem/opcodes.json) retained reuse. The typed loop improvements affect hosted processes. They do not make the whole application interpreter free.

## Whole process comparisons

On [fixed populated caches](../.cache/digitrem/stable.log), each mode uses 24 alternating pairs per program without diagnostic flags. For the eight recovered programs the geometric mean of median paired speedups vs Join41 was 1.336× wide with 185 wins in 192 pairs, 1.358× in foreground cycles with all 192 wins, 1.436× for negative inputs, 1.295× with one long small interval, and 1.307× with repeated switches. All-small inputs measured 1.002× time and 1.000× cycles. The paired remainder reduction fell from 29.14 to 18.13 ms and the indexed sum from 23.05 to 17.57 ms. Both controls combined measured 0.996× on wide data. Including them, all ten programs measured 1.260× wide and 1.002× small.

[Seven ordinary applications](../.cache/digitrem/entries.log) kept all 66 observed entries with identical attempts, misses and retirement counts. Their [paired repeats](../.cache/digitrem/repeat.log) measured 1.015× on wall time and 1.006× in foreground cycles. These are small changes subject to background variation. Total [typed module size](../.cache/digitrem/reach.log) changed from 1,273,024 to 1,273,830 bytes. The independent WSL project was left untouched.

The [fresh-root harness](../.cache/digitrem/time.py) rotates all four builds across eight independent rounds. Each cold foreground process is timed to exit, then its process tree drains before the next run. The [raw samples](../.cache/digitrem/timing-indexed.json) include elapsed time, cycles, drain, tree CPU and output digests. Each round averages two wide repeats separated by switching and small launches. The [table](../.cache/digitrem/time.log) gives medians in milliseconds. Speedups divide reference by candidate.

| Program | Fresh stock | Bundled | Join41 | DigitRem | Drain Join41 | Drain DigitRem | Repeat stock | Bundled | Join41 | DigitRem |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| indexed | 22.91 | 21.09 | 35.68 | 35.63 | 353.05 | 337.37 | 23.22 | 22.00 | 26.19 | 19.82 |
| stride | 20.97 | 18.92 | 30.90 | 29.76 | 325.32 | 326.63 | 20.10 | 19.37 | 21.57 | 18.55 |
| constant | 23.83 | 20.85 | 33.43 | 32.99 | 324.51 | 326.31 | 22.90 | 21.01 | 23.93 | 18.84 |
| mask | 25.17 | 21.99 | 34.97 | 33.31 | 342.52 | 335.30 | 24.33 | 24.01 | 26.86 | 18.79 |
| subtract | 23.01 | 20.74 | 35.09 | 35.83 | 346.92 | 348.72 | 23.30 | 21.09 | 24.09 | 20.68 |
| pairs | 28.38 | 27.02 | 37.92 | 40.23 | 336.54 | 331.38 | 27.77 | 25.80 | 30.67 | 19.48 |
| reverse | 24.00 | 23.78 | 35.09 | 35.17 | 362.03 | 356.41 | 24.41 | 22.98 | 26.03 | 20.75 |
| whileloop | 25.96 | 24.79 | 34.36 | 35.53 | 321.26 | 325.72 | 24.48 | 23.55 | 27.26 | 19.20 |
| wide_divisor | 33.13 | 29.75 | 41.15 | 41.79 | 324.61 | 327.53 | 32.34 | 28.67 | 32.03 | 34.36 |
| unrelated | 27.50 | 26.00 | 38.95 | 37.82 | 364.11 | 369.56 | 26.63 | 24.59 | 26.86 | 27.32 |

For the eight recovered programs, the geometric mean of per-program ratios of medians measured 1.318× vs Join41 on repeat, 1.217× vs stock Python and 1.149× vs bundled Python. DigitRem won 63 of 64 repeat pairs vs Join41 and all 64 in foreground cycles. Median cycles improved 1.351×. Switching inputs measured 1.289× and all-small inputs measured 1.008× vs Join41.

On cold foreground launches the comparison with Join41 measured 0.998×. The ratio was 1.005× through trainer exit and 1.001× for whole-tree CPU. Cold foreground launches were still slower than both stock and bundled Python at 0.697× and 0.642× respectively. The extra drain lasted around one third of a second. Improving arithmetic in a trained process has limited value on a one-off invocation.

Including the two controls across all ten programs, repeats measured 1.237× vs Join41, 1.160× vs stock and 1.086× vs bundled Python. The all-ten comparison with Join41 was 1.000× on both cold launches and small inputs.

The [longer version](../.cache/digitrem/long.py) keeps the input and measured function fixed, changing the driver to 7,000 calls. Each build gets a separate root with one untimed launch followed by eight rotated launches. Across the eight recovered programs, [whole-process medians](../.cache/digitrem/long.log) improved 2.251× vs Join41, 2.185× vs stock and 2.159× vs bundled Python by geometric mean. DigitRem won all 64 paired comparisons with each reference in time and cycles. The indexed remainder sum fell from 54.86 to 27.17 ms against Join41, and the paired expression fell from 88.06 to 27.90 ms. These are targeted workloads selected to exercise the new path.

## Follow-up

Use the verified local package as the baseline when integrating the frozen Whole 51 patch. Its private timings use different builds. Recheck the full inputs and isolated calculations, explicit native launches, ordinary launches and worker reuse. Keep the existing default policy until broader evidence supports changing discovery. Additional opportunities include eliminating repeated reads in independent arithmetic on the same exact value when intervening effects are excluded and amortizing typed publication when useful code is small.

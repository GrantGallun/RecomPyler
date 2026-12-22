# Native SIMD for repeated NumPy arithmetic

December 13, 2026 · Ryzen 7 9800X3D · Windows x64 · Python 3.14.4 · NumPy 2.4.4

The new Windows adapter translates an eligible [array schedule](ARRAY-CHAINS-2026-12-13.md) into an AVX2 loop. Four doubles advance through every iteration in registers before the kernel writes the outputs. This eliminates repeated NumPy calls and intermediate array traffic for the supported arithmetic.

## Results

The two portable builds are `chains-1214` and `simd-1214`, both labeled 0.2.0. The array option was on for both. Times are medians in milliseconds. Process time includes startup, imports, data generation and complete binary output. Region time covers loop entry, code generation, worker launch, execution and committing the results.

| AVX2 case | Previous region | New region | Region gain | Previous process | New process | Process gain | Stock process |
|---|---:|---:|---:|---:|---:|---:|---:|
| Logistic map | 32.41 | 2.14 | 15.17× | 157.16 | 119.76 | 1.31× | 237.70 |
| Square root recurrence | 32.74 | 6.41 | 5.11× | 159.77 | 121.29 | 1.32× | 299.52 |
| Coupled oscillator | 33.27 | 3.77 | 8.81× | 149.42 | 130.97 | 1.14× | 280.33 |

The new build won all 18 paired process comparisons on these three cases. Against stock Python, end-to-end speedups were 1.98×, 2.47× and 2.14× respectively. Ratios use unrounded timings. All three ran 64 iterations. The logistic map had 524,288 elements, the root recurrence had 524,291, and the two oscillator arrays each had 513×1,021.

Median native compilation times were 6.65, 7.15 and 7.05 microseconds respectively. The timer covers native schedule validation, instruction generation, page protection and instruction-cache synchronization. Python bytecode analysis, array validation, buffer acquisition, execution and releasing the code page are outside that specific timer. The emitted code is private to the invocation and is released after the workers finish.

### Cases that stayed on the previous execution paths

| Case | Path | Previous process | New process | New wins |
|---|---|---:|---:|---:|
| Original sine loop | NumPy | 183.13 | 155.21 | 5/6 |
| Nested sine expression | NumPy | 149.06 | 155.40 | 1/6 |
| Three-output tanh and sine loop | NumPy | 179.41 | 189.96 | 1/6 |
| Small sine loop | Python | 98.09 | 99.33 | 4/6 |

The sine and tanh operations continue to use NumPy. A further 12 pairs per slower case found that the nested sine script still had a higher median (154.13 to 166.87 ms, about 8% longer, 5/12 wins). The three-output script was essentially tied (194.70 to 192.47 ms, 8/12 wins). Both remained on the NumPy path. The cause of the nested slowdown is unresolved. These results do not establish a general Python speedup.

## Execution contract

- Set `RECOMPYLER_ARRAY_LOOPS=1` to enable the experimental array pass. It remains off by default. Set `RECOMPYLER_ARRAY_SIMD=0` to retain NumPy scheduling alone.
- The compiler supports addition, subtraction, multiplication, division, square, square root, minimum, maximum, negation and absolute value. Input, scalar and temporary slots must fit within six volatile vector registers, including a sign mask when required. More complex schedules retain the NumPy path.
- The adapter validates each operand, tracks initialized registers, checks the length and layout of pinned double buffers, and rejects overlapping writes. Previously aliased inputs may be read independently. Each worker owns its output interval. An uneven interval ends by recomputing its last four elements from immutable inputs.
- No floating-point contraction or reassociation is used. Each worker checks the floating-point status and restores its prior settings. Invalid operations, division by zero, overflow or underflow discard speculative outputs so Python can reproduce its warnings and exceptions.
- No generated code runs when the processor lacks AVX2 or executable memory is unavailable. Generated pages transition from writable to executable before use. No persisted machine-code cache is required.

## Verification and reproduction

Every case ran in all six orders across stock Python and the two releases, with fresh runner caches. The 126 timed outputs matched independent stock runs byte for byte. Both releases used `--stats`. The harness checked the selected backend on each run. Background workers completed separately before the next launch.

The four regression groups passed 147 tests on the CPython fork. Native coverage includes 100 seeded schedules, guard values around uneven output slices, register limits, malformed schedules, signed zeros and recovery after exceptional results. One generated schedule underflowed. Both the native replay signal and the reference NumPy exception were checked. The follow-up benchmark added 72 matching process outputs.

The ZIP passed CRC validation. The extracted adapter and array source files matched the checkout. An additional script updated two 997×257 arrays sharing a read-only input. It matched stock Python on cold and warm-cache SIMD runs, with SIMD disabled, with array optimization disabled, and with `--no-jit`.

Run the comparison from the checkout using stock Python 3.14.4 with NumPy installed.

```powershell
$old = "dist/chains-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/simd-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
python -B tools/kernel_lab/bench_chains.py --previous $old --launcher $new --compare-simd --pairs 6
python -B tools/kernel_lab/bench_chains.py --previous $old --launcher $new --compare-simd --pairs 12 --cases nested coupled
$env:RECOMPYLER_ARRAY_LOOPS = "1"
& $new run --stats script.py
Remove-Item Env:RECOMPYLER_ARRAY_LOOPS
```

Archive SHA-256 is `179c4029848959a5efbe7f8df5ad46789dc1969cd5026da91e673153592cb4b3`.

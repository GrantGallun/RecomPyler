# Automatic array loop entry and foreground JIT filtering

December 13, 2026 · Windows x64 · Ryzen 7 9800X3D · Python 3.14.4 · NumPy 2.4.4

The [kernel experiments](KERNELS-2026-12-13.md) compared explicit source substitutions. This build runs unchanged scripts. The automatic JIT filter ships on by default. Array loop entry requires `RECOMPYLER_ARRAY_LOOPS=1`. No graph snapshot or YAML parser substitution happens in the runner.

## Timing

The portable builds compared here are `reuse-1214` and `array-1214`, both labeled 0.2.0. Each row uses six launches per implementation, rotating all six orders. Each process starts with a fresh runner cache. Times are median milliseconds including interpreter startup, imports and full output. A separate stock run supplies the reference bytes. Background compilation finishes outside the timer before the next launch.

| Large script | Stock | Previous | New | Previous / new | Stock / new | Wins vs previous |
|---|---:|---:|---:|---:|---:|---:|
| NumPy, 1M doubles, 80 iterations | 577.01 | 524.62 | 210.06 | 2.50× | 2.75× | 6/6 |
| NetworkX, 96×96 grid, 64 queries | 1,085.81 | 2,285.88 | 1,086.41 | 2.10× | 1.00× | 6/6 |
| PyYAML, 1,800 jobs | 410.05 | 903.02 | 428.71 | 2.11× | 0.96× | 6/6 |

All 54 timed process outputs matched the stock reference. Statistics confirmed eight workers for the NumPy recurrence. Both NumPy statistics probes reported cold mode because this standalone module loop did not publish a native function pack. Separate function tests exercised repeat entry. On NetworkX and PyYAML, the gain came from avoiding foreground compilation, bringing execution close to stock. PyYAML was still 4.6% slower than stock.

## Standard workload panel

The 12 smaller scripts use four alternating pairs per program with statistics enabled. Enabling array scanning across the entire panel produced a geometric mean speedup of 0.992× with 20 wins out of 48. The NumPy script improved from 156.54 to 126.40 ms, winning all four pairs. Jinja2 and dateutil each took about 11% longer. Four pairs are insufficient to attribute individual changes reliably. Keep array entry scoped to relevant programs while testing.

With defaults the 12-script panel returned 0.960×, or about 4.2% more elapsed time, winning 19 of 48 pairs. The three largest slowdowns did not repeat at the same magnitude in an eight-pair follow-up. Separate cold statistics probes on the three reported no JIT deferrals. The panels ran at different times and have different control timings. These results do not establish a general speedup or isolate a reliable penalty from enabling the filter.

| Defaults | Previous / new, first 4 pairs | Previous / new, follow-up 8 pairs | Follow-up wins |
|---|---:|---:|---:|
| Markdown | 0.837× | 0.996× | 5/8 |
| Beautiful Soup | 0.865× | 1.070× | 5/8 |
| NumPy | 0.913× | 1.008× | 5/8 |

## Verification

The runner, instruction stream, NumPy fusion and new array test groups passed 107 tests in total. Pytest reported a local cache-directory warning. Tests covered runtime arguments, unbound locals, alias preservation, small and strided inputs, subclasses, tracing, replaced functions, overflow and warnings. All six ufuncs matched full-array output bytes across four uneven array sizes.

The archive passed its CRC check and the packaged runner and array implementation matched the tested source files. An extracted copy ran a script combining a numeric stencil and a variable-step tanh loop. Both cold and warm-cache runs used four array workers and matched stock output, including the original input and final loop index.

The ZIP has SHA-256 `54a50e053bd4d9c868f2686005bbfe4efdd42bf7e486fea26ab3e3bebc50eb6c`.

## How the array path works

The runner matches the bytecode of the main script and functions defined in it. For a matching loop it checks live values on entry, including the real range type, NumPy module and ufunc, array dtype, shape, layout, size, coefficient, trip count, and floating-point error policy. Each worker completes the iteration sequence on its own slice using two buffers. The original array remains untouched. A successful entry sets the final index and result, then execution continues at the first distinct statement after the loop.

This feature is experimental. It uses CPython 3.14 line monitoring to move the frame past the loop. It skips closures, exception regions, incompatible bindings, and functions with unrelated uninitialized fast locals. Avoid monitoring tools, concurrent mutation, and code relying on intermediate state. Worker floating-point exceptions leave the original loop to reproduce normal Python behavior. Exact results verified on this CPU do not establish equivalence across SIMD implementations or NumPy versions.

The foreground JIT checks installed dependencies for enough specialized arithmetic or indexing to justify their branch and call counts. This is a heuristic. An accepted compilation can still exceed the admission budget. The filter leaves the eager JIT, full dependency mode, local modules and main script alone.

## Reproduction

```powershell
$old = "dist/reuse-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$exe = "dist/array-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
python -B tools/kernel_lab/compare_runner.py --previous $old --launcher $exe
$env:RECOMPYLER_ARRAY_LOOPS = "1"
python -B tools/bench_external.py --cold-against $old --launcher $exe --pairs 4 --all --compiler-times
Remove-Item Env:RECOMPYLER_ARRAY_LOOPS
python -B tools/bench_external.py --cold-against $old --launcher $exe --pairs 4 --all --compiler-times
python -B tools/bench_external.py --cold-against $old --launcher $exe --pairs 8 --cases markdown bs4 numpy --compiler-times
```

The large-script harness enables array loops only for the new NumPy run. Separate statistics probes check entry. The small-program panel runs first with the experiment enabled, then with defaults. Both builds use statistics.

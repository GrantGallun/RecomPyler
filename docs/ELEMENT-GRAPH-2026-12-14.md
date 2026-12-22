# Shared float64 expressions and automatic SIMD

The NumPy scheduler, stencil SIMD planner and loop interchange pass use the
same ordered value graph. It tracks broadcasts, recurrence dependencies
and final reads. NumPy can recycle an anonymous buffer on its last use.
Stencils keep stable operation numbers for independent native validation.
There is no reassociation or removal of potentially trapping operations.

The automatic AVX2 path accepts one fully overwritten array('d'), other
same-length inputs, exact float arguments and finite literal coefficients.
The native validator reconstructs the dependencies from the scalar program
and reads constant bits from that program. A valid vector loop reads the
original buffers and fills a private destination. Scalar fallback still
initializes that destination. A failed speculative execution discards it
and lets Python reproduce any partial writes and exception.

## Measurements on Windows x64

For 20,000 elements, medians in microseconds across 96 alternating pairs.
Both sides use installed stencils. Timings include guards and output commit.
Each call starts with restored inputs and its output bytes must match Python.

| Expression | Scalar | Auto | Ratio |
| --- | ---: | ---: | ---: |
| Coefficient argument | 29.40 | 10.20 | 2.88× |
| Literal coefficient | 28.00 | 10.20 | 2.75× |
| Two coefficients | 30.40 | 10.30 | 2.95× |
| Three arrays | 33.00 | 12.50 | 2.64× |
| Negation | 30.50 | 10.20 | 2.99× |
| Blend | 29.40 | 10.20 | 2.88× |
| Square root of absolute value | 37.00 | 12.80 | 2.89× |
| In-place affine transform | 22.55 | 8.20 | 2.75× |

The 8,191-element control stayed scalar. At 65,537 elements the range was
2.45–2.82×. These ratios compare dispatch policies on the same build.
The previous release already vectorized the coefficient argument and blend.

Compared with boot-cost-1214, graph-wide-1214 ran the literal workload
(1,000 calls on 20,000 doubles in one native session) in 53.560 vs 73.588 ms
per process and 17.806 vs 36.697 ms inside the job. It won 16/16 pairs on
both measures. The launcher harness compares a digest of the full result
against Python and checks 1,000 native calls with 0 vs 1,000 SIMD hits.
An earlier run gave 1.35× process and 2.14× job, versus 1.37× and 2.06× here.

The existing 12-workload native session suite gave **0.998× process and
0.988× job** geometric means with eight pairs each. SIMD counts were
unchanged. This result supports a coverage win on eligible loops only.

## Reproduce

Use the patched interpreter with PYTHONPATH=src and PYTHON_JIT=0 for the
first command. Set $old and $new to the previous and current launchers.

```powershell
& $py tools/kernel_lab/bench_element_graph.py --pairs 96
python tools/kernel_lab/bench_element_graph.py --launchers $old $new --pairs 16
python tools/kernel_lab/bench_stencil_fusion.py --previous $old --launcher $new --pairs 8 --suite
```

The combined stencil, session, CLI, array, instruction stream, cache lease
and portable import selection passed 602 tests. A separate seeded run
(1214) checked 128 generated expressions at 8,195 elements against Python,
including signed zeros, with 128 SIMD hits. The graph currently covers
straight-line float64 math. General control flow and arbitrary Python object
effects remain outside this representation.

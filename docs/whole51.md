# Native integer reductions in complete Python programs

Eight unmodified upstream programs repeatedly launched Python on the private control build. All eight now reach resident machine code and match stock CPython output. Each link below points to the original script. [Source hashes](../tools/kernel_lab/whole51.json) and [raw samples](whole51-evidence.json) identify the exact inputs and builds.

## Computation without startup

Times are milliseconds. The ratio divides the Python entry time by the native entry time. Programs with sub-microsecond native timings are near the 0.0001 ms counter resolution. Their ratios are approximate.

| Complete program | Lowering exercised | Bundled Python | Native | Ratio |
|---|---|---:|---:|---:|
| [Grid right triangles](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p091.py) | nested captured ranges and helper predicate | 873.14430 | 115.00102 | 7.59x |
| [Maximum remainders](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p120.py) | conditional term in a reduction | 0.04205 | 0.00110 | 38.23x |
| [Single-colour tilings](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p116.py) | captured helper reduction over seeded arrays | 0.00930 | 0.00070 | 13.29x |
| [Mixed tilings](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p117.py) | seeded array with sliced reductions | 0.00715 | 0.00070 | 10.21x |
| [Reduced fractions](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_073/sol1.py) | imported binary gcd | 579.40975 | 363.74685 | 1.59x |
| [Fifth powers](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p030.py) | decimal digit powers | 644.02627 | 70.22598 | 9.17x |
| [Power lookup](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_030/sol1.py) | decimal power lookup | 399.61645 | 47.63475 | 8.39x |
| [Digit factorials](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_034/sol1.py) | imported factorial lookup | 1076.53098 | 97.36310 | 11.06x |

The control uses the before release's PGO Python 3.14.4 with `-I -B -S`. The benchmark loads the original module once, warms its real zero-argument entry function, times each call with `perf_counter_ns` and checks its return value. The native probe uses a disposable copy of the after release. It checks the packaged ABI, rebuilds only that copy's launcher, and reads QueryPerformanceCounter immediately around the outermost `ctx.invoke`. It logs after the call. Production code contains no probe.

The comparison excludes interpreter and worker startup, module initialization, parsing, compilation, cache lookup, native image preparation, IPC and printing. Native measurements include any compiled wrapper work. Python entry functions that return text include their own conversion. The native driver can defer decimal formatting until after the timer. The two digit tables are initialized before Python timing. Native table lowering can incur local initialization within the timed region. Each measurement covers the application computation as a whole.

## Worker latency

Each cell gives before and after milliseconds on uninstrumented releases. A cold request includes a new worker, an empty application cache and execution. Repeat latency includes the full request, any fallback child startup and the result transfer. The first warm request is excluded. Cold latency includes real computation, so subtracting it from repeat latency would not isolate startup.

| Program | Cold before | Cold after | Repeat before | Repeat after | Repeat ratio |
|---|---:|---:|---:|---:|---:|
| Grid right triangles | 890.452 | 160.875 | 846.550 | 115.193 | 7.35x |
| Maximum remainders | 51.069 | 48.118 | 37.625 | 0.401 | 93.83x |
| Single-colour tilings | 43.838 | 44.765 | 37.727 | 0.376 | 100.33x |
| Mixed tilings | 40.356 | 42.137 | 32.713 | 0.325 | 100.69x |
| Reduced fractions | 1007.681 | 415.571 | 941.802 | 355.835 | 2.65x |
| Fifth powers | 684.525 | 129.344 | 646.652 | 74.892 | 8.63x |
| Power lookup | 426.411 | 89.039 | 448.343 | 37.171 | 12.06x |
| Digit factorials | 1127.570 | 160.788 | 1126.221 | 96.577 | 11.66x |

Four rounds alternate which side runs first. Each ordinary trial checks four responses. All baseline routes were `child`. Every candidate trial was `child → native → reused → reused`. Computation samples also alternate sides and discard both initial native entries, including the child publication call. Each round uses 31 timed calls for short jobs and two for larger ones. Tables show medians of per-round medians. The largest worker ratios on small inputs mostly reflect the avoided Python process. No timer overhead was subtracted.

## Bytecode evidence and limits

Stock 3.14 instruction monitoring recorded 5 of the original 51 in executed code here. `LOAD_NAME` and `STORE_NAME` are common module operations. The triangle and single-colour tiling programs capture locals with `STORE_DEREF`. The fraction and digit-factorial programs execute `IMPORT_NAME` and `IMPORT_FROM`. The other 46 were not observed in this batch. In particular, dormant generator exception handlers earn no coverage. The new coverage comes from supporting more program shapes through existing opcode handlers.

The ordinary planner gets the first attempt. On a miss the new pass requires a closed namespace and the existing checked stencil backend must accept the result. Private targets preserve captures and evaluation order in nested integer range reductions. Seeded arrays retain empty repetition for negative counts. Decimal digit sums require proven nonnegative range inputs and exact powers or a complete read-only digit table. Imported helpers require builtin math, unshadowed direct calls and bounded constant factorials or binary integer gcd. Overflow and unsupported shapes retain Python fallback. The rules inspect Python syntax and bindings. They have no special cases for application names or expected answers.

## Validation

All 256 ordinary requests and 476 probe requests matched the original scripts' stock output. Repeats improved in all 32 paired rounds. Cold medians increased by 0.93 ms on single-colour tilings and 1.78 ms on mixed tilings. Run-to-run noise matters for differences this small.

The private build passed 455 targeted tests, including scope, negative count, empty range, unsupported input and checked overflow cases. All 37 earlier instruction controls, 19 earlier real workloads and 16 Coverage 41 drivers retained native reuse across 216 checked requests in separate caches. These earlier controls are excluded from the eight program measurements.

## Reproduction

Use Windows, stock Python 3.14.4, the PGO fork, MSVC and two matching unpacked release directories with their ZIPs. The meter requires a checkout matching the candidate. The runner verifies Git blob hashes before executing any downloaded script.

```powershell
py -3.14 -I -B tools/kernel_lab/whole51.py --baseline .cache/before --candidate .cache/candidate --programs .cache/programs --fetch --rounds 4 --steady 2 --output .cache/whole51.json
```

The historical checkout was `9e14059ab316e4c38e80641c87c687e642a62602` with uncommitted changes including Coverage 41. These private measurements use different builds from the shared Join41 release `8c1bb8e2`.

* Before ZIP `a4f33bf8fdbccf635ebcc68326bf125fc8ff90027985b7a7fcb8a46212eb8d91`
* After ZIP `f6a55714110221e84fc0359591d9d58711a61a97987d044af135de0614b57f87`

# Numeric loop coverage on external Python code

Windows x64, CPython 3.14, JIT disabled. Compare `coverage-verified-1215` against `priority-verified-1215` (7905d2e1). Timing is the median of whole fresh processes. Each group rotates the launch order of stock Python and the two releases. Each process must match stock stdout byte for byte. Ratios divide the previous time by the current time.

## What changed

- When a function begins by unpacking one exact tuple of 2-16 supported values, the entry plan can bind the fields directly to typed slots. The runtime verifies the tuple width, index, scalar types and sequence contents every time. Tuple subclasses and unsupported shapes run in Python.
- A reduction that starts at integer zero can reach a floating-point loop if the first use is proven to be a float update. The compiler checks for at least one iteration, including all inputs to zip. An empty loop retains the integer result. Without a live sample, an existing integer specialization gets priority over speculative widening.
- A read-only numeric sequence can accept changing integer and float contents when all uses of the items already convert them to floating point before arithmetic. Indexing and integer-only uses block that change. This does not reorder the reduction.
- When a wrapper receives another local function as its first argument, it can rediscover the callback at an already-used call site. Both the session and ordinary launcher limit their probes. Warm launches remember successful layouts and can recover multiple callees of one wrapper.

## Coverage and timings

The external scripts use the unchanged function definitions from the local pyperformance 1.14.0 spectral-norm benchmark and FontTools' `vdiff_hypot2`. The harness supplies deterministic inputs and outputs instead of timing the packages' own benchmark runners. Spectral norm starts with 130 integer ones, performs ten rounds and prints both final vectors. The FontTools inputs change each call. The small run performs 100,000 calls on eight values and the large run performs 100 calls on 32,768 values.

The original spectral-norm functions reached zero native calls in the previous session launcher. Tuple projection alone with the new numeric representation reached 2,600 calls in an intermediate test. Rediscovering the second callback raised that to 5,200. Both FontTools cases previously installed an incompatible specialization that completed zero calls.

| Program | Mode | Stock Python ms | Previous ms | Current ms | vs previous | vs stock | Wins vs previous |
|---|---|---:|---:|---:|---:|---:|---:|
| Spectral norm | Session | 87.617 | 92.366 | 38.528 | 2.397x | 2.274x | 12/12 |
| Spectral norm | Warm | 88.588 | 52.436 | 40.399 | 1.298x | 2.193x | 12/12 |
| FontTools, 8 values | Session | 77.723 | 96.118 | 59.545 | 1.614x | 1.305x | 12/12 |
| FontTools, 8 values | Warm | 80.594 | 80.681 | 59.231 | 1.362x | 1.361x | 12/12 |
| FontTools, 32,768 values | Session | 124.505 | 134.836 | 56.206 | 2.399x | 2.215x | 12/12 |
| FontTools, 32,768 values | Warm | 131.635 | 137.138 | 58.358 | 2.350x | 2.256x | 12/12 |
| Installed FontTools with imports | Warm | 879.235 | 786.026 | 554.626 | 1.417x | 1.585x | 6/6 |

The final row uses a separate driver that imports the installed FontTools 4.63.0 module and runs 300 calls on 32,768 values. The full process includes module import and shutdown. Ordinary warm launches went from zero to 300 native hits. These inputs stress one library function. They do not establish the performance of a full font processing application.

## Limits and verification

The 12 existing workloads showed no broad gain. Fourteen pairs per workload produced geometric mean ratios of 0.991x for whole processes and 0.994x for job time. Native hit counts were unchanged. Monte Carlo had the largest job-time drop in performance (5.649 to 5.941 ms). The in-tree spectral norm was already native and differs from the external callback-based workload.

The measured gains apply to the covered functions. A more useful coverage metric for future work is the fraction of baseline execution time inside newly accelerated calls, with nested calls counted once. Always pair that with a whole-process timing against the previous build.

- The selected compiler, runtime, CLI, and standalone suites passed 1,277 tests and 14 subtests. A subsequent 17-test run of the numeric input module included one additional test, for 1,278 unique passing tests.
- The additional test covers 5,400 generated cases of one to three inputs, mixed lengths, empty inputs, signed zeros, extreme floats and division errors. All matched Python. A separate diagnostic counted 3,999 native completions. The rest used fallback.
- Another 2,279 differential checks passed. All 1,712 ZIP entries matched staging and passed CRC and uniqueness checks. After extraction all 12 programs matched stock CPython on initial and cached native launches. Three additional examples passed.
- The portable ZIP is 71,993,396 bytes. SHA-256 is `e1155e463cb9d69dd30010db250be10e855064fd208026dc0d3721f5e0be4655`.

## Reproduction

Use the same interpreter version, local pyperformance corpus and installed FontTools version on both sides. The timing runs are separate from the tests. Session means a single job through `session --native`. Warm means ordinary `run` after training each version in its own cache. Diagnostic runs are separate from the timed launches.

```powershell
$old = "dist/priority-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/coverage-verified-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$corpus = "../../recompyler-coverage/corpus/pyperformance-1.14.0/benchmarks"
python tools/kernel_lab/bench_numeric_inputs.py $old $new $corpus --pairs 12
python tools/kernel_lab/bench_numeric_inputs.py $old $new $corpus --installed --pairs 6
python tools/kernel_lab/bench_stencil_fusion.py --suite --previous $old --launcher $new --pairs 14
```

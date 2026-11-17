# RecomPyler

[Design notes](docs/README.md) explain the pipeline; [contributing](docs/CONTRIBUTING.md) covers builds, correctness gates and measurements. Historical studies and run results live in the separate `recompyler-archive` repository.

RecomPyler profiles ordinary Python scripts, tests CPU compilation on supported hot functions, and reports measured speedups alongside output checks. It includes a CPU and GPU benchmark for independent particle simulations.

## Try it

Use CPython 3.12 or newer for profiling, with a version also supported by
Numba if you want to try compilation. From the repository root, create and
activate a virtual environment, then install RecomPyler:

```sh
python -m venv .venv
# POSIX shells
source .venv/bin/activate
```

On Windows PowerShell, activate it with `.\.venv\Scripts\Activate.ps1`.

```sh
python -m pip install .
python examples/workload.py
python -m recompyler profile --no-compile --json hotspots.json examples/workload.py
```

Both runs print `Total final height: 4472.559453` for the bundled example.
Look for `advance_particle` in the profile. Its row shows how often it ran
and its self time, the time spent in the function itself. You can also use
the installed `recompyler` command in place of `python -m recompyler`.

The profiling-only path needs neither NumPy nor Numba. A C compiler is
optional for profiling. The profiler uses `sys.monitoring` and falls back to
slower Python callbacks if its native monitoring extension is unavailable.
The compilation trial below uses NumPy and Numba and can run on the CPU.
CUDA is optional for GPU batch trials and the separate particle benchmark.

### Try compilation and run the saved profile

```sh
python -m pip install ".[compile]"
python -m recompyler profile --json plan.json examples/workload.py
python -m recompyler run --plan plan.json --json run.json examples/workload.py
```

The last command executes the script again. Compare what it prints with the
plain Python run, then check its run summary or `run.json` to see whether
any work actually ran compiled. A small example can produce the same result
entirely in Python if the plan finds no worthwhile optimization.

| What you see | What it tells you |
| --- | --- |
| `verified` in the profile | The compiled candidate matched the captured calls on replay, including Python fallbacks. Check the sample and fallback counts. |
| `Recommended` in the profile | The single-call path was at least 1.05× as fast as Python, with enough estimated savings to cover that function's cached startup cost. |
| `worth it` in the profile | The estimated savings from recommended functions cover the estimated startup cost. Supported batch sites have a separate savings check during `run`. |
| Compiled, batch, or fallback counts in the run summary | What the saved-profile run actually executed. A fallback call used Python. An empty set of functions and batches indicates no compiled work was reported. |

Warm call or batch speed ratios describe the sampled helper work. For
whole-script performance, compare plain Python and `recompyler run` as
fresh processes on representative inputs, including startup, and check
the program's output.

### Profile your own script

```sh
python -m recompyler profile --json plan.json path/to/script.py -- --input data.csv
python -m recompyler run --plan plan.json --json run.json path/to/script.py -- --input data.csv
```

Each command executes your script as `__main__` from the current working
directory. Use scripts you trust to run, and account for their side effects
each time. Put RecomPyler options before the script path and the script's
arguments after it. Script output stays on stdout. The reports go to stderr
and, with `--json`, to the named file. Choose report paths distinct from the
script and its inputs.

Use `profile --no-compile` to diagnose hotspots without capturing calls for
replay. For a one-line report for tools, use
`profile --format compact --limit 5 --json profile.json path/to/script.py`.
The compact schema is `recompyler.profile.v1`. It includes hotspot and
candidate summaries without captured argument values. Use the default
detailed JSON for saved-profile runs because it retains batch and source
details. Keep the script, inputs and environment representative of the
profile and regenerate it after changes. Use repeatable `--include PATH`
options to bring additional files or directories into the profile's
application scope.

### Understand when calls stay in Python

RecomPyler tests supported functions using sampled calls. Numeric helpers
and some functions that work with numeric containers or plain Python
objects can be candidates. Eligibility depends on the function and the
observed calls. Check the profile for reasons a candidate was skipped or
declined. Verification covers captured results and supported argument
mutations. During `run`, guarded calls that cannot use the compiled path
go back to Python, including unsupported input types and cases where fixed
width arithmetic could differ from Python.

A saved-profile run can use compatible ahead-of-time artifacts if profiling
successfully produced them in the cache. Building those artifacts may
require a local C compiler, such as MSVC on Windows. If a plan assumes
ahead-of-time startup and a required artifact or specialization is missing,
the call may fall back to Python. Other plans may compile on first use.
`--force` bypasses the startup savings check and may allow compilation on
a cache miss. It still uses the profile's candidate selection and runtime
guards.

For supported call sites such as `[f(x) for x in xs]` and
`sum(f(x) for x in xs)`, `run` can also use a verified batch path.
Check the separate batch counts to see the backend and the number of
inputs processed.

The default compilation cache is `%LOCALAPPDATA%\recompyler\cache` on
Windows. Elsewhere it is `$XDG_CACHE_HOME/recompyler` when set and
`~/.cache/recompyler` by default. Set `RECOMPYLER_CACHE` to choose another
location or `off` to disable this cache.

### See what depends on what, and declare input-chosen types

```bash
recompyler map path/to/script.py
recompyler profile --types args.exact=int,float --json plan.json path/to/script.py
```

`map` prints the script's dependency map: each function's region (the function plus everything it reaches) and its tier (`native` when the whole region can be compiled, otherwise what blocks it), and for each parameter which inputs its value and its type depend on. Inputs are argparse options (`args.NAME`), `argv[N]` and environment variables (`env:NAME`). `--plan` adds a profile's call counts and times; `--json` saves the map.

A profile sees the types used in its run. When a flag chooses a numeric type,
`--types SOURCE=TYPE[,TYPE]` declares alternatives to try. For supported
parameters the profiler converts captured arguments and compares the
compiled and Python results. Check the declared-variant report for which
variants were verified and built.

### Apply a verified optimization in Python

```python
from recompyler import optimize

samples = [(1.0, 0.5, 0.01), (2.0, 0.0, 0.02)]
fast = optimize(advance_particle, samples=samples)
print(fast.report)
print(fast(*samples[0]))
print(fast.map(samples))
```

Run `python examples/optimize_workload.py` for a complete example. `optimize` tests the CPU version against Python, then times the actual guarded call and batch paths. Each path activates independently when the warm measurement shows more than a 5% speedup. `report` includes the measured ratio and verification cost when available.

The first public API accepts pure functions with scalar numeric results and samples made of positional numbers or tuples. Only exact inputs from `samples` use the compiled path. New inputs and keyword calls run in Python. `.map()` uses the compiled path for a list or tuple matching the verified batch in size, order, and values. Other batches run as a regular Python loop. The reported timings include the runtime guards, with startup cost reported separately.

### Work directly with the experimental compiler

```python
from recompyler.lift import lift

fast = lift(advance_particle)
fast(1.0, 0.5, 0.01)                      # one call
fast.map([(1.0, 0.5, 0.01), (2.0, 0.0, 0.02)])  # many calls in one compiled loop
```

`lift` raises `recompyler.lift.Unsupported` with the reason if the function is outside the eligible subset.

`map` takes a backend, and every backend returns the same values as the Python loop:

```python
fast.map(calls, "parallel")   # all CPU cores
fast.map(calls, "gpu")        # CUDA
fast.map(calls, "auto")       # time each backend on the first batch of a size, then use the fastest
fast.map(rows_array, "gpu")   # 2-D float64, int64 or bool array in, array out
```

Passing a NumPy array with one row per call skips unpacking Python objects, which otherwise dominates large batches. On a Ryzen 7 9800X3D and RTX 5080, one million 128-step particle rows passed as an array took 665 ms on one CPU thread, 77 ms on all cores and 15.5 ms on the GPU including transfers. The same rows as a list of tuples took 318 ms on the GPU.

The GPU compiles with fused multiply-add turned off, so its floats match the CPU bit for bit. The first GPU batch of each input shape is also run on the CPU, and the GPU is used only if the two agree. Functions that build lists or use float `//` or `%` stay on the CPU, and `fast.gpu_note` says why. If CUDA is unavailable, `"gpu"` runs on the CPU.

### Compare CPU and GPU

```bash
recompyler benchmark --sizes 32 512 4096 32768 --json benchmark.json
```

The benchmark requires the `compile` extra. GPU measurements require a
compatible NVIDIA driver and CUDA toolkit. Use `--cpu-only` to skip CUDA.
If CUDA is unavailable, the benchmark prints the CPU comparison.

Each input is a particle with an initial position, velocity, and time step. Every backend integrates the same 128-step trajectories using the same inputs. The report compares Python, compiled single-threaded CPU, compiled multithreaded CPU, and CUDA with either resident inputs or a host-to-device and device-to-host round trip. It records first-call overhead separately from the median warm times and checks every backend against the Python results.

On a Ryzen 7 9800X3D and RTX 5080, the fastest compiled CPU path took 0.023 ms at 32 particles versus 0.383 ms for the CUDA round trip. At 32,768 particles, the fastest CPU path took 6.63 ms and the CUDA round trip took 0.72 ms. These are warm medians on one machine, measured with reusable buffers and shared constants resident on the GPU. Full historical example results are preserved in the sibling `recompyler-archive/benchmarks/rtx5080.json`.

## Development

```bash
python -m unittest discover -s tests -v
```

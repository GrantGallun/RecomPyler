# RecomPyler

**RecomPyler** is an automatic, multi-tier native compiler and fusion engine for Python 3.14 and NumPy. Run ordinary Python scripts with **zero code changes, zero decorators, and zero flags** — RecomPyler automatically accelerates hot loops, object-attribute kernels, generator pipelines, and NumPy expression chains while preserving strict CPython 3.14 semantics.

```sh
recompyler script.py [args...]
```

---

## Quick Start

### Portable Windows Bundle (Drop-In)
Download or build the standalone release (`recompyler-0.2.0-win-amd64`), which bundles the patched CPython 3.14 runtime, prebuilt native adapter, and CLI launcher (`recompyler.exe`):

```sh
recompyler doctor                    # verify runtime, native hooks, and cache
recompyler examples/workload.py      # drop-in replacement for `python script.py`
recompyler run --stats script.py     # show which functions ran natively / fused
recompyler cache info                # inspect cached native artifacts
recompyler cache clean               # clear compiled cache
```

### Asynchronous JIT (experimental Windows fork)

```sh
recompyler run --async-jit --stats examples/integral.py 20000000 1.0
```

Use this mode to try live optimization on CPU-bound programs that run for
several seconds. `RECOMPYLER_JIT=async` also selects it for ordinary script
and module launches. The default stays unchanged. This mode currently
bypasses normal warm packs, foreground stencils and exit training. A
program that already benefits from those paths can run substantially slower.

A broker samples the launching Python thread every 25 ms while idle.
Three observations of the same code make it eligible. A one-time local
monitoring callback loads support modules and verifies the compiler build
on the application thread. The broker snapshots eligible module functions
and methods. One private, lower-priority process runs the existing typed
compiler. The compiler receives bytecode and feedback without importing
the application. It returns relocatable images through the same 4 MiB
shared mapping. A pipe hands ownership back and forth with a sequence
number, length and checksum. Only one job can be outstanding.

The runtime checks the source, live function, code and dependencies,
then registers entries under the GIL. It links through the usual guarded
loader at a function start or loop backedge, including inside the first
call. The interpreter continues on a miss. Shared bytes are copied before
reuse. Registrations stay owned until shutdown, which cancels unfinished
work. This first version tries up to 16 distinct code objects once each.
It does not replace one running native version with another, optimize
generator resumes or persist results across processes.

With `--stats`, `sent` counts compiler requests, `installed` counts
registered functions, `loaded` counts linked entries and `hits` counts
native completions. `first_ms` measures time to first registration from
broker setup. `pending=1` means the program finished with work in flight.
Compare whole-process time and output against the default and plain Python.
A high hit count alone says little about elapsed time.

### Interpreter-free repeat launches (experimental)

On Windows x64 the portable launcher can cache a closed numeric script
and run it again without loading Python. Use this for trusted scripts
that do not depend on Python startup hooks.

```powershell
recompyler run --native --stats examples/sum.py 1000000
recompyler run --native --stats examples/sum.py 2000000
recompyler run --native --stats examples/integral.py 1000000 1.0
recompyler run --native --stats examples/sparse_counts.py 1000000
recompyler run --native --stats examples/graph_walk.py 250000
recompyler run --native --stats examples/particle.py 1000000 0.001
recompyler run --native --stats examples/particle_cloud.py 250000 0.01
recompyler run --native --stats examples/particle_batch.py 60000 60 0.01
recompyler run --native --stats examples/squared_error.py 50000 60 0.01
recompyler run --native --stats examples/deviations.py 1000000 7.0123
recompyler run --native --stats examples/text_scan.py map-42 100000
# For local package linking in this PowerShell session
$env:PYTHONNOUSERSITE = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
recompyler run --native --stats examples/calibrate.py 135 3
recompyler run --native --stats examples/calibrate.py 112 3
```

The first invocation uses Python to prepare a plan. Look for
`mode=native-cold` when that plan runs immediately, then `mode=native-run`
on a warm hit. Integer, float and Unicode inputs can change between runs.
Private numeric lists, fresh records and `array.array` inputs built from
fresh comprehensions or repeated singleton lists can stay native.
The calibration example links a local package, including a relative
import. The launcher verifies all linked sources before each native hit.
See [native eligibility and fallback](docs/NATIVE-ENGINE.md) for details.
Other examples cover sparse dictionary counts, a graph walk with a list
and a set, a mutable particle, and a list of particles. The particle
examples use ordinary Python classes with numeric fields and methods.
Eligible loops over numeric lists and object fields use AVX2.
`simd_loops` and `simd_items` count actual vectorized work.
Use `RECOMPYLER_STENCIL_SIMD=0` to compare with the scalar path.
The environment variable `RECOMPYLER_NATIVE_RUN=1` enables the same behavior for ordinary
`run` commands and direct `.py` launches. Unsupported scripts still use
Python. See the [example, limits and timings](docs/NATIVE-RUN-2026-12-14.md).

### Persistent native engine (experimental Windows x64)

For repeated jobs from one host, keep a private worker alive across scripts.
The worker reuses verified machine code with fresh data for every call.
Planning and Python fallback run in isolated child processes.

```python
from pathlib import Path
from recompyler.engine import NativeEngine

with NativeEngine(Path("recompyler.exe").resolve()) as engine:
    for size in ("10", "40", "100"):
        result = engine.run("examples/sum.py", [size], timeout=10)
        print(result.route, result.returncode, result.stdout, result.stderr)
```

Use trusted, noninteractive scripts that can skip Python startup hooks.
See [worker lifetime, isolation and protocol](docs/NATIVE-ENGINE.md).

### Run a module or package

Use the same module name and arguments you would give Python with `-m`.
The portable launcher uses the bundled interpreter. Install third-party
packages where that interpreter can find them.

```powershell
recompyler -m json.tool config.json
recompyler run --stats -m markdown -x tables README.md
```

A package runs its own `__main__.py`. Options after the module name belong to
the program. File-backed modules and directly executed scripts keep separate
compilation caches, even when they use the same source file.

### Interpreter-free numeric executables (experimental)

From the checkout, compile a closed module of typed functions on Windows x64
using CPython 3.14, llvmlite and MSVC. The resulting executable runs without Python.

```powershell
python tools/build_standalone.py examples/linked_checksum.py --check
python tools/build_standalone.py examples/linked_checksum.py -o checksum.exe
.\checksum.exe 12000 42
```

The example prints `2966759866`. The compiler accepts numeric arguments,
private mutable arrays, locally allocated numeric lists with `append`, and
direct calls between functions in the module.
Native guard failures exit the process. See the [standalone guide](docs/STANDALONE-2026-12-14.md)
for the supported subset, array file format, benchmarks and exit codes.

Ordinary `recompyler run` also recognizes some numeric loops that create
lists and pass them to helpers in the same module. It can inline the helpers,
keep the lists in native storage and cache the plan without annotations or
a separate build. The [launcher measurements](docs/STANDALONE-2026-12-14.md#automatic-list-compilation-in-run)
cover a sieve and a histogram, including startup costs.

### Repeated jobs and state isolation

Use `session` for a trusted, repeatable script when startup and imports take
more time than the work itself. By default it reads the script once and
keeps imported modules in memory until the session ends.

```powershell
recompyler session --arrays --stats --repeat 8 simulation.py
recompyler session --arrays --state local --jobs inputs.jsonl simulation.py --seed 42
'["first.npy"]', '{"state":"process","args":["second.npy"]}', '["third.npy"]' |
    recompyler session --arrays --preload-numpy --stats --jobs - simulation.py
```

| Flag | What carries over | When to use it |
|---|---|---|
| `--state shared` (default) | Imports and process state | Reuse loaded data and models |
| `--state auto` | Depends on the script and job arguments | Choose sharing, local resets or fresh processes automatically |
| `--state local` | Installed dependencies and process state | Reset counters or caches in project helpers |
| `--state process` | External effects, including file writes | Each job needs its own interpreter, random state or shutdown handlers |

Each nonblank line of the UTF-8 jobs file or stream supplies a JSON array of
strings appended to the fixed arguments. In the example, only the second request
uses a fresh process. The session waits for it to exit before continuing the
original interpreter. Only `{"state":"process","args":[...]}` is accepted as
an override. No job is automatically replayed.

Each job runs as its own `__main__`
with fresh globals and context variables. Standard output is flushed after each
job, including binary output, without adding separators. For `--jobs -`, stdin
belongs to the session and the script sees EOF. Closing the input ends the session.
The first failing job or malformed request stops the session. Earlier jobs may
already have written files. A successful `sys.exit(0)` continues to the next job.

`--arrays` or `RECOMPYLER_ARRAY_LOOPS=1` enables the guarded NumPy loop path.
In-process jobs skip the one-shot profiler and its background compilation.
Process jobs use the regular `run` command and read the script from disk each
time. `--no-jit` disables native session compilation, array acceleration and the import pack. With
`--preload-numpy`, the session imports NumPy before reading jobs. This moves
startup work earlier and requires a persistent interpreter. With `--stats`,
wait for `session=ready` on stderr before timing a live request. Per-job times
exclude setup and input waits. Drain stderr if using pipes for long sessions.

For in-process jobs the runner restores the working directory, `os.environ`
mapping, Python streams, arguments and search path. Imported module state,
random generators, logging, threads, file descriptors and exit handlers can persist.
Local mode removes newly imported Python helpers under the script directory
from the module cache. It keeps preexisting modules, packages containing loaded
native extensions, and modules outside the directory. Other code can retain
references to old objects. Restart for script edits. Use process mode for
scripts that close streams, leave threads running or require cleanup at exit.
All modes run with the caller's permissions.

### Native functions and partial loops

```powershell
recompyler session --native --stats --repeat 12 calculation.py
recompyler session --native --library-package mylib --stats --repeat 5 client.py
recompyler session --state local --native --arrays --jobs inputs.jsonl simulation.py
```

On the Windows CPython 3.14 fork, `--native` enables Tier-0 compilation in
shared and local sessions. Auto mode includes this path. The default shared
session still requires the flag. The compiler watches calls to script functions,
retains decoded bytecode and removes each job's native bindings before the
next request. No job is repeated for profiling.

Native sessions automatically plan dependencies from the script's imports.
As the script imports modules and defines functions, the compiler prepares
eligible library entries and application callers before their first use.
Simple numeric helpers can inline across module boundaries. Live guards
check bindings, code, defaults and supported module constants. Imported
packages keep their normal initialization order and installed files.

Use `--library-package NAME` to narrow library entry discovery to a module
and its descendants, or to name a dynamically imported package. Repeat the
flag for more packages. Runtime call discovery still covers unresolved
targets within that scope. Discovery is bounded and can miss late target
changes. Process jobs skip this session path. With `--stats`, `direct_hits`
counts whole native calls prepared before invocation. `library_direct_hits`
counts the library subset and `library_whole_hits` also includes entries
found at runtime. Inlined helpers execute within their caller.

Eligible loops can inline simple Python helpers reading integer or float
sequences and plain or slotted float fields. Guards check the actual arguments,
helper identity, code and defaults. General descriptors and arbitrary methods
remain outside this path.

If the surrounding function cannot compile, the compiler can enter a
straight-line integer reduction at a range backedge after Python executes
one iteration. A single accumulator and final index are committed together.
Overflow and unsupported types fall back to the original loop. For proven
integer sums of polynomials up to degree two, the compiler can evaluate the
remaining sum exactly using Python integers. This also works for descending
ranges. Floating-point sums never use this algebraic shortcut.

When only part of a wrapper can compile, the session checks for other
script functions referenced by the wrapper or passed as its first argument.
It can watch their actual calls instead of installing setup loops that
would block discovery. Proven closed-form reductions retain priority.

Session statistics split `native_hits` into `stencil_hits` (whole-function
completions) and `region_hits` (loop-region completions). A setup loop can
complete even when the expensive calls run in Python. The report also
includes `stencils`, `regions`, `closed_forms`, `compile_ms` and `deferred`.
Two unsuccessful jobs trigger a pause of four matching jobs, increasing to 64 after repeated
misses. When compilation dominates short single-kernel jobs with small inputs,
`baseline=1` marks one requested job run without that compilation. A clear
interpreter win pauses compilation for 32 matching jobs. Profiles are bounded
and local to the session.

### Register fusion in Tier-0

The Windows x64 stitcher forwards intermediate scalar values in registers by
default for eligible functions and loop regions. The same operation templates
compose across different expressions, including bounds-checked indexed loads
and reads of guarded numeric fields. A final checked array store can consume
the value and index from registers. Calls and memory writes end a group.
Straight-line, unit-step range loops can keep their cursor, bound and up to
two accumulators in registers across the per-iteration poll. Stable reads
and arithmetic can move outside eligible loops behind an empty-range check.
Other branches and polls end a group. Programs with partial resume maps use
the original stencils.
Integer overflow and division by either sign of zero retain the Python fallback.
Floating-point operations keep their order and individual rounding steps.

Set `RECOMPYLER_STENCIL_FUSION=0` before starting the process to compare
with the original Tier-0 stencils. This switch leaves the existing masked
arithmetic optimization, NumPy kernels and higher tiers alone. In `--stats`,
`fusion_groups`, `fused_ops`, `slot_loads_saved` and `slot_stores_saved`
describe installed code. They count each instruction once, regardless of how
many times the loop executes. `carried_loops` counts installed loops with a
register accumulator. See the [paired runtime measurements](docs/DISCOVERY-2026-12-14.md)
for the effect on complete jobs and process time.

The scalar planner now tracks implicit length reads, removes redundant
copies and dead nontrapping writes, and can reload up to two values already
saved in the frame to keep a loop fused. Repeated buffer updates can use
local scalar temporaries and copied indices. Loop interchange and the SIMD
planner share the same ordered element expressions.

On Windows x64 with AVX2, eligible same-index loops over two equal-length
`array('d')` operands and a float scalar can run a cached four-lane kernel
starting at 8,192 elements. Each installed stencil owns its generated code.
The native adapter verifies the plan and keeps output private until the
entire loop succeeds. Set `RECOMPYLER_STENCIL_SIMD=0` before compiling to
disable this path independently of register fusion. With `--stats`,
`simd_hits` counts completed vector calls. See the
[shared planner measurements](docs/SHARED-2026-12-14.md) for limits and costs.

Tier-0 also supports local integer-key dictionary literals with homogeneous
integer or float values, and guarded numeric reads using exact string or
integer keys from a list. If a read fails after a dictionary update, the
interpreter resumes from a checkpoint after the update.

Seeded and repeated local numeric lists can grow past the initial 1,024
elements. Read-only nested integer lists and tuples are packed on entry and
can have different row lengths. Unsupported types, oversized integers and
invalid indices decline to Python. The conversion cost applies on every call.

More than one read-only object list can supply numeric fields, with separate
field offsets for each argument. Simple Python methods can inline when the
receiver class is known. Class binding, method code, defaults and instance
overrides are checked. Mixed numeric pairs preserve each result's type.
Multiple writable object layouts stay in Python.

The automatic runner records completed nested-row and multi-layout stencils
alongside the warm cache. It rebuilds their guards on a matching script call
in the next process. With `run --stats`, `layout_hits` counts completions
from these restored stencils and is included in total hits.

Integer floor division and remainder by positive powers of two use a signed
shift and a mask when the divisor is a known constant. See the
[container and shift measurements](docs/CONTAINERS-2026-12-14.md) for
session and process timings, including slower repeat launches.

### Automatic session routing

```powershell
recompyler session --state auto --stats --arrays --jobs inputs.jsonl simulation.py
recompyler session --state auto --stats --repeat 12 calculation.py
```

This opt-in mode checks the script before execution. Simple numerical code can
share the interpreter. Supported Python helpers beside the script trigger local
resets. Unknown calls, dynamic imports, exit handlers and other unsupported
operations use a separate process. A direct top-level comparison such as
`if sys.argv[1] == "export":` can isolate just that branch. Other conditions
are inspected conservatively. Statistics show `state=` and `reason=` per job.
Explicit process requests always win. This is a heuristic for trusted scripts,
with no guarantee of isolation. Use `--state process` whenever isolation is required.

For slower function loops, the ordinary runner can also try higher compiler
tiers. After three in-process jobs with identical arguments,
if both recent jobs took at least 100 ms, the next three matching requests use
the ordinary runner. The session keeps using it while its rolling median,
including launch, beats the faster of the two in-process samples by more than
15%. These trials use only jobs the caller requested. No extra runs are created.
Module-only loops and `--no-jit` skip timing trials. The native script cache
can retain one confirmed process win for the same script, argument list and
execution environment, keyed by a digest. Scripts with project helpers or
unresolved effects use session-only timing history. Timings cannot weaken
an isolation decision. Benchmark against explicit modes for your workload.

### Tuning a repeatable workload after saving

Run `recompyler tune benchmark.py [args...]` as an explicit build or editor task
for a representative **replay-safe** batch workload. The command can execute the
script up to 13 times, with closed stdin and captured stdout. File writes and
other external effects happen on every execution. Use a disposable output
directory when the benchmark writes files.

The command trains a missing cache once, verifies both warm routes and checks
that stdout matches throughout five alternating timing pairs. If one route wins
every pair, ordinary launches with the same arguments and working directory use
that route. Mixed timings keep the prior choice. A rebuilt cache generation
starts fresh. If the contents of an input file change while its name stays the
same, rerun tuning for the new workload. Tuning compares whole-process warm
times against the bundled runner's passthrough mode.

Use `recompyler tune --functions 4 benchmark.py` to test up to four cached
functions, starting with the largest native images. This is optional and
adds up to 11 launches per candidate, for up to 57 launches in this example.
Only use it on repeatable programs whose side effects are safe to repeat.

The tuner disables one function's native entry points and its nested entries
at a time. It keeps an exclusion only if all five paired launches are faster
and stdout matches. Previously accepted exclusions stay in place during the
search. The final comparison with passthrough decides whether to save the
new selection. Mixed results keep the previous route. Code already inlined
into another native function remains part of that caller.
Normal launches never replay the program. Run with `--stats` to see how
many function exclusions apply.

### Installing from Source / Wheel
```sh
python -m pip install .
# Optional: LLVM & NumPy for Tier-1/Tier-2 LLVM compilation and NumPy DAG fusion
python -m pip install ".[fusion]"
```

On stock CPython, `recompyler` supports `profile`, `map`, `run --plan`, and `optimize()`. Running with the RecomPyler CPython 3.14 fork (or the portable bundle) enables automatic zero-flag native execution across all tiers.

---

## How It Works (3-Tier + Automatic Fusion)

| Tier / Engine | Cold Startup Cost | What It Accelerates | Exactness |
|---|---:|---|---|
| **Tier-0 C Kernels & Copy-and-Patch Stencils** | **< 1.5 ms** (zero LLVM) | Numeric loops, branches, ASCII strings, 1D `list`/`array`/`memoryview`, local arrays, pure helper inlining, homogeneous object-attribute lists — across both user scripts and installed `site-packages` dependencies | **100% bit-exact** (`-fma`, transactional shadow buffers, exact `int64` overflow/div-by-zero/OOB bailout) |
| **Automatic General Stream Deforestation** | **< 1.5 ms** (zero LLVM) | Generators (`sum`/`max`/`min`/`any`/`all`, filters, closures, nested & chained), non-escaping list comprehensions (`xs = [...]; ys = [... for y in xs]; sum(ys)`, `len([...])`), `zip`, `enumerate`, `map`, `filter` (with `lambda`/builtins/user fns) | **100% bit-exact** (exact CPython 3.14 Neumaier `sum()`, escape & mutation analysis, empty/NaN/shadowed-builtin fallbacks) |
| **Automatic NumPy Expression-Chain DAG Fusion** | ~15–35 ms (lazy LLVM) | Non-escaping `float64` (4-wide AVX2) & `float32` (8-wide AVX2) ndarray DAGs (`+ - * / **2 sqrt exp sin cos log maximum minimum where < <= == != > >= & \| ~ y[mask]` into arrays, `.sum`/`.mean`/`.max`/`.min`/`.any`/`.all`, `np.dot`) with automatic multicore execution (`>= 262,144` elements, zero GIL) | **100% bit-exact by default** (fused AVX2 + exact NumPy `.sum()`/`.mean()`, NEP 50 `float32` scalar-promotion guard, exact `np.errstate`/FP-exception & in-place mutation guards); `--fast` enables register-fused SIMD `.sum`/`.mean`/`np.dot` & `float32` transcendentals |
| **Tier-1 Auto-JIT & Tier-2 Warm Cache** | Auto-JIT arms 250 ms after the first hot loop outside imports. Background training starts at exit. | Tier-1 compiles observed hot loops with LLVM at `-O0`. Tier-2 caches optimized `-O3` code across runs, including eligible functions in installed dependencies. | Guard failures return control to CPython. |

---

## Measured Speedups

Measured on Windows x86-64 (CPython 3.14.4 PGO baseline, zero CLI flags):

### Unmodified command-line programs

From a source checkout, run the standard-library and installed module entry
points with identical arguments, input and files. Install Markdown, Pygments,
charset-normalizer and tqdm for the full panel, or select only the four
standard-library cases. The launcher uses the Python runtime for these programs.

```sh
python tools/bench_modules.py --launcher dist/recompyler-0.2.0-win-amd64/recompyler.exe --pairs 8
python tools/bench_modules.py --launcher dist/recompyler-0.2.0-win-amd64/recompyler.exe --cases base64 json.tool ast tokenize
```

The benchmark checks exit status and stdout bytes on each launch. It measures
the first launch with an empty cache and compares median repeat times against
stock Python in alternating order. A ratio above 1 means RecomPyler was faster.

### Installed package workloads

Compare the portable runner with stock Python on Markdown, PyYAML, Jinja2,
Pygments, NetworkX, python-dateutil, packaging, mpmath and NumPy. Use matching
Python versions with access to the same packages. Pick a subset with
`--cases networkx jinja2` if needed.

```sh
python tools/bench_external.py --launcher dist/recompyler-0.2.0-win-amd64/recompyler.exe --pairs 8
```

The benchmark checks full stdout on every launch. It reports first-run and
repeat process times separately from the background cache publication delay.
The mode column distinguishes cached code, passthrough and repeated cold
runs. Add `--all` for TOML, Beautiful Soup and pycparser. Add
`--cold-against path/to/previous/recompyler.exe` to compare first launches
with a fresh cache for each process. Use `--cold-stock` to compare first
launches against stock Python. Both modes alternate order and wait
for the background worker after each launch, outside the timed interval.
With `--cold-against`, add `--compiler-times` to report median foreground
compiler time for each build alongside total process time.
See the [first-launch and repeat results](docs/STARTUP-2026-12-13.md)
and the [bytecode reuse comparison](docs/RETRY-2026-12-13.md).

The cold compiler remembers up to 16 failed candidates per run. If a
function gets another chance to specialize, it can reuse decoded operations
and parameter usage. The compiler checks live inputs and global bindings
again before installing native code.

Automatic mode skips profiling inside a script's leading imports. It resumes
at the first ordinary statement or explicit call in the script. If a module
does most of the work as an import side effect, use
`RECOMPYLER_DEPENDENCIES=full` to include that work in the profile.

The scalar buffer kernels accept native-format memoryviews, ordinary
`array.array` values and supported byte sequences. A subclass can override
indexing, and NumPy indexing returns scalars with different arithmetic rules.
These inputs fall back to Python for scalar loops. Eligible vectorized NumPy
expressions can still use the separate array fusion engine.

When a profile contains more than eight hot code objects from installed
packages, the background compiler favors loops with specialized indexing,
arithmetic and functions already accelerated on the first launch. It uses
the number of calls and branches to estimate compilation cost. It also checks
how many function calls it took a loop to reach 16 backward jumps. This heuristic
can miss profitable functions. Local project modules and the main script
still go through the normal planner.

In automatic mode, the foreground JIT also checks the arithmetic, indexing,
branch and call mix of installed dependencies before launching LLVM.
`--stats` shows candidates skipped by this check as `jit_deferred`. A single
accepted compilation can still exceed the 250 ms admission budget.
Use `--jit` for eager compilation or the full dependency setting below to
bypass this check.

To compare with the full dependency planner, set
`$env:RECOMPYLER_DEPENDENCIES = "full"` in PowerShell. The modes have
separate caches. Run the script once in each mode and wait for its cache
before comparing repeat launches. Use `Remove-Item Env:RECOMPYLER_DEPENDENCIES`
to return to automatic selection. Both modes retain the existing limit of
eight module workers and the 20-second background compilation budget.

### Experimental NumPy loops

Try independent, repeated array updates in a script with unchanged source.
In PowerShell, run

```powershell
$env:RECOMPYLER_ARRAY_LOOPS = "1"
recompyler run --stats script.py
Remove-Item Env:RECOMPYLER_ARRAY_LOOPS
```

The experimental pass recognizes straight-line elementwise loops with up
to 32 operations and eight assigned arrays. It supports multiple inputs,
nested expressions, and multiple updates in their original order. For example

```python
import numpy as np

def advance(x, y, bias, steps):
    for i in range(steps):
        proposal = np.tanh(0.5 * x + bias)
        x = np.maximum(-0.8, np.minimum(proposal + 0.1 * y, 0.8))
        y = 0.2 * np.sin(x - y) + proposal / 3.0
    return x, y, proposal
```

The pass supports ordinary arithmetic (`+`, `-`, `*`, `/`, unary negation
and `**2`) and selected direct NumPy calls. These include `sin`, `cos`,
`tanh`, `exp`, `expm1`, `log`, `log1p`, `sqrt`, `square`, `negative`,
`absolute`, `abs`, `fabs`, `add`, `subtract`, `multiply`, `divide`, `true_divide`,
`rint`, `ceil`, `floor`, `trunc`, `reciprocal`, `minimum` and `maximum`.
Every operation must consume an array. Inputs must be finite,
C-contiguous float64 arrays of the same shape, with at least 65,536 elements
and four million element updates. Python float and small integer coefficients
are supported. The trip count must be a Python integer from 8 through 4096.
The script or function must have a distinct line after the loop. Index-based
reads, reductions, array broadcasting, in-place updates, and branches within
the loop stay in Python.

On Windows x64, compatible arithmetic loops now run as generated AVX2 code.
For example, the update `x = 3.72 * x * (1.0 - x)` keeps four elements in
registers across all iterations. The compiler emits separate rounded operations
and checks floating-point exception flags before committing results.
The supported operations are addition, subtraction, multiplication, division,
square, square root, minimum, maximum, negation, absolute value, reciprocal
and rounding with `rint`, `ceil`, `floor` or `trunc`. The compiler handles up
to 64 logical slots for inputs and temporary values. It keeps heavily used
values in registers, reloads immutable inputs and saves other live values in
private worker memory. Transcendental functions keep the NumPy path. On this
path smaller arrays use fewer workers to limit contention between operations.
Loops with several transcendental calls can use more workers for the same array size.
Set `RECOMPYLER_ARRAY_SIMD=0` to compare the same script with NumPy scheduling.

The Windows launcher also carries bytecode for NumPy startup and its Python
dependencies. Array mode checks the source Python selected before reusing it.
This helps freshly extracted or read-only copies. The launcher keeps regular
module search order, including user-installed packages. Set
`RECOMPYLER_IMPORT_PACK=0` to use normal imports. With `--stats`, `import_pack`
counts checked bytecode hits and `numpy_imports` is the NumPy subset.
Custom `PYTHONPATH`, `PYTHONOPTIMIZE` and `--no-jit` bypass the pack.

`numpy_loop=` in the statistics indicates the first successful entry.
`backend=avx2` includes `native_compile_us=` for validation and code generation.
`backend=numpy` uses NumPy operations on private worker buffers.
`ops=` counts operations per iteration and `buffers=` counts logical output
and temporary slots. Small arrays,
unsupported bytecode, modified error settings and detected floating-point
exceptions keep the original Python loop. `--no-jit` disables this experiment.
Use it on single-threaded workloads without tracing, concurrent mutation
or code that observes intermediate loop state. This path uses CPython 3.14
line monitoring and remains opt-in.

### Finding missed optimizations

Use the [coverage audit](docs/COVERAGE-AUDIT-2026-12-15.md) to rank functions by estimated uncovered time, replay failed compilation attempts and compare two portable builds on your own scripts or the bundled suites.

### 12-Workload Pure-Python Suite (`tools/bench_suite.py`)
Run the benchmark from stock CPython to compare it with a portable build.

```sh
python tools/bench_suite.py --launcher dist/recompyler-0.2.0-win-amd64/recompyler.exe --pairs 8
```

Each workload starts with an empty cache. Once the background compiler publishes
its result, the suite alternates the launch order and reports medians. The compute
columns time `m.run()`. The process columns include launcher startup, imports and
shutdown. Every launch must match the reference program's printed result. Some
workloads round their results before printing. The rejection column counts the
most cache entries rejected on any one warm launch for that workload.

**Earlier measurements** (in-process `m.run()` timings excluding startup and imports)
- **Warm Geomean across all 12 workloads:** **`14.05×`** (`12/12` exact, `0` rejections)
- **Zero-LLVM Cold Run #1** (`7/12` workloads accelerated on the very first call):
  - `07_monte_carlo`: **42.5× cold** / **121.6× warm**
  - `06_text_lexer`: **26.7× cold** / **86.1× warm**
  - `12_array_math`: **23.9× cold** / **57.5× warm**
  - `02_spectral_norm`: **14.9× cold** / **22.6× warm**
  - `03_fannkuch`: **13.1× cold** / **13.6× warm**
  - `04_mandelbrot`: **11.1× cold** / **66.1× warm**
  - `01_nbody`: **9.7× cold** / **10.5× warm**

*Whole-process CLI timings (`recompyler.exe script.py`, including startup and imports):*
- **Tiny 200-item JSON script:** `85.9 ms` vs `93.9 ms` stock Python 3.14 (zero startup penalty)
- **N-body (25,000 steps mutating `Body` objects):** `98 ms` Cold #1 vs `195 ms` stock Python 3.14 (~2× whole-process speedup, bit-exact final energy)
- **Long one-shot compute script:** `202 ms` Cold #1 / `178 ms` Warm #2 vs `3,345 ms` stock Python 3.14 (**16.6×** / **18.8×**)

### Automatic General Stream Deforestation (200k `array('d')`, zero LLVM)
| Pattern | Plain CPython 3.14 | Fused Tier-0 | Speedup |
|---|---:|---:|---:|
| `len([x for x in a if x > 2.0])` (listcomp deforested) | 9.72 ms | 0.41 ms | **23.6×** |
| `sum(i * x for i, x in enumerate(a, 1))` | 13.77 ms | 0.60 ms | **22.9×** |
| `sum(map(lambda x: x*x, filter(lambda x: x > t, a)))` | 21.60 ms | 0.98 ms | **22.1×** |
| `sum(x * y for x, y in zip(a, b))` | 15.11 ms | 0.70 ms | **21.6×** |
| Chained listcomps `xs = [...]; ys = [... for y in xs]; sum(ys)` | 13.87 ms | 0.82 ms | **17.0×** |
| `sum(x * x for x in a if x > 2.0)` | 9.52 ms | 0.50 ms | **19.2×** |
| `max(x * x - x for x in a)` | 11.92 ms | 0.51 ms | **23.2×** |
| `any(x > 999.0 for x in a)` | 8.01 ms | 0.34 ms | **23.4×** |

### Automatic NumPy Expression-Chain Fusion (1M–4M `float64` / `float32`, vs. Eager NumPy 2.4.4)
| Pattern | Eager NumPy 2.4.4 | Fused AVX2 (+ Multicore) | Speedup |
|---|---:|---:|---:|
| `y = np.sqrt(a*a + b*b); y[y > t].mean()` (1M `f64`) | 9.46 ms | 0.41 ms | **23.1×** |
| `y = np.sqrt(a*a + b*b); y[y > t].max()` (1M `f64`) | 12.57 ms | 0.89 ms | **14.1×** |
| `np.dot(a + b, a - b)` (1M `f64`, `--fast`) | 3.30 ms | 0.26 ms | **12.9×** |
| `y = np.sqrt(a*a + b*b); y[y > t].sum()` (1M `f64`) | 11.02 ms | 0.86 ms | **12.8×** |
| `np.where(a > b, np.exp(-a), np.exp(-b))` (4M `f64`, multicore) | 68.41 ms | 8.22 ms | **8.3×** |
| `np.sqrt(a * a + b * b)` (4M `f32`, 8-wide AVX2 + multicore) | 15.65 ms | 1.94 ms | **8.1×** |
| `np.sqrt(a * a + b * b)` (4M `f64`, 4-wide AVX2 + multicore) | 26.93 ms | 4.63 ms | **5.8×** |
| `(a * b + c * d) / (a + b + 1.0)` (1M `f64`) | 9.59 ms | 1.71 ms | **5.6×** |

---

## CLI Reference

| Command | Description |
|---|---|
| `recompyler script.py [args...]` | Drop-in shorthand for `recompyler run script.py [args...]` |
| `recompyler run [flags] script.py [args...]` | Run a script with automatic Tier-0/1/2 compilation and fusion |
| `  --stats` | Print native acceleration summary (`stencils`, `numpy_fused`, `tier1_jit`, `warm-cache`, wall time) to `stderr` |
| `  --fast` | Opt in to register-fused SIMD reassociation for NumPy `.sum()`/`.mean()`/`np.dot()` (maximum speed) |
| `  --jit` / `--no-jit` | Force eager mid-run Tier-1 JIT or disable mid-run JIT |
| `  --cache-dir PATH` | Override the compiled artifact cache directory |
| `recompyler doctor` | Inspect Python runtime, native fork adapter capabilities, optional dependencies, and cache status |
| `recompyler cache [info\|clean]` | Inspect or clear the compiled script cache |
| `recompyler profile script.py` | Profile hotspots and verify single-function speedups (`--json`, `--no-compile`) |
| `recompyler map script.py` | Print the dependency and compilation eligibility map |
| `recompyler --version` | Print the installed RecomPyler version |

Environment variables:
- `RECOMPYLER_STATS=1`: always print `--stats` summary to `stderr`
- `RECOMPYLER_ENTRY_STATS=1` prints the summary plus warm entry attempts,
  deoptimizations and retirement state to stderr. Each row identifies the
  source file, function, line, event and bytecode offset. A retired entry
  stops receiving native attempts for the rest of that process.
- `RECOMPYLER_DEPENDENCIES=full` profiles leading imports and disables the installed-package prefilter.
- `RECOMPYLER_FAST=1`: same as `--fast`
- `RECOMPYLER_THREADS=N`: set thread count for multicore NumPy DAG fusion (`1` disables multithreading; default: up to 8 hardware threads)
- `RECOMPYLER_STRICT_NP_REDUCE=1`: force bit-exact NumPy reductions (default)
- `RECOMPYLER_JIT=0|1`: disable or force eager mid-run Tier-1 JIT
- `RECOMPYLER_CACHE` / `RECOMPYLER_LIBRARY_CACHE`: override cache location

---

## Building a Standalone Release & Running Tests

```sh
# Rebuild the 61 build-time Copy-and-Patch stencils (only if tools/gen_stencils.py changed)
python tools/gen_stencils.py

# Rebuild the native fork adapter (_recompyler_fork)
python tools/build_ir_fork_entry.py

# Build a self-contained portable Windows release in dist/recompyler-0.2.0-win-amd64/ (+ .zip)
python tools/build_release.py

# Build a standard Python wheel
python -m pip wheel --no-deps --no-build-isolation -w dist .

# Run test suites
python -m pytest tests/test_stencil_expanded.py tests/test_stencil_masked_arithmetic.py tests/test_typed_run_cli.py tests/test_typed_tier.py tests/test_typed_native_cache.py tests/test_typed_loop_entries.py tests/test_typed_entry_toll.py tests/test_ir_fork_entry.py
```

Additional architecture and contribution notes live in [docs/README.md](docs/README.md) and [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md).

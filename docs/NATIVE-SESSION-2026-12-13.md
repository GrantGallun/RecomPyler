# Native sessions and guarded range reductions

December 13, 2026 · Windows x64 · CPython 3.14.4 · NumPy 2.4.4

The new build is `native-session-1214` and the previous one is `auto-final-1214`.
Both portable distributions identify as 0.2.0. The new ZIP's SHA-256 is
`7934a4c340709dca4ccef23f68040d98cc26a82770110b420d85256257d526e1`.

## Existing and new sessions

Each timing is the median duration of a complete batch in milliseconds, including
process startup, imports, script setup, compilation, output and shutdown. Each
row has six paired comparisons with alternating order. The faster release won
all six pairs in every row. Each pair started with an empty runner cache.
The repeat row reused the scalar cache in a second session.

| Batch | Jobs | Previous | New | Previous / new |
|---|---:|---:|---:|---:|
| Integer loop, first automatic session | 12 | 995.58 | 182.57 | 5.45× |
| Integer loop, repeat automatic session | 12 | 528.35 | 178.28 | 2.96× |
| Integer loop between Python output calls | 6 | 472.77 | 84.53 | 5.59× |
| Helper reading indexed integers | 6 | 187.52 | 100.60 | 1.86× |
| Helper reading slotted float fields | 6 | 137.73 | 111.06 | 1.24× |
| Exact quadratic sum | 6 | 889.85 | 64.01 | 13.90× |
| External suite NumPy driver | 6 | 866.11 | 221.92 | 3.90× |

The two scalar rows use the same five-million-iteration modulo workload as
the [previous routing experiment](AUTO-SESSION-2026-12-13.md). Both launchers
used automatic mode. The new session took the native path from the first job,
eliminating the need for child-process trials on this workload.

The NumPy row used `--state auto --arrays` on both sides. The unchanged driver
prints the full array as hex. The updated selector understands that formatting,
so repeated jobs can share a loaded NumPy installation. This gain includes
import and process reuse. The other four workloads compare previous shared
sessions with new shared sessions using the opt-in `--native` flag.

Every one of the 84 timed batches matched the full repeated stdout of a
stock-Python reference for its deterministic script. The candidate reported
the expected acceleration on all 324 jobs. These selected examples measure
the new paths and should not be extrapolated to arbitrary Python applications.

A separate six-order comparison on the extracted build checked 504 more
job outputs. The integer batch took 166 ms in automatic mode, 572 ms with
fresh processes, and 2,049 ms in the default shared interpreter. All six
automatic runs started in-process. The mixed eight-job array batch took
306 ms automatically, 301 ms with manual local and process selection, and
810 ms with separate processes. The selector chose four shared jobs, two
local resets and two process jobs in the expected order each time.

## Ordinary execution against stock CPython

The extracted ZIP also ran the original two panels with default settings,
without the session command. Each repeat comparison used four alternating
pairs per workload. The core panel's geometric means were 3.94× for the
whole process and 14.61× for computation. All 12 warm medians beat stock
with zero cache rejections. Some programs round their displayed outputs.

The external package panel showed substantial first-use variability.
The first launch for each driver on this extracted installation measured
0.581× in aggregate against stock medians. NetworkX took 1,100 ms once,
then 249 ms on fresh compiler caches on the same installation. That
single-launch observation includes first-use filesystem and import effects
and does not isolate their causes. A separate set of four alternating
fresh-cache pairs per driver measured 1.026×, with five slower medians.
The repeat comparison measured 1.201×. Seven of the twelve repeat routes
used passthrough. The panels used the following median ratios against stock.

| External driver | Fresh cache, reused installation | Repeat | Repeat route |
|---|---:|---:|---|
| Markdown | 1.097× | 1.351× | Warm cache |
| PyYAML | 0.918× | 1.213× | Passthrough |
| Jinja2 | 1.092× | 1.183× | Passthrough |
| Pygments | 1.051× | 1.122× | Passthrough |
| NetworkX | 1.119× | 1.199× | Passthrough |
| dateutil | 0.971× | 1.059× | Passthrough |
| packaging | 1.068× | 1.138× | Cold |
| mpmath | 0.921× | 1.127× | Warm cache |
| NumPy | 1.106× | 1.151× | Cold |
| toml | 0.917× | 1.200× | Passthrough |
| Beautiful Soup | 1.207× | 1.535× | Warm cache |
| pycparser | 0.897× | 1.200× | Passthrough |

The NumPy driver is the only one of these 12 sources that automatic sessions
currently admit in-process. Unknown external imports still require processes.
The results above include interpreter, package loading and output costs. To
isolate changes since the previous build, use the paired session table above.

## Scope and fallback

- A session watches local call sites on the root script and eligible wrappers.
  It retains decoded bytecode, rechecks live bindings, and closes native handles
  between jobs. It skips compilation if the monitoring slot is already occupied.
- Whole-function compilation supports additional direct, same-module helpers
  reading numeric sequences and guarded float fields. The runtime checks helper
  code and defaults even when the function object keeps its identity.
- A range region can execute after one Python iteration with unsupported
  operations before or after the loop. It requires an exact private range
  iterator, one integer accumulator and straight-line arithmetic. The live
  index and accumulator are updated together on success. Arithmetic failure
  returns to Python with the earlier state intact.
- The polynomial route proves a sum of constant, linear and quadratic terms
  from the bytecode. It uses integer arithmetic for the remaining progression,
  including non-unit and negative steps. It requires at least 256 remaining
  iterations on this Windows build. Other eligible reductions use native
  iteration. The ordinary runner considers the formula ahead of full-function
  compilation for large first integer arguments. A session can prefer it
  independently of the first argument.
- The session tracks successful completions per function, argument-size band
  and request hash. Failed probes back off. Short jobs with a high compile cost
  can use a requested job as a timing baseline. Timing never weakens process
  isolation or duplicates a request. This policy is a heuristic and can miss
  input changes in a size band. Use explicit process isolation when needed.
- The array path declines module execution with split globals and locals.
  The default NumPy underflow policy keeps subnormal results on both paths.
  Invalid operations, division by zero and overflow still trigger replay in Python.

## Reproduction

Run in the project checkout with both portable builds present.

```powershell
$name = 'recompyler-0.2.0-win-amd64'
$old = "dist/auto-final-1214/$name/recompyler.exe"
$new = "dist/native-session-1214/$name/recompyler.exe"
python tools/kernel_lab/bench_native_session.py $old $new --pairs 6
python tools/kernel_lab/bench_session_auto.py $new --rounds 6
python tools/bench_suite.py --launcher $new --pairs 4
python tools/bench_external.py --launcher $new --all --pairs 4
python tools/bench_external.py --launcher $new --all --pairs 4 --cold-stock
& $new session --state auto --stats --repeat 12 calculation.py
& $new session --native --arrays --stats --jobs inputs.jsonl simulation.py
```

The targeted regression run passed 303 tests. The packaged sources matched
the checkout and the ZIP passed CRC verification.

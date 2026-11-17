
## Test-first result handling
The first fixture run found email policy headers are str subclasses, not exact
str values. Project header values to strings explicitly; typed digest remains
strict and rejects unexpected output types.

## Step 1 interface
Run `python bench/libs/runner.py` from the clone for fresh-process correctness.
`--timing` takes the shared root lock and records three 0.2-second-or-longer
batches per case. JSON stores per-call seconds, batch seconds, repeat count,
warm-up and typed output digest. `--pypy PATH` probes only that interpreter's
installed packages; no CPython binary packages are injected into PyPy.
Fixtures include 15 cases across all 14 S85 package roots. Census scope is
reported explicitly as modules loaded by preparation/execution, not all files
in a distribution. Imports and setup are outside measurement.

## Evidence so far
- Workload fixtures: all 15 CPython outputs deterministic; six roots import under
  local PyPy. Stock timing deferred while other heavy jobs are visible.
- Correctness probes use explicit candidate installation, never deployment.
  Loaded-module census budgets are 60 seconds per workload, and report every
  unattempted function. A partial pass does not prove every native body ran.
- GPU S86: numba-cuda LTO reintroduced FMA after NVVM fma=False. Raw particle
  probe changed from 62/73 mismatches to 0/73 with strict PTX (LTO disabled for
  the generated device helpers and kernel). No GPU speed claim is made.
- Source-fix review found no concrete wrong result or crash. Affected files:
  27 tests passed, including the adversarial multiply/add/subnormal/zero case.
- First fast gate had missing local _flat_native and old GPU failures. Built
  _flat_native offline with its required signature macro. Superseded failed
  gate was stopped at 88%; the corrected warm gate is running with one worker
  alongside the serial census (two active correctness workers total).

## Current acceptance boundary
The strict CUDA repair is commit3ca8d5ea and passed the 3996-test fast gate.
The counted library pass verifies native execution for nine workloads; all six
zero-entry workloads remain explicitly unverified. Full current data is in
RESULT.md and results/installed-counted-correctness.json. No counter wrapper
may be used to claim speed. Cold imports and decision-cache policy have ten
focused tests; the opt-in hook remains a partial delivery prototype. A matching
receipt cannot supply timings to newly generated code. Native object relocation
must pass a fresh-process execution test before cache delivery can be complete.

## Explicit component accounts

Use the same automatic account command for entry-component diagnostics:

```
python -m bench.libs.account --split components --only identity attribute_chain tuple_index --component-compiler t1 --tier result --pairs 3 --output .cache/components-t1.json
```

Use `--component-compiler llvm` for the existing LLVM prepare/install API.
`--tier inner` omits importtime observations; `--pypy EXISTING_EXE` adds the
same component loop in fresh PyPy processes (startup included, not PyPy-warm).
No extra worker or timing script is needed. The normal timing lock, owner
validation, offline bytecode preparation, digest checks, and load reporting
apply. Dependencies must already be installed and native extensions built in
this clone. Failed or declined candidates remain errors, never stock fallbacks
labelled as compiled results.

These three fixtures retain one argument throughout an identical Python call
loop on every engine. The reported per-call duration includes that loop; it is
not the isolated native-body cost or the public argument-ownership floor.
Compilation is explicit here: the `compile` bucket includes importing and
setting up the requested compiler, then compiling once. This does not grade the
warm compiler budget in `compile_scaling`. Cached program measurements still
require zero compilation on their run path.

Generated `component_comparison` contains paired median intervals for the whole
process and for work, with each sample's whole and work accounts alongside.
The whole includes compilation. Work remains unexplained until native samples
are available; installed handles do not prove native coverage. T1 operation,
patch, copied-byte and code-size counts are deterministic. Timed T1 bodies use
`counted=False`; native entries/crossings/guards/allocation counts stay null.
A successful attachment is counted once, outside the call loop.

Component installs are explicitly labelled `installed_candidate`; default
installs stay zero. `headline` is `not-applicable` and the admission APIs reject
this group. These numbers cannot replace the shared19 or CPU scoreboard.

The LLVM component group also includes `heap_find_0` and `heap_find_4`: the actual
unchanged `recompyler.heap._find`, on real `_Cell` chains of zero/four parent
links. Its argument remains retained by the identical driver on every engine.
After the loop, an exact root-identity check projects the result to a typed,
portable digest; `component_fixture` records the target and link count. It is
not substituted with `identity` or a traversal using a different local.
Current T1 classification and public frameless admission refuse this function's
source-argument rebinding. That refusal remains binding; a frame-entry seed may
also refuse. No native coverage or cold-handoff count is inferred from the
fixture, a body address, or an installed handle. Heap imports are included on
both sides, and PyPy is reported unavailable if it cannot import those actual
local dependencies. These cases do not reproduce a historical 18 ns floor by
assumption.

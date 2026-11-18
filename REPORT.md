# Worker B generator report

Branch `codex/generators` started at `7b5e2ffc`. The commit titled
“Compile typed generator starts and resumes” contains the implementation,
regression tests, and this report.

## Implementation

`compile_typed(function, generators=True)` can register the original start
and resume offsets of synchronous generators on the fork. It also discovers
nested generators and generator expressions without invoking the factory or
creating substitute closure cells. Nested entries verify the executing
frame's code, globals and builtins. Each invocation uses its live cells.

Before yielding, the native body publishes boxed locals, the real operand
stack and the original bytecode position. The fork finishes the suspension
with its yield or yield-from action. A resumed frame's stack tags are checked
before ownership changes. Captured arguments stay in their cells. Exact
list and tuple iteration advances the real iterator so changes made between
resumes are visible. The fork routes injected exceptions and close through
the interpreter. Unproved delegation targets and non-None delegate sends
also continue in the interpreter.

## Coverage

The census scanned Python functions and methods in the six standard-library
modules used by the everyday probe, including generator code among their
nested constants. Registration was checked for each distinct generator code
object. A registered offset can still leave to the interpreter when its
guards fail.

| Module | Generator code objects registered / found | Offsets |
| --- | ---: | ---: |
| `base64` | 0 / 0 | 0 |
| `colorsys` | 0 / 0 | 0 |
| `difflib` | 19 / 19 | 70 |
| `json.encoder` | 3 / 3 | 38 |
| `statistics` | 15 / 15 | 30 |
| `textwrap` | 1 / 1 | 2 |
| **Total** | **38 / 38** | **140** |

The JSON offsets cover `_iterencode_list` (12), `_iterencode_dict` (16) and
`_iterencode` (10). The inspected `base64` version uses eager comprehensions
for its Base85 helpers.

## Time account

Release x64 fork, CPython 3.14.4. JSON used the seeded 400-item `doc` from
`claude-probes/everyday.py`. The float workload was
`sum(x * 1.5 for x in values)` over 20,000 seeded floats. In each cohort ten
pairs alternated the order of baseline and native registration. Each sample
averaged eight complete calls. LLVM preparation and handle installation
were outside the steady-state samples. Counts and optimized IR were
collected separately from timing. All results matched the interpreter.

| Workload | Interpreter median | Native median | Median paired change | Start-only paired change |
| --- | ---: | ---: | ---: | ---: |
| `json.dumps(doc, indent=2)` with the normal encoder | 0.178 ms | 0.175 ms | -0.002 ms | |
| Same call with `c_make_encoder = None` | 1.306 ms | 2.843 ms | +1.412 ms | +0.296 ms |
| Float generator expression | 0.456 ms | 0.685 ms | +0.223 ms | +0.059 ms |

- **Normal JSON.** The checkout's C encoder accepts indentation. The timed
  path made zero generator entries and the paired difference is within
  noise. The unused native preparation took 17.08 s. The first measured
  calls after preparation were 0.423 ms and 0.353 ms.
- **Pure-Python JSON.** The 803 starts and 38,018 resumes show how often
  these short regions cross the native boundary. The adapter completed
  5,698 native yields. Python generator delegation continues in the
  interpreter at `SEND`, adding handoffs in the recursive chunk path. The start-only variant saved about 1.115 ms of the full
  variant's 1.412 ms penalty. That difference includes resume dispatch,
  frame materialization, guard exits and bytecode work displaced by the
  native region. Preparation took 16.45 s. The first measured calls were
  1.439 ms and 2.450 ms.
- **Float expression.** Each call made one native start, 20,000 native
  resumes and 20,000 native yields. The interpreter handles the final
  iterator exhaustion. The 0.223 ms paired
  loss is about 11 ns per item net. Exact sequence stepping removed the
  hot `PyIter_Next` call and its frame sync. In development it reduced the
  paired penalty from 0.287 ms to 0.185 ms. The optimized code still boxes
  one new float per item. The start-only variant spent 0.059 ms even with
  the resume bodies absent. Preparation took 0.127 s. The first measured
  calls were 0.555 ms and 1.136 ms.

Generator installation is opt-in. The two workloads that execute generator
bodies lose when the full entry set is active, and start-only registration
also loses. This work does not enable generator entries in the default
typed tier. Coroutine and async generator compilation, delegated Python
generator SEND bodies, and consumer fusion are outside this change.

The local replay scripts and raw logs are under `.cache` in this worktree.
With `PYTHONPATH=src`, run the fork interpreter on
`.cache/gen-bench.py time json`, `.cache/gen-bench.py time json pure split`,
or `.cache/gen-bench.py time sum split` under the workspace timing lock.
`.cache/gen-coverage.py` reproduces the registration census.

## Verification

The required `tests/test_typed_tier.py` gate passed on both interpreters.
The fork passed all 82 tests. Stock CPython passed the 75 ordinary tests
and skipped seven fork-only tests. The stock run used a separate scratch
build of the native extensions with matching stock headers and build
signature.

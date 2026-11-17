# Contributing

Use a supported local Python with the project's dependencies already available. Start from an isolated clone/branch. In this workspace do not install or download dependencies: record what is missing and continue independent work. Native sources use [setuptools](../setup.py); on Windows with the local compiler, build from the repository root:

```powershell
python setup.py build_ext --inplace --build-temp .cache/build
$env:PYTHONPATH = "$PWD/src"
python tools/affected_tests.py --run
python tools/full_suite.py change-name --workers 1 --chunks 24
```

Write a failing test before changing behavior, then run affected tests while editing. Before every commit use the fast gate above (`-m "not slow"`) with persistent per-clone `.cache/rc` and `.cache/numba`; [affected_tests](../tools/affected_tests.py) configures those caches. This run uses one below-normal correctness worker. The integration owner runs the slow tier; a fast pass is not a full-suite claim.

For deletion or retirement, collect line coverage across the fast suite, [self-host](../tools/ir_self_host.py) and [stdlib execution](../tools/stdlib_self_host.py), then check references and imports. A line never reached by one workload is not dead code. Keep the [IR census](../tools/ir_census.py), self-host and all S84 stdlib comparisons green. Reports must distinguish prepared, installed and actually executed bodies, missing tests, and partial runs.

Take measurements only under the workspace `TIMING.lock` protocol, with fresh-process comparisons, exact output checks, CPython JIT-off and JIT-on controls, and PyPy where it runs. Report cold-cache and warm-cache whole-program geometric means and default installed count first. Never install slower code by default.

Commit product source, tests, used tools, benchmark harnesses and these short notes. Write evidence to workspace `evidence/<run>/` or ignored `.cache/`. Preserve historical material in `recompyler-archive`. Merge accepted peer commits by Git; never execute copied peer files. Coordinate active-file changes in workspace REQUESTS.md and propose rule changes there; RULES.md belongs to steering.

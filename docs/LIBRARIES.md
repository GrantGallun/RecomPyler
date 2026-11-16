# Libraries

The public [enable/disable exports](../src/recompyler/__init__.py) load [library delivery](../src/recompyler/libraries/hook.py) lazily. An explicit session observes selected imports, discovers functions without invoking descriptors, and leaves cold or unverified functions in Python. [DecisionCache](../src/recompyler/libraries/cache.py) separates cached decisions from live executable ownership.

Importing or compiling a function is not evidence that native code ran. Count active installed functions and native entries, then compare the complete program output with stock Python. The [library workloads](../bench/libs/workloads.py), [runner](../bench/libs/runner.py) and [worker](../bench/libs/worker.py) define the current shared harness. Use a separate held-out set and fresh processes for speed claims. Native providers and GPU paths remain subject to exact output and lifetime checks.

The [workload selector](../tools/default_installation.py) measures replayable training work under the shared timing lock. A candidate must be exercised, retain its exact source/body identity, and beat the Python control before deployment. Compilation overhead and entry costs count in whole-program results. A local kernel win does not establish a program win.

[Experimental numeric APIs](../src/recompyler/experimental.py) expose restricted arithmetic explicitly. They do not relax the strict default: int/float/complex results need exact type and value, including signed zero and relevant nonfinite behavior. Their documentation and tests remain with the implementation; old timing receipts live in the archive.

Delivery must keep compilation off the ordinary program path: use persisted native artifacts keyed by code and compiler digests, explicit ahead-of-time preparation, or background work that installs later. Profile self time first and compile only when expected savings repay compilation. Cold-cache and warm-cache whole-program results are separate; a decision-cache entry alone does not prove native artifacts were loaded or a program became faster.

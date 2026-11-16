# S92/S93 numeric provider result

Whole-program shared-set geomeans versus CPython JIT-off/on and PyPy: unmeasured.
Functions installed by default: 0. This provider is explicit and remains off.

`numeric_ops=None` is the single optional lowerer seam. `emit_binary(builder,
oparg, left, right, generic)` borrows object operands and returns an owned
object. It handles canonical ADD/SUBTRACT/MULTIPLY only. Exact signed-62 ints
use native SSA; overflow, bools, subclasses and other operands use the original
operation. The lowerer retains original-PC error, snapshot and retirement
handling. Provider/resources survive through ExecutionOwner without keeping
source functions or globals alive. No real frame slot contains a numeric tag.
Cross-operation retention and float support remain wave17's extension of this
same interface.

Crash recovery retained the original RED/GREEN evidence. Fresh S94 affected
checks: stock 53 passed/4 skipped; fork 102 passed. Existing bounded differential
receipts: seed 9202001, stock 62,610,000 and fork 60,909,240 cases, 0 mismatches.
Fresh CPython slice: 27 modules, 5,176 tests, 181 skips, SUCCESS. The warm fast
commit gate and one lowerer-owner review on merge are tracked separately in the
root ledger and REQUESTS. No independent-review acceptance is claimed here.

Two three-round fresh-process development cohorts ran under TIMING.lock with
foreign correctness workers visible. The second is the one disturbed repeat.
Outputs were exact ints, counted execution probes were separate, and timing
counters were disabled. These are three complete numeric workloads, not the
shared S94 benchmark set. Values below are paired candidate/baseline time ratios
from `s94-numeric-repeat.json`; less than 1 is faster.

| Workload | CPython off | CPython on | Fork generic | PyPy |
|---|---:|---:|---:|---:|
| Arithmetic loop | 1.986 | 2.301 | 0.868 | 114.013 |
| Modular recurrence | 1.549 | 1.858 | 0.837 | 24.118 |
| Complete squares generator sum | 2.233 | 2.052 | 1.024 | 31.299 |

The candidate fails the deployment gate. Its arithmetic improvement over generic
fork code does not close the gap to CPython; generator overhead remains. It is
an interface/semantic foundation for the shared region pass, not a default
speedup. No ten-pair acceptance run is justified by these losses.

Post-merge validation: accepted owner17 `165329a4` was consumed by local Git
merge after a shared frozen `*-red.py` experiment caused five corpus import
failures in the first fast gate. Its loader preserves source definitions without
running raw experiment setup. Providers were rebuilt separately for each exact
interpreter build. With workspace-local pytest temp paths, stock union checks
passed 144 tests (1 skip), and fork union checks passed 193 tests. Final merged
warm-gate evidence is recorded in the root ledger.

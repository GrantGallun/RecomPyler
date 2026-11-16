# Tagged integers in fork-native regions

S81 step5 candidate; requires a new shared-lowerer handover after S91.
The existing stackref tag3 encodes exception instruction indices. It is not
an object slot representation: ordinary AsPyObjectBorrow masks pointers and
cannot materialize tagged Python ints. Publishing numeric tags into the real
frame would therefore corrupt frame/locals/C-extension observers. No such
frame change is proposed.

Keep signed62 tagged integers only in native SSA, with real exact PyLong
inputs guarded at the original operation. On 64-bit builds, encode
((uint64_t)value << 2) | 3; use signed arithmetic after untagging. Before any
operation that can call Python, observer/pending check, native yield/return,
error or interpreter continuation, box every live numeric local/stack value
into the original real frame using the existing snapshot ownership rules.
Type/value are exact; numeric identity and observed refcount numbers are the
only exemptions. Non-int operands and overflow take the original operation
from the current PC with no effect replay. Bool and int subclasses retain
the canonical operation. Division/negative shifts are initially generic.

Concrete requested integration surface: optional numeric_ops=None on lower,
retained in ExecutionOwner.providers, called only at canonical binary int
ADD/SUBTRACT/MULTIPLY sites. It supplies a guarded LLVM fast value and joins
the existing generic operation on a miss. The canonical lowerer retains all
source PC, error-stack, reference retirement and observer boundaries. A later
region pass can retain tagged values across adjacent proved callback-free
ops; it must produce the same snapshot table as the existing deopt path.
Do not add a second frontend, interpreter or fake code flags.

Tests first: exact type/value at signed62 boundaries and arbitrary precision;
bools/subclasses/custom arithmetic; effect-before-overflow with exactly one
execution; finalizers/weakrefs at original stores; frame/locals/traceback
observers; throw/close and yield boundaries; pending callbacks; weak source
and executable-owner death. One bounded differential run, one owner review,
complete warm gate and CPython slice before acceptance. Speed must beat the
current fork-native and stock JIT-off/on complete workloads, with warm PyPy
and typed-demo bounds reported. Otherwise retain only the measured open rule.

Until handover, the shared lowerer changes remain limited to S91's exact
async flag. Fork-only specialization/guard-borrow experiments are independent
and continue first; no new downloads are needed.

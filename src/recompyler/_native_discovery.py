"""Cheap bytecode screening shared by native sessions and the run cache.

Keep imports of planners local to the routes that actually require them.
"""
from recompyler import _sources

FunctionType = type(lambda: None)
CodeType = type((lambda: None).__code__)

_STREAM_NAMES = frozenset(("sum", "any", "all", "map", "filter", "zip", "enumerate"))
_GENERATOR = 0x20
_SLICE_CONSUMERS = frozenset(("sum", "min", "max", "len", "any", "all", "tuple", "list", "zip", "append"))


def _slice_candidate(code, ops):
    # BINARY_SLICE and BUILD_SLICE in CPython 3.14.
    return ((not _SLICE_CONSUMERS.isdisjoint(code.co_names) or ops.count(70) > 1)
            and (1 in ops or 49 in ops or any(type(x) is slice for x in code.co_consts)))


def _indexed_candidate(code, ops=None):
    # CPython 3.14 STORE_SLICE / STORE_SUBSCR inside a FOR_ITER loop.
    if ops is None:
        ops = code.co_code[::2]
    if 70 in ops and (37 in ops or (38 in ops and "range" in code.co_names) or _slice_candidate(code, ops)):
        return True
    # Inlined list comprehensions have cleanup handlers instead of a closure.
    return bool((code.co_cellvars or code.co_freevars or code.co_exceptiontable) and
                ("tuple" in code.co_names or "sum" in code.co_names
                 or ("len" in code.co_names and "set" in code.co_names)))


def _short_traversal(bounds, low, high, limit):
    """Conservative range length over the observed first-argument interval."""
    if not bounds:
        return False
    start, stop, step = bounds
    if None in bounds and (type(low) is not int or type(high) is not int
                           or low.bit_length() > 63 or high.bit_length() > 63):
        return False
    if step is None:
        if low != high:
            return False
        step = low
    if step < 0:
        start, stop, step = stop, start, -step
    if start is None:
        start = low
    if stop is None:
        stop = high
    return step > 0 and stop - start <= (limit - 1) * step


def _observe_extent(obs, source):
    # The runtime records signed extrema only on successful returns.
    # The extra bytes stay local to this installation.
    obs.extend(bytes(16))
    obs[3] = source


def _short_sample(bounds, obs, hits, budget):
    if not hits or len(obs) != 24 or not obs[2]:
        return False
    low = int.from_bytes(obs[8:16], "little", signed=True)
    high = int.from_bytes(obs[16:24], "little", signed=True)
    # Even the longest possible traversal repeated on every completion
    # must stay below the budget.
    return _short_traversal(bounds, low, high, 1 + (budget - 1) // hits)


class _FunctionAnalysis:
    """Cheap code-only facts. The full decoder stays lazy for direct entries."""
    __slots__ = ("code", "ops", "candidate", "method_loop", "has_calls", "routes", "_plan")

    def __init__(self, code, pending=None):
        self.code = code
        # A live retry can revisit several region selectors before entry
        # lowering. Share only the same code's structural plan across them.
        plan = pending.pop(id(code), None) if pending else None
        self._plan = plan if plan is not None and plan.code_ref() is code else None
        ops = self.ops = self._plan.raw if self._plan is not None else code.co_code[::2]
        self.candidate = _may_have_stencil_loop(code, ops)
        self.method_loop = len(ops) <= 64 and 70 in ops and 80 in ops and 52 in ops
        self.has_calls = 52 in ops or 55 in ops or 4 in ops
        self.routes = None

    @staticmethod
    def range_sample(bounds, arg, budget, obs):
        """Share the initial test and per-installation buffer across both entry paths."""
        if len(obs) == 8 and _short_traversal(bounds, arg, arg, budget):
            _observe_extent(obs, 1)
            return _short_sample, bounds, obs

    def defer_range(self, arg, limit, pending):
        if self.code.co_names != ("range",):
            return False
        if self._plan is None:
            from ._instruction_stream import _RangePlan
            self._plan = _RangePlan(self.code, self.ops)
        if not self._plan.short_range(self.code, arg, limit):
            return False
        self._plan.remember(pending)
        return True

    def plan(self):
        # A pending first-call probe has a decode but no entry emitter.
        # Full plans already include the analysis for the live retry.
        if self._plan is None or not hasattr(self._plan, "entry"):
            from ._stencil_ops import _StencilPlan
            self._plan = _StencilPlan(self.code, self.ops, initial=self._plan)
        return self._plan

    def region_routes(self):
        if self.routes is None:
            self.routes = self._classify()
        return self.routes

    def _classify(self):
        code, ops = self.code, self.ops
        names = code.co_names
        simple = not (code.co_flags & 0x2ac or code.co_cellvars or code.co_freevars
                      or code.co_exceptiontable or len(ops) > 1024)
        leaf = (simple and 51 in ops and code.co_name in names and 44 in ops
                and 80 in ops and ops.count(35) > 1)
        stateful = (simple and "range" in names and 70 in ops and 80 in ops
                    and 52 in ops and 115 not in ops and 92 in ops)
        zipped = "zip" in names and 70 in ops and 119 in ops
        walk = 101 in ops and 75 in ops and 80 in ops and 52 in ops and 112 in ops
        projection = len(ops) <= 64 and 70 in ops and 44 in ops and (78 in ops or 102 in ops)
        split = 1 in ops and 44 in ops and "len" in names and code.co_name in names
        recurrence = 75 in ops and 44 in ops and "Decimal" in names
        # A scalar accumulation may call a helper on a row or window.
        # The native planner verifies the complete loop and live helper.
        # LOAD_SMALL_INT / STORE_FAST, one iteration and one call. This
        # screen must not enable unrelated gather plans in a setup loop.
        call_fold = (simple and ops[1:3] == bytes((94, 112)) and ops.count(70) == 1
                     and 44 in ops and ops.count(52) == 1)
        direct = self.method_loop or zipped or walk or projection or split or recurrence
        indexed = direct or _indexed_candidate(code, ops)
        reduction = indexed and (direct or "sum" in names or "set" in names
                                 or bool(code.co_exceptiontable) or _slice_candidate(code, ops))
        return leaf, stateful, reduction or call_fold, indexed


def _local_wrapper(code, ops):
    """A freshly bound local function needs Python. Its body may still lower."""
    if (code.co_names or code.co_exceptiontable or code.co_cellvars or code.co_freevars):
        return False
    # CPython 3.14 MAKE_FUNCTION then STORE_FAST or either fused store.
    # Immediate lambda calls and generator consumers have separate lowerings.
    make = ops.find(23)
    return 0 <= make < len(ops) - 1 and ops[make + 1] in (112, 113, 114)


def _direct_calls_only(code, remaining):
    """Can local CALL probes cover all global callees of this wrapper?"""
    if (remaining <= 0 or code.co_flags & 0x2ac or code.co_exceptiontable
            or code.co_cellvars or code.co_freevars or len(code.co_code) > 2048):
        return False
    raw = code.co_code
    ops = raw[::2]
    # CPython 3.14. Exclude loops, star/keyword calls, extended operands,
    # nested functions and global values passed as indirect callbacks.
    calls = ops.count(52)
    if not 0 < calls <= remaining or ops.count(92) != calls:
        return False
    for i, op in enumerate(ops):
        if op in (4, 23, 55, 69, 70, 75, 76, 80) or (op == 92 and not raw[2*i+1] & 1):
            return False
    return True


def _indexed_region(adapter, fn, facts=None):
    if facts is None or facts.code is not fn.__code__:
        facts = _FunctionAnalysis(fn.__code__)
    leaf, stateful, reduction, indexed = facts.region_routes()
    if leaf and hasattr(adapter, "install_numeric_leaf"):
        from recompyler._numeric_leaf import compile_leaf
        schedule = compile_leaf(fn, facts.plan())
        if schedule:
            return adapter.install_numeric_leaf(fn, *schedule)
    # Live bindings and argument shapes are never part of a cached route.
    if (stateful and hasattr(adapter, "install_listcomp_loops") and type(fn.__globals__) is dict
            and any(type(v) is type and v.__flags__ & (1 << 9) for v in fn.__globals__.values())):
        from recompyler._stateful import compile_stateful
        region = compile_stateful(fn, facts.plan())
        if region:
            return adapter.install_listcomp_loops(fn, (region,))
    if reduction and hasattr(adapter, "install_indexed_reduction"):
        handle = adapter.install_indexed_reduction(fn)
        if handle is not None:
            return handle
    if indexed and hasattr(adapter, "install_indexed_gather"):
        return adapter.install_indexed_gather(fn)


def _indexed_producers(fn, analyze=_FunctionAnalysis):
    # An installed consumer cannot monitor CALL without blocking native
    # entry. Inspect direct module-local generator bindings once instead.
    namespace = fn.__globals__
    if type(namespace) is not dict or any(type(name) is not str for name in namespace):
        return
    for name in fn.__code__.co_names[:32]:
        producer = namespace.get(name)
        if type(producer) is not FunctionType or producer is fn:
            continue
        code = producer.__code__
        if code.co_flags & _GENERATOR and code.co_filename == fn.__code__.co_filename:
            facts = analyze(code)
            if facts is not None and _indexed_candidate(code, facts.ops):
                yield producer, facts


def _may_scan_iterable(code, names, ops=None):
    """Multiple positional operands to min/max are scalar comparisons."""
    if not _STREAM_NAMES.isdisjoint(names):
        return True
    if "min" not in names and "max" not in names:
        return False
    raw = code.co_code
    if ops is None:
        ops = raw[::2]
    # CPython 3.14 CALL_KW and CALL_FUNCTION_EX can hide an iterable.
    # Keep ambiguous and indirect calls eligible for full analysis.
    if 55 in ops or 4 in ops or 52 not in ops:
        return True
    return any(raw[2*i + 1] <= 1 for i, op in enumerate(ops) if op == 52)


def _may_have_stencil_loop(code, ops=None):
    if ops is None:
        ops = code.co_code[::2]
    if (code.co_flags & 0x2AC or code.co_kwonlyargcount or code.co_freevars
            or code.co_argcount > 16 or code.co_exceptiontable):
        # The range backend starts on a backedge with bound locals. Its
        # prologue and epilogue stay in Python, so the whole-call ABI and
        # exception table cannot rule it out. 3.14 FOR_ITER and BINARY_OP.
        reduction = (70 in ops and 44 in ops and "range" in code.co_names
                     and not code.co_flags & 0x2a0)
        return reduction or 78 in ops or _indexed_candidate(code, ops)
    # Project a tuple argument or a locally constructed numeric table.
    # The decoded analysis verifies the table's actual uses and escapes.
    if 44 in ops and (119 in ops or ((46 in ops or 51 in ops) and 112 in ops
                                   and b"\x2c\x1a" in code.co_code)):  # BINARY_OP NB_SUBSCR
        return True
    if 70 in ops or 75 in ops or 76 in ops:
        # A range driver that writes a global object's fields inside its
        # only loop cannot be a whole stencil. Keep observing its callees
        # without loading the numeric planner for a setup-only body.
        if (110 in ops and 44 not in ops and 78 not in ops and 101 not in ops
                and ops.count(70) == 1 and ops.count(75) == 1 and "range" in code.co_names
                and not _indexed_candidate(code, ops)):
            body = ops[ops.index(70):ops.index(75)]
            # LOAD_GLOBAL (four cache words), STORE_ATTR. A call on a
            # local can still be a stateful or field transfer region.
            if (bytes((92, 0, 0, 0, 0, 110)) in body and bytes((84, 80)) not in body
                    and bytes((86, 80)) not in body):
                return False
        return True
    for c in code.co_consts:
        if type(c) is CodeType:
            return True
    return (bool(code.co_name) and code.co_name in code.co_names
            or _may_scan_iterable(code, code.co_names, ops))

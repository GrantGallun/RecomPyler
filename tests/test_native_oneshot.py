"""Cold installation decisions must stay independent of program identity."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler._native_discovery import _direct_calls_only, _FunctionAnalysis
from recompyler.engine import NativeEngine


@pytest.mark.parametrize("fn,scan", [
    (lambda a, b: max(a, b), False),
    (lambda a, b: min(a + 1, b, 9), False),
    (lambda a, b: max(1, min(a, b)), False),
    (lambda values: min(values), True),
    (lambda values: max(values, default=2), True),
    (lambda values: min(*values), True),
    (lambda values: max(1, min(values)), True),
    (lambda values: sum(values, 1), True),
])
def test_stream_screen_agrees_with_decoded_analysis(fn, scan):
    code = fn.__code__
    assert _FunctionAnalysis(code).candidate is scan
    assert st._BodyAnalysis(code, *st._expand_bytecode(code)).loop is scan


def test_selected_objects_are_not_reboxed_on_return():
    def copied(a, b):
        value = min(a, b)
        return value

    def through_loop(a, b):
        result = a
        for i in range(3):
            result = max(result, b)
        return result

    def arithmetic(a, b):
        return max(a, b) + 1

    for kind in (st.ST_ARG_I64, st.ST_ARG_F64):
        for fn in (lambda a, b: max(a, b), copied, through_loop, lambda a, b: (a, min(a, b))):
            assert st.compile_stencil(fn, arg_kinds=(kind, kind)) is None
    assert st.compile_stencil(arithmetic, arg_kinds=(st.ST_ARG_I64,) * 2)


@pytest.mark.parametrize("expr,arg,short", [
    ("range(n)", 15, True), ("range(n)", 16, False),
    ("range(n)", -7, True), ("range(4, n, 3)", 49, True),
    ("range(4, n, 3)", 50, False), ("range(n, -1, -2)", 29, True),
    ("range(n, -1, -2)", 30, False), ("range(n, 3, 0)", 1, False),
    ("range(n * n)", 2, False), ("range(1, n)", True, False),
    ("range(n)", 1 << 100, False), ("range(len(n))", [1], False),
])
def test_decide_only_direct_small_ranges(expr, arg, short):
    ns = {}
    exec(f"def apply(n): return [i + 1 for i in {expr} if i % 2]", ns)
    code = ns["apply"].__code__
    assert _FunctionAnalysis(code).plan().short_range(code, arg, 16) is short


@pytest.mark.parametrize("expr,arg,long", [
    ("range(n)", 1023, False), ("range(n)", 1024, True),
    ("range(n, -1, -2)", 2045, False), ("range(n, -1, -2)", 2046, True),
    ("range(0, 2048, n)", 0, False), ("range(0, 2048, n)", 2, True),
    ("range(n * n)", 1024, False), ("range(n)", 1 << 90, False),
    ("range(n, 0, 0)", 1025, False), ("range(n)", True, False),
    ("range(n)", object(), False), ("range(0, n, -1)", 2000, False),
])
def test_long_range_requires_a_known_traversal(expr, arg, long):
    ns = {}
    exec(f"def run(n):\n    z=0\n    for i in {expr}: z+=i*i\n    return z", ns)
    fn = ns["run"]
    plan = _FunctionAnalysis(fn.__code__).plan()
    assert plan.long_range(fn, arg, 1024) is long
    ns["range"] = range
    assert not plan.long_range(fn, arg, 1024)


@pytest.mark.parametrize("expr,accepted", [("(z*3+i)%257", True), ("z + str(i)", False)])
def test_lowering_releases_nested_function(expr, accepted):
    import gc
    from weakref import ref

    ns = {}
    exec(f"""def factory():
    def work(n):
        z = 0
        for i in range(n):
            z = {expr}
        return z
    return work
""", ns)
    enabled = gc.isenabled()
    gc.disable()
    try:
        fn = ns["factory"]()
        weak = ref(fn)
        result = st.compile_stencil_with_feedback(fn, arg0=72, require_loop=True)
        assert (result is not None) is accepted
        del fn
        assert weak() is None
    finally:
        if enabled:
            gc.enable()


@pytest.mark.parametrize("expression", [
    "step(i) + peer(i) + step(i + 0.25) + peer(i + 1)",
    "step(i) if i % 2 else step(i + 1)",
    "sum(map(step, range(i))) + sum(map(step, range(i)))",
    "step(i) + step(i) + str(i)",
])
def test_helper_decode_is_local_to_lowering(monkeypatch, expression):
    from recompyler import _stencil_analysis as analysis

    ns = {}
    exec("def step(x): return x * 3 + 1\n"
         "def peer(x): return x - 9\n"
         "def work(n):\n"
         "    s = 0\n"
         "    for i in range(n): s += " + expression + "\n"
         "    return s", ns)
    original = analysis._expand_bytecode
    calls = []

    def counted(code, **kwargs):
        calls.append(code)
        return original(code, **kwargs)

    monkeypatch.setattr(analysis, "_expand_bytecode", counted)
    plan = st._StencilPlan(ns["work"].__code__)
    for factor in (3, 7):
        exec(f"def step(x): return x * {factor} + 1", ns)
        if factor == 7 and "peer" in expression:
            # Equal code objects still have separate feedback identities.
            ns["peer"].__code__ = ns["step"].__code__.replace()
        calls.clear()
        result = st.compile_stencil_with_feedback(
            ns["work"], arg0=32, require_loop=True, _plan=plan)
        assert (result is None) == ("str(" in expression)
        expected = [ns["step"].__code__]
        if "peer" in expression:
            expected.append(ns["peer"].__code__)
        assert list(map(id, calls)) == list(map(id, expected))


@pytest.mark.parametrize("arguments", [
    "i", "i, 2", "i, 3, 5", "i, z=4", "i, z=6, y=3", "i, y=0.5",
    "", "x=i", "i, x=3", "i, 4, y=6", "i, unknown=1", "i, 2, 3, 4",
])
def test_call_binding_matches_python(arguments):
    adapter = pytest.importorskip("_recompyler_adapter").adapter

    ns = {}
    exec("def step(x, /, y=7, z=2): return x * y - z\n"
         "def work(n):\n"
         "    s = 0\n"
         "    for i in range(n): s += step(" + arguments + ")\n"
         "    return s", ns)
    fn = ns["work"]
    result = st.compile_stencil_with_feedback(fn, arg0=17, require_loop=True)
    try:
        expected = fn(17)
    except TypeError:
        assert result is None
        return
    assert result is not None
    handle = adapter.install_stencil(fn, *result[0])
    try:
        assert fn(17) == expected
        assert handle.owner.hits == 1
    finally:
        handle.close()


@pytest.mark.parametrize("arguments, valid", [
    ("i, 3", True), ("i, y=3", True), ("x=i, y=3", False),
    ("i, x=3", False), ("i", False), ("i, z=3", False),
])
def test_direct_call_binding(arguments, valid):
    ns = {}
    exec("def work(i): return step(" + arguments + ")", ns)
    direct = {"step": (("x", "y"), 1, (st.T_I64, st.T_I64), st.T_I64)}
    spec = st.compile_linkable_stencil(ns["work"], (st.ST_ARG_I64,), direct)
    assert (spec is not None) == valid


@pytest.mark.parametrize("constructor", [False, True])
def test_default_tuple_subclass_executes_no_planner_hooks(constructor):
    adapter = pytest.importorskip("_recompyler_adapter").adapter
    seen = []

    class Defaults(tuple):
        def __len__(self):
            seen.append("length")
            return super().__len__()

        def __getitem__(self, key):
            seen.append("index")
            return 999

        def __iter__(self):
            seen.append("iter")
            return super().__iter__()

        def __reversed__(self):
            seen.append("reversed")
            return iter((999,))

    ns = {}
    exec("def step(x, y): return x + y\n"
         "def work(n):\n"
         "    s = 0\n"
         "    for i in range(n): s += step(i)\n"
         "    return s", ns)
    if constructor:
        exec("class Box:\n"
             "    def __init__(self, x, y): self.value = x + y\n"
             "def work(n):\n"
             "    s = 0\n"
             "    for i in range(n): s += Box(i).value\n"
             "    return s", ns)
        ns["Box"].__init__.__defaults__ = Defaults((3,))
    else:
        ns["step"].__defaults__ = Defaults((3,))
    assert ns["work"](4) == 18
    result = st.compile_stencil_with_feedback(ns["work"], arg0=4, require_loop=True)
    assert seen == []
    assert result is not None
    handle = adapter.install_stencil(ns["work"], *result[0])
    try:
        assert ns["work"](4) == 18
        assert handle.owner.hits == 1
        target = ns["Box"].__init__ if constructor else ns["step"]
        target.__defaults__ = Defaults((7,))
        assert ns["work"](4) == 34
        assert handle.owner.hits == 1
        assert seen == []
    finally:
        handle.close()


@pytest.mark.parametrize("path", ["cache", "profile", "batch"])
@pytest.mark.parametrize("container", ["tuple", "dict"])
@pytest.mark.parametrize("populated", [False, True])
def test_default_presence_uses_storage(monkeypatch, path, container, populated):
    from recompyler import _stencil_cache, _stencil_batch
    from recompyler.ir.typed_cache import _TrainingProfiles

    seen = []

    class Hooks:
        def __bool__(self):
            seen.append("bool")
            return not populated

        def __len__(self):
            seen.append("len")
            return int(not populated)

    class Positional(Hooks, tuple):
        pass

    class Keyword(Hooks, dict):
        pass

    ns = {"__name__": "test_defaults"}
    exec("def step(x): return x + 1\ndef work(x): return step(x)", ns)
    fn, helper = ns["work"], ns["step"]
    if container == "tuple":
        helper.__defaults__ = Positional((42,) if populated else ())
    else:
        helper.__kwdefaults__ = Keyword({"x": 42} if populated else {})
    if path == "cache":
        adapter = pytest.importorskip("_recompyler_adapter").adapter
        try:
            _stencil_cache._identity(adapter, fn, helper)
            accepted = True
        except ValueError:
            accepted = False
        # Portable numeric positional defaults are part of the identity.
        expected = container == "tuple" or not populated
    elif path == "profile":
        profiles = _TrainingProfiles({id(fn.__code__): {}, id(helper.__code__): {}})
        try:
            accepted = len(profiles.describe(fn, fn.__code__)) == 2
        except ValueError:
            accepted = False
        expected = not populated
    else:
        monkeypatch.setattr(st, "_supports_reordering", lambda: True)
        ops = st._expand_bytecode(helper.__code__)[0]
        accepted = _stencil_batch.can_share_update(
            fn, helper, ops, [(st.T_I64, 0)], [st.ST_ARG_I64])
        expected = not populated
    assert seen == []
    assert accepted is expected


@pytest.mark.parametrize("constructor", [False, True])
def test_stored_defaults_revalidate_recipes(constructor):
    from recompyler import _stencil_cache as cache
    adapter = pytest.importorskip("_recompyler_adapter").adapter

    class Defaults(tuple):
        def fail(self, *args):
            pytest.fail("user code during default validation")

        __bool__ = __len__ = __iter__ = __getitem__ = __reversed__ = fail
        __eq__ = __hash__ = __reduce__ = fail

    ns = {}
    expression = "Box(i).value" if constructor else "step(i)"
    exec("class Box:\n"
         "    def __init__(self, x, y): self.value = y\n"
         "def step(x, y): return x + y\n"
         "def work(n):\n"
         "    s = 0\n"
         "    for i in range(n): s += " + expression + "\n"
         "    return s", ns)
    fn = ns["work"]
    target = ns["Box"].__init__ if constructor else ns["step"]
    target.__defaults__ = Defaults((0.0,))
    spec = st.compile_stencil(fn, arg0=17, require_loop=True)
    assert spec is not None
    packed = cache._pack(adapter, fn, spec)
    for value, valid in ((0.0, True), (-0.0, False), (0, False), (False, False), (2.5, False)):
        target.__defaults__ = Defaults((value,))
        restored = cache._restore_spec(adapter, fn, packed)
        assert (restored is not None) == valid
    target.__defaults__ = Defaults(([],))
    with pytest.raises(ValueError):
        cache._identity(adapter, fn, target)


@pytest.mark.parametrize("interrupt", [False, True])
def test_sibling_lowering_releases_finished_bodies(interrupt):
    import gc
    from weakref import ref

    class Interrupted(Exception):
        pass

    ns = {}
    exec("""def step(i):
    return i * 3 + 1
def factory():
    def work(n):
        z = 0
        for i in range(n):
            z += step(i) + step(i) + step(i)
        return z
    return work
""", ns)
    seen, previous = [], []
    fn = ns["factory"]()
    weak = ref(fn)

    def monitor(frame, event, arg):
        if event != "return" or frame.f_code.co_name != "compile_body" or frame.f_globals is not vars(st):
            return
        local = frame.f_locals
        if not local["depth"]:
            return
        previous.append(sum(item() is not None for item in seen))
        seen.append(ref(local["emit"]))
        if interrupt and len(seen) == 2:
            raise Interrupted

    enabled = gc.isenabled()
    old_profile = sys.getprofile()
    gc.disable()
    try:
        sys.setprofile(monitor)
        try:
            result = st.compile_stencil_with_feedback(fn, arg0=64, require_loop=True)
            assert result is not None and not interrupt
        except Interrupted:
            assert interrupt
        finally:
            sys.setprofile(old_profile)
        del fn
        assert weak() is None and all(item() is None for item in seen)
        assert previous == ([0, 0] if interrupt else [0, 0, 0])
    finally:
        if enabled:
            gc.enable()


@pytest.mark.parametrize("args", [(2048, 3072, 1024), (3, 2048, 4096, 32), (72, 2048, 4096)])
def test_nested_loop_region_survives_recreation(tmp_path, portable, args):
    script = tmp_path / "factory.py"
    script.write_text("""import sys
def dispatch(n):
    def work(k):
        z = 0
        for i in range(k):
            z = (z*3 + i) % 257
        return z
    return work(n)
for v in sys.argv[1:]:
    print(dispatch(int(v)))
""")
    log = _checked_launch(portable, script, *args)
    assert b"work[region]" in log and b"hits=3" in log, log


def test_defer_compiler_imports_until_hook_restored(tmp_path, monkeypatch):
    import atexit
    import builtins
    from recompyler import _run_training as training

    adapter = pytest.importorskip("_recompyler_adapter").adapter
    if not hasattr(adapter, "runtime_stats") or all(sys.monitoring.get_tool(i) for i in (3, 4)):
        pytest.skip("requires a free monitoring slot and stencils")
    script = tmp_path / "hook.py"
    script.write_text("""def term(i, y=3): return i+y
def work(n):
    s = 0
    for i in range(n): s += term(i)
    return s
def watch(name, *args, **kwargs):
    seen.append(name)
    return saved(name, *args, **kwargs)
builtins.__import__ = watch
try:
    for j in range(3):
        if j == 1: builtins.__import__ = saved
        values.append(work(128))
finally:
    builtins.__import__ = saved
""")
    code = compile(script.read_text(), str(script), "exec")
    pending, seen, values = [], [], []
    monkeypatch.setattr(atexit, "register", pending.append)
    before = adapter.runtime_stats()["completions"]
    training.arm_training(adapter, str(script), (), str(tmp_path), training.file_stamp(str(script)),
                          cache_dir=None, jit_mode="auto", policy="auto", use_recipes=False,
                          tier0_only=True, retrain=set(), show_stats=False, array_hits=None, t_start_ns=0,
                          background=False)
    try:
        exec(code, dict(__name__="__main__", builtins=builtins, saved=builtins.__import__,
                        seen=seen, values=values))
    finally:
        pending.pop()()
    assert values == [8512] * 3
    assert seen == []
    assert adapter.runtime_stats()["completions"] - before == 2


@pytest.mark.parametrize("first", [72, 1500])
def test_nested_region_trains_only_observed_latch(first, tmp_path, monkeypatch):
    import _thread
    import atexit
    import opcode
    from recompyler import _run_training as training

    adapter = pytest.importorskip("_recompyler_adapter").adapter
    if not hasattr(adapter, "install_listcomp_loops") or all(sys.monitoring.get_tool(i) for i in (3, 4)):
        pytest.skip("requires native regions and a free monitoring slot")
    script = tmp_path / "local.py"
    script.write_text("""def dispatch(n):
    def inner(k):
        z = 0
        for i in range(k):
            z = (z * 3 + i) % 257
        return z
    return inner(n)
out = dispatch(first), dispatch(2048), dispatch(3200)
""")
    code = compile(script.read_text(), str(script), "exec")
    expected = dict(first=first)
    exec(code, expected)
    pending, sites = [], []

    def collect(counts, limit, *args, **kwargs):
        for weak, loc in counts.values():
            fn_code = weak()
            if fn_code is not None and fn_code.co_name == "inner":
                sites.extend((event, fn_code.co_code[pc] if pc is not None else None)
                             for (event, pc), n in loc.items() if n >= limit)
        return {}

    monkeypatch.setattr(atexit, "register", pending.append)
    monkeypatch.setattr(_thread, "start_new_thread", lambda *args: 0)
    monkeypatch.setattr(training, "_snapshot", collect)
    monkeypatch.setattr(training, "_build_in_progress", lambda path: False)
    ns = dict(first=first)
    training.arm_training(adapter, str(script), (), str(tmp_path), training.file_stamp(str(script)),
                          cache_dir=None, jit_mode="auto", policy="auto", use_recipes=False,
                          tier0_only=False, retrain=set(), show_stats=False, array_hits=None, t_start_ns=0)
    try:
        exec(code, ns)
    finally:
        pending.pop()()
    assert ns["out"] == expected["out"]
    assert sites == [(4, opcode.opmap["JUMP_BACKWARD"])]


def test_do_not_convert_unknown_values_or_assume_an_unchanged_bound():
    class Bound:
        def __index__(self):
            pytest.fail("admission invoked user code")

    def read(n):
        return [v - 1 for v in range(n)]

    def nested(n):
        return [i + j for i in range(n) for j in range(30)]

    def rebound(n):
        n = 90
        return [i + 2 for i in range(n)]

    for fn, value in ((read, Bound()), (nested, 3), (rebound, 1)):
        code = fn.__code__
        assert not _FunctionAnalysis(code).plan().short_range(code, value, 16)


@pytest.mark.parametrize("expr,lo,hi,hits,short", [
    ("range(n)", -1, 511, 2, True),
    ("range(n)", 1, 512, 2, False),
    ("range(10, n, 3)", 2, 1543, 2, True),
    ("range(10, n, 3)", 2, 1544, 2, False),
    ("range(n, 4, 2)", -1018, 1, 2, True),
    ("range(n, 4, 2)", -1020, 1, 2, False),
    ("range(0, n, -1)", -1024, 1, 1, False),
    ("range(0, 40, n)", 1, 2, 2, False),
])
def test_training_uses_worst_observed_bound_and_completed_calls(expr, lo, hi, hits, short):
    ns = {}
    exec(f"def apply(n): return [i + 1 for i in {expr}]", ns)
    code = ns["apply"].__code__
    plan = _FunctionAnalysis(code).plan()
    check, bounds, obs = plan.training_sample(code, 1, 1024, bytearray(8))
    assert not check(bounds, obs, hits, 1024)
    obs[2] = 1
    obs[8:16] = lo.to_bytes(8, "little", signed=True)
    obs[16:] = hi.to_bytes(8, "little", signed=True)
    assert not check(bounds, obs, 0, 1024)
    assert check(bounds, obs, hits, 1024) is short


@pytest.mark.parametrize("expr,n,short", [
    ("range(n)", 4, True),
    ("range(2, n, 3)", 51, False),
    ("range(n, -2, -2)", 16, True),
    ("range(n + 2)", 2, False),
    ("range(n)", 16, False),
])
def test_initial_range_check_shares_decode_with_lowering(expr, n, short, monkeypatch):
    ns = {}
    exec(f"def apply(n): return [i * 2 for i in {expr}]", ns)
    code = ns["apply"].__code__
    pending = {}
    facts = _FunctionAnalysis(code)
    with monkeypatch.context() as patch:
        patch.setattr(_FunctionAnalysis, "plan", lambda self: pytest.fail("premature lowering"))
        assert facts.defer_range(n, 16, pending) is short
    assert bool(pending) == short
    before = facts._plan
    assert before.decoded is not None
    if short:
        facts = _FunctionAnalysis(code, pending)
    plan = facts.plan()
    assert not pending and facts.plan() is plan
    assert plan.decode(code) is before.decoded
    assert plan.short_range(code, n, 16) is short
    assert plan.short_range(code, 10000, 16) is False


def test_initial_range_check_rejects_stale_identity():
    def work(n):
        for i in range(n):
            pass

    code = work.__code__
    other = code.replace()
    pending = {}
    assert _FunctionAnalysis(code).defer_range(4, 16, pending)
    probe = pending.pop(id(code))
    pending[id(other)] = probe
    assert _FunctionAnalysis(other, pending).plan().decoded is None
    assert not pending


def test_binding_uses_loaded_helpers_during_monitored_calls(monkeypatch):
    import builtins
    from recompyler import _stencil_cache as cache
    adapter = pytest.importorskip("_recompyler_adapter").adapter
    ns = {}
    exec("def term(x, y=3): return x+y\n"
         "def work(n):\n"
         "    s = 0\n"
         "    for i in range(n): s += term(i) + term(i, y=5)\n"
         "    return s", ns)
    fn = ns["work"]
    ns["term"].__kwdefaults__ = {}
    seen = []
    original = builtins.__import__

    def watch(name, *args, **kwargs):
        if name.endswith(("_native_arguments", "_instruction_stream")):
            seen.append(name)
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", watch)
        spec = st.compile_stencil(fn, arg0=128, require_loop=True)
        assert spec is not None
        packed = cache._pack(adapter, fn, spec)
        assert cache._restore_spec(adapter, fn, packed) is not None
    assert seen == []


def test_full_plan_retry_does_not_repeat_import(monkeypatch):
    import builtins

    def total(n):
        for i in range(n):
            pass

    pending = {}
    code = total.__code__
    plan = _FunctionAnalysis(code).plan()
    plan.decode(code)
    plan.remember(pending)
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name.endswith("_stencil_ops"):
            raise AssertionError("existing plan repeated an import")
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", guarded)
        assert _FunctionAnalysis(code, pending).plan() is plan


def test_local_binding_before_planner():
    from recompyler._native_discovery import _local_wrapper

    def dispatch(n):
        def inner(size):
            total = 0
            for i in range(size):
                total += i * i
            return total
        return inner(n) if n else 0

    facts = _FunctionAnalysis(dispatch.__code__)
    assert facts.candidate and facts.has_calls
    assert _local_wrapper(facts.code, facts.ops)
    assert facts._plan is None
    plan = facts.plan()
    assert plan.wrapper_only(dispatch, 9) and plan.decoded is None


def test_local_binding_exclusions():
    from recompyler._native_discovery import _local_wrapper

    def closure(n):
        def inner():
            return n
        return inner()

    def guarded(n):
        try:
            def inner(x):
                return x + 1
            return inner(n)
        finally:
            n = 0

    def named(n):
        def inner(x):
            return x + 1
        return inner(abs(n))

    for fn in (closure, guarded, named, lambda n: (lambda x: x + 1)(n)):
        facts = _FunctionAnalysis(fn.__code__)
        assert not _local_wrapper(facts.code, facts.ops)
        assert not facts.plan().wrapper_only(fn, 8)


def test_local_binding_keeps_live_callee_discovery(tmp_path, portable):
    script = tmp_path / "nested.py"
    script.write_text("""import sys
def dispatch(n):
    def inner(size):
        total = 0
        for i in range(size):
            total = (total + i * 3) % 257
        return total
    def never(size):
        return [i + 1 for i in range(size)]
    return inner(n) if n else never(n)
for arg in sys.argv[1:]:
    print(dispatch(int(arg)))
""")
    first = _checked_launch(portable, script, 72)
    assert b"inner" in first and b"hits=1" in first and b"never" not in first, first
    assert b"training_deferred=1" in first, first
    tiny = _checked_launch(portable, script, 72, 3)
    assert b"stencil_reused=1" in tiny and b"training_deferred=1" in tiny, tiny
    later = _checked_launch(portable, script, 72, 96)
    assert b"stencil_reused=1" in later and b"training_deferred" not in later, later
    _await_pack(tmp_path)


def test_wrapper_probe_requires_direct_calls_and_remaining_capacity():
    def select(x):
        return abs(x) if x else int(x)

    def unpack(args):
        return max(*args)

    def indirect(xs):
        return list(map(int, xs))

    assert _direct_calls_only(select.__code__, 2)
    assert not _direct_calls_only(select.__code__, 1)
    for fn in (unpack, indirect):
        assert not _direct_calls_only(fn.__code__, 64)


def test_range_bounds_skip_impossible_lowerings_without_losing_column_variants(monkeypatch):
    def total(xs, n):
        result = 0.0
        for i in range(n):
            result += xs[i] * 1.25
        return result

    plan = _FunctionAnalysis(total.__code__).plan()
    spec, *_ = st.compile_stencil_with_feedback(total, require_loop=True, _plan=plan)
    attempted = []
    lower = st._compile_stencil_auto

    def trace(*args, **kwargs):
        attempted.append(kwargs["arg_kinds"])
        return lower(*args, **kwargs)

    monkeypatch.setattr(st, "_compile_stencil_auto", trace)
    layouts = st._numeric_layouts(total, spec, st._numeric_signature(spec), plan)
    assert attempted and all(k[1] == st.ST_ARG_I64 for k in attempted)
    assert {st.ST_ARG_I64_SEQ_RO, st.ST_ARG_F64_SEQ_RO} <= {s[0][0][1] for s in layouts}


def test_rebound_or_shadowed_bounds_do_not_constrain_layouts():
    def modified(n):
        n = 6
        return [x * x for x in range(n)]

    def plain(n):
        return [x * x for x in range(n)]

    kinds = (st.ST_ARG_I64,)
    for fn in (modified, type(plain)(plain.__code__, {"range": lambda x: ()})):
        code = fn.__code__
        body = st._BodyAnalysis(code, *st._expand_bytecode(code))
        assert list(st._numeric_signatures(kinds, fn, body)) == list(st._numeric_signatures(kinds))


@pytest.fixture
def portable(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_CACHE=str(tmp_path / "cache"), RECOMPYLER_STATS="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"), PYTHONNOUSERSITE="1", PYTHON_JIT="0")
    return Path(launcher).resolve(), env


@pytest.fixture
def child(tmp_path, portable):
    launcher, env = portable
    with NativeEngine(launcher, env=env) as engine:
        def run(body, *args):
            path = tmp_path / "app.py"
            path.write_text("import sys, json\n" + body)
            result = engine.run(path, list(args), timeout=20)
            assert result.route == "child" and result.returncode == 0, result.stderr
            assert result.stdout == subprocess.check_output([sys.executable, "-I", "-B", path, *args])
            return result.stderr
        yield run


@pytest.mark.parametrize("wrapper", [False, True])
def test_ordinary_launch_waits_for_useful_work(tmp_path, portable, wrapper):
    launcher, env = portable
    path = tmp_path / "app.py"
    entry = "choose" if wrapper else "transform"
    path.write_text(f"""import sys
def transform(n):
    return [i * 5 for i in range(n) if i % 2]
def unused(n):
    return [i - 1 for i in range(n)]
def choose(n):
    return transform(n) if n else unused(n)
for value in sys.argv[1:]:
    print({entry}(int(value)))
""")

    def launch(*args):
        result = subprocess.run([launcher, path, *args], env=env, cwd=tmp_path,
                                capture_output=True, timeout=20)
        assert result.returncode == 0, result.stderr
        assert result.stdout == subprocess.check_output([sys.executable, "-I", "-B", path, *args])
        assert b"unused" not in result.stderr
        return result.stderr

    first = launch("7")
    assert b"stencils=" not in first and not list(tmp_path.rglob("*.rps")), first
    second = launch("3", "500", "7")
    assert b"transform" in second and b"hits=2" in second, second
    warm = launch("3")
    assert b"hits=1" in warm and (b"stencil_reused=1" in warm or b"layout_hits=1" in warm), warm


def test_short_cold_call_defers_until_reuse_and_keeps_cached_entry(child, tmp_path):
    source = """def transform(n):
    return [x * 3 for x in range(n) if x % 2]
for arg in sys.argv[1:]:
    print(json.dumps(transform(int(arg))))
"""
    first = child(source, "7")
    assert b"stencils=" not in first and not list(tmp_path.rglob("*.rps")), first
    second = child(source, "4", "400", "1")
    assert b"transform" in second and b"hits=2" in second, second
    warm = child(source, "4")
    assert b"stencil_reused=1" in warm and b"hits=1" in warm, warm


def _checked_launch(portable, script, *values):
    launcher, env = portable
    args = [script, *map(str, values)]
    result = subprocess.run([launcher, *args], env=env, cwd=script.parent,
                            capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout == subprocess.check_output([sys.executable, "-I", "-B", *args])
    return result.stderr


def _await_pack(tmp_path):
    from time import monotonic, sleep

    deadline = monotonic() + 15
    while not list(tmp_path.rglob("ready")):
        assert monotonic() < deadline, "trainer did not publish a pack"
        sleep(0.05)


@pytest.mark.parametrize("expr", ["min(a, b)", "max(a, b)", "max(1, min(a, b))"])
def test_scalar_selection_keeps_object_identity(tmp_path, portable, child, expr):
    model = f"""def pick(a, b):
    return {expr}

def call(a, b):
    return pick(a, b)
"""
    (tmp_path / "model.py").write_text(model)
    script = tmp_path / "app.py"
    # Isolated stock Python does not add the script directory.
    body = f"""import sys
sys.path.insert(0, {str(tmp_path)!r})
import model
a, b = int('58888'), int('58888')
if 'right' in sys.argv:
    b += 1
if 'alias' in sys.argv:
    b = a
if 'float' in sys.argv:
    a, b = float('1122.125'), float('1122.125')
if 'shadow' in sys.argv:
    model.min = model.max = lambda a, b: b
mask = 0
for i in range(64):
    v = model.call(a, b)
    mask += (v is a) + 2 * (v is b)
print(mask, v)
"""
    script.write_text(body)
    _checked_launch(portable, script)
    _await_pack(tmp_path)
    for arg in ("tie", "alias", "right", "float", "shadow"):
        _checked_launch(portable, script, arg)
    child(body, "tie")
    child(body, "shadow")


@pytest.mark.parametrize("expression", ["max(a, b)", "min(b, a)", "max(a, min(other, b))"])
def test_compared_selection_operand_stays_boxed(tmp_path, portable, expression):
    script = tmp_path / "branch.py"
    script.write_text(f"""import sys
def pick(a, b):
    other = b
    c = a
    if b > 0:
        c = {expression}
    return c
a, b = int('91234'), int('91234')
if 'right' in sys.argv:
    b += 1
if 'shadow' in sys.argv:
    max = lambda u, v: v
if 'negative' in sys.argv:
    b = -b
mask = 0
for i in range(70):
    v = pick(a, b)
    mask += (v is a) + 2 * (v is b)
print(mask)
""")
    _checked_launch(portable, script)
    _await_pack(tmp_path)
    for arg in ("right", "shadow", "negative", "tie"):
        _checked_launch(portable, script, arg)


@pytest.mark.parametrize("expr,small,large", [
    ("range(n)", 90, 2500),
    ("range(n, -4, -3)", 950, 6000),
    ("range(n, 5, 2)", -70, -4000),
])
def test_exit_training_respects_later_range_inputs(tmp_path, portable, expr, small, large):
    script = tmp_path / "energy.py"
    script.write_text(f"""import sys
def energy(n):
    s = 0
    for i in {expr}:
        s += i * i + 11
    return s
for value in sys.argv[1:]:
    print(energy(int(value)))
""")

    first = _checked_launch(portable, script, small, small + 1)
    assert b"hits=2" in first and b"training_deferred=1" in first, first
    assert list(tmp_path.rglob("*.rps"))
    assert not list(tmp_path.rglob("ready"))
    again = _checked_launch(portable, script, small, small + 1)
    assert b"stencil_reused=1" in again and b"hits=2" in again, again
    assert b"training_deferred=1" in again and not list(tmp_path.rglob("ready")), again
    later = _checked_launch(portable, script, small, large, small)
    assert b"stencil_reused=1" in later, later
    assert b"hits=3" in later and b"training_deferred" not in later, later
    _await_pack(tmp_path)
    warm = _checked_launch(portable, script, large)
    assert b"mode=warm-cache" in warm and b"hits=1" in warm, warm


@pytest.mark.parametrize("later", [(8, 8), (8, 4), (4,)])
def test_single_miss_leaves_training_open(tmp_path, portable, later):
    script = tmp_path / "collect.py"
    script.write_text("""import sys
def collect(xs, n):
    total = 0
    for i in range(n):
        total += xs[i]
    return total
values = [2, 6, 10, 21]
for arg in sys.argv[1:]:
    try:
        print(collect(values, int(arg)))
    except IndexError:
        print("caught")
""")
    first = _checked_launch(portable, script, 8)
    assert b"stencils=1(collect)" in first and b"training_deferred=1" in first, first
    assert not list(tmp_path.rglob("use-tier0"))
    assert not list(tmp_path.rglob("ready"))
    again = _checked_launch(portable, script, *later)
    assert b"mode=cold" in again and b"training_deferred" not in again, again
    if 4 in later:
        assert b"hits=1" in again, again
    _await_pack(tmp_path)
    warm = _checked_launch(portable, script, 4, 8)
    assert b"hits=1" in warm, warm


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_training_keeps_both_entries_for_later_inputs(tmp_path, portable, reverse):
    path = tmp_path / "mixed.py"
    path.write_text("""import sys
def squares(n):
    s = 0
    for i in range(n):
        s += i * i
    return s
def triangle(n):
    s = 0
    for i in range(n):
        s += i + 11
    return s
print(squares(int(sys.argv[1])), triangle(int(sys.argv[2])))
""")

    inputs = (5000, 60) if reverse else (60, 5000)
    cold = _checked_launch(portable, path, *inputs)
    assert b"hits=2" in cold, cold
    _await_pack(tmp_path)
    warm = _checked_launch(portable, path, 20000, 30000)
    assert b"mode=warm-cache" in warm and b"hits=2" in warm, warm


def test_large_first_traversal_still_installs(child):
    log = child("""def squares(n):
    total = 0
    for i in range(n):
        total += i * i
    return total
print(json.dumps(squares(5000)))
""")
    assert b"squares" in log and b"hits=1" in log, log


@pytest.mark.parametrize("region", [False, True])
def test_trained_pack_keeps_completed_helpers(tmp_path, portable, region):
    path = tmp_path / "readings.py"
    setup = "offsets = [i * 2 for i in range(n)]" if region else "offsets = [0]"
    path.write_text(f"""import sys
def fractions(values):
    positive = [max(0.0, x) for x in values]
    total = sum(positive)
    return [x / total for x in positive] if total else [0.0] * 3

def price(x, j):
    items = [1.0, x, min(2.0, x * 2)]
    return items[j] * x

def batch(n):
    {setup}
    result = 0.0
    readings = [1.0, 2.0, 3.0]
    for i in range(n):
        weights = fractions(readings)
        result += price(2.0, i % 3) + weights[1]
        readings[0] += 1.0
    return result, offsets[-1]

def checksum(n):
    out = 0
    for i in range(n):
        out += (i * i) % 137
    return out

if 'shadow' in sys.argv:
    min = lambda a, b: 7.0
print(batch(int(sys.argv[1])), checksum(9000))
""")
    cold = _checked_launch(portable, path, 40)
    assert b"fractions" in cold and b"price" in cold, cold
    assert (b"batch[lc]" in cold) == region, cold
    _await_pack(tmp_path)
    warm = _checked_launch(portable, path, 50)
    assert b"mode=warm-cache" in warm and b"layout_hits=100 " in warm, warm
    assert b"stencil_reused=2" in warm, warm
    shadowed = _checked_launch(portable, path, 30, "shadow")
    # Restoring a recipe does not bypass the per-call guard on global min.
    assert b"layout_hits=30 " in shadowed and b"hits=31 " in shadowed, shadowed


def test_branch_only_installs_the_called_target(child):
    source = """def up(n):
    return [x + 3 for x in range(n)]
def down(n):
    return [x - 3 for x in range(n)]
def choose(n, flag):
    if flag:
        return up(n)
    return down(n)
for arg in sys.argv[1:]:
    print(json.dumps(choose(100, int(arg))))
"""
    first = child(source, "0")
    assert b"stencils=1(down)" in first and b"hits=1" in first, first
    second = child(source, "1", "0")
    assert b"down" in second and b"up" in second and b"hits=2" in second, second


def test_completed_object_helper_restores_without_discovery(tmp_path, portable):
    path = tmp_path / "samples.py"
    path.write_text("""import sys
def scale(xs):
    return [x * 1.5 for x in xs]

data = [0.25, 1.0, 5.0]
for i in range(40):
    print(scale(data))
    data[0] += 1.0
if 'warm' in sys.argv:
    assert 'recompyler._stencil_compile' not in sys.modules
""")
    cold = _checked_launch(portable, path)
    assert b"hits=40 " in cold, cold
    warm = _checked_launch(portable, path, "warm")
    assert b"layout_hits=40 " in warm and b"stencil_reused=1" in warm, warm
    # A damaged hint must allow ordinary discovery and publication again.
    hint, = tmp_path.rglob("layouts")
    hint.write_bytes(b"")
    repaired = _checked_launch(portable, path)
    assert b"hits=40 " in repaired, repaired
    assert b"layout_hits=40 " in _checked_launch(portable, path, "warm")


def test_hot_wrapper_does_not_starve_a_later_branch(child):
    log = child("""def early(n):
    return [x * 7 for x in range(n)]
def late(n):
    return [x * 11 for x in range(n)]
def choose(n, flag):
    if flag:
        return early(n)
    return late(n)
for i in range(80):
    print(json.dumps(choose(120, i != 79)[-1]))
""")
    assert b"early" in log and b"late" in log and b"hits=80" in log, log


def test_cost_hint_leaves_nonstandard_name_tables_alone():
    class Names(tuple):
        def __ne__(self, other):
            pytest.fail("cost screening invoked user comparison")

    def seq(n):
        return [i + 2 for i in range(n)]

    code = seq.__code__.replace(co_names=Names(seq.__code__.co_names))
    if type(code.co_names) is not tuple:
        assert not st._StencilPlan(code).short_range(code, 4, 16)

"""Regression checks for function, region and session-level native selection."""
import ctypes
import os
from pathlib import Path
import random
import runpy
import subprocess
import sys

import pytest

from recompyler._session_native import Admission
from recompyler._session_policy import SessionPolicy


fork = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                          reason="requires patched CPython")


def run(tmp_path, source, *args):
    path = tmp_path / "job.py"
    path.write_text(source, encoding="utf8")
    env = dict(os.environ, PYTHON_JIT="0", PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "packs"))
    env.pop("RECOMPYLER_JIT", None)
    result = subprocess.run([sys.executable, "-m", "recompyler", "session", "--stats",
                             *args, str(path)], env=env, cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result


@fork
@pytest.mark.parametrize("state", ["shared", "local"])
def test_selected_library_functions_share_native_method_folding(tmp_path, state):
    pkg = tmp_path / "telemetry"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .stats import report, Sample\n")
    (pkg / "stats.py").write_text("""
class Sample:
    def __init__(self, value):
        self.value = value
    def update(self, sample):
        self.value += sample.value

def accumulate(seed, samples):
    for sample in samples:
        seed.update(sample)
    return seed

def report(seed, samples):
    return accumulate(seed, samples).value
""")
    source = """
from telemetry import report as compute, Sample
seed = Sample(4.0)
item = Sample(3.0)
print(compute(seed, [item] * 1500))
seed.update = lambda x: None
print(compute(seed, [item] * 3))
"""
    args = ("--repeat", "2", "--state", state)
    baseline = run(tmp_path, source, "--no-jit", *args)
    result = run(tmp_path, source, "--native", "--library-package", "telemetry", *args)
    assert baseline.stdout == result.stdout and result.stdout.splitlines() == [b"4504.0"] * 4
    assert result.stderr.count(b"library_whole_hits=1 ") == 2, result.stderr
    assert result.stderr.count(b"folded_calls=1500 ") == 2, result.stderr
    other = run(tmp_path, source, "--native", "--library-package", "tele", *args)
    assert other.stdout == baseline.stdout and other.stderr.count(b"library_whole_hits=0 ") == 2


@fork
def test_library_selection_is_live_and_job_scoped(monkeypatch):
    import gc
    import weakref
    from types import ModuleType
    from recompyler._session_native import start_session

    if sys.monitoring.get_tool(4) is not None:
        pytest.skip("monitoring slot in use")
    root = compile("answer = alias(values, indexes)", "client.py", "exec")
    assert start_session(root) is None
    session = start_session(root, packages=("tools_pkg.ops",))
    module = ModuleType("tools_pkg.ops")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    source = "def take(values, indexes): return [values[i] for i in indexes]"
    exec(compile(source, "ops.py", "exec"), vars(module))
    spoof = {"__name__": module.__name__}
    exec(compile(source, "fake.py", "exec"), spoof)

    def run_job(fn, hits):
        namespace = dict(alias=fn, values=list(range(250)), indexes=list(range(249, -1, -1)))
        session.begin([])
        try:
            exec(root, namespace)
            assert namespace["answer"] == namespace["indexes"]
        finally:
            session.end()
        assert session.library_whole_hits == hits
        assert not session.codes and not session.analyses and not session.watched
        assert not session.trials and not session.library_codes
        assert sys.monitoring.get_local_events(4, fn.__code__) == 0

    try:
        run_job(spoof["take"], 0)
        run_job(module.take, 1)
        ref = weakref.ref(module.take.__code__)
        del module.take
        gc.collect()
        assert ref() is None
        exec(compile("def take(x, y): return y.copy()", "ops.py", "exec"), vars(module))
        run_job(module.take, 0)
    finally:
        session.close()


@fork
def test_library_backoff_does_not_carry_over_to_reloaded_code(tmp_path):
    (tmp_path / "workers.py").write_text("def apply(items):\n    for item in items: item.missing()")
    source = "from workers import apply\napply(())"
    args = "--repeat", "3", "--native", "--library-package", "workers"
    shared = run(tmp_path, source, *args)
    local = run(tmp_path, source, *args, "--state", "local")
    assert shared.stderr.count(b"deferred=1 ") == 1, shared.stderr
    assert local.stderr.count(b"deferred=1 ") == 0, local.stderr


@fork
def test_selected_libraries_share_a_dispatch_site(tmp_path):
    for name in ("left", "right"):
        (tmp_path / (name + ".py")).write_text("def take(a, b): return [a[i] for i in b]")
    source = """
from left import take as first
from right import take as second
data = list(range(256))
for callback in (first, second) * 4:
    print(callback(data, data)[-1])
"""
    result = run(tmp_path, source, "--repeat", "1", "--native", "--library-package", "left",
                 "--library-package", "right")
    assert result.stdout.splitlines() == [b"255"] * 8
    assert b"library_whole_hits=8 " in result.stderr


@fork
@pytest.mark.parametrize("state", ["shared", "local"])
def test_direct_imports_before_unobservable_calls(tmp_path, state):
    for name in ("east", "west"):
        (tmp_path / (name + ".py")).write_text(
            "print(__name__)\ndef take(a, indexes): return [a[i] for i in indexes]\n")
    source = """
print('start')
from east import take as first
import west as w
if False:
    import missing
data = list(range(400))
for callback in (first, w.take):
    # map invokes callback in C. There is no Python CALL event for it.
    print(next(map(callback, [data], [data]))[-1])
"""
    args = "--repeat", "2", "--state", state
    expected = run(tmp_path, source, "--no-jit", *args)
    result = run(tmp_path, source, "--native", *args)
    assert result.stdout == expected.stdout
    assert result.stderr.count(b"library_direct_hits=2 ") == 2, result.stderr


@fork
def test_direct_dependencies_follow_reexports_and_module_paths(tmp_path):
    pkg = tmp_path / "textlib"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .api import choose\n")
    (pkg / "api.py").write_text("""
from . import ops as local
def choose(args):
    return local.take(*args)
""")
    (pkg / "ops.py").write_text("""
def take(a, indexes): return [a[i] for i in indexes]
def __getattr__(name):
    print('unrequested', name)
    raise AttributeError(name)
""")
    source = """
from textlib import choose as select
data = list(range(400))
print(next(map(select, [(data, data)]))[-1])
"""
    result = run(tmp_path, source, "--native", "--library-package", "textlib", "--repeat", "1")
    assert result.stdout.splitlines() == [b"399"]
    assert b"library_direct_hits=1 " in result.stderr, result.stderr


@fork
def test_dynamic_library_remains_discoverable(tmp_path):
    (tmp_path / "runtime_lib.py").write_text("def take(a, b): return [a[i] for i in b]")
    source = """
op = getattr(__import__('runtime_lib'), 'take')
data = list(range(500))
print(op(data, data)[-1])
"""
    result = run(tmp_path, source, "--repeat", "1", "--native", "--library-package", "runtime_lib")
    assert result.stdout.splitlines() == [b"499"]
    assert b"library_direct_hits=0 " in result.stderr and b"library_whole_hits=1 " in result.stderr


@fork
def test_library_setup_does_not_starve_script_discovery(tmp_path):
    (tmp_path / "noisy.py").write_text("def prepare():\n" + "    str(1)\n" * 90)
    source = """
from noisy import prepare
def reverse(a, indexes):
    return [a[i] for i in indexes]
prepare()
data = list(range(300))
print(reverse(data, data)[-1])
"""
    result = run(tmp_path, source, "--repeat", "1", "--native")
    assert result.stdout.splitlines() == [b"299"]
    assert b"stencil_hits=1 " in result.stderr, result.stderr


@fork
def test_direct_method_dependency_and_nested_import_alias(tmp_path):
    package = tmp_path / "widgets_lib"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "client.py").write_text("""
class Reader:
    def select(self, a, b): return [a[i] for i in b]
""")
    source = """
import widgets_lib.client as client
obj = client.Reader()
data = list(range(300))
print(next(map(obj.select, [data], [data]))[-1])
"""
    result = run(tmp_path, source, "--repeat", "1", "--native")
    assert result.stdout.splitlines() == [b"299"]
    assert b"library_direct_hits=1 " in result.stderr, result.stderr


@fork
def test_application_and_imported_helper_link_before_first_call(tmp_path):
    (tmp_path / "weights.py").write_text(
        "scale = 3\ndef inner(x): return x * scale\ndef weight(x): return inner(x) + 5\n")
    source = """
import weights as table
scale = 100
def total(n):
    value = 0
    for i in range(n):
        value += table.weight(i)
    return value
print(next(map(total, [31])))
table.scale = 4
print(next(map(total, [31])))
"""
    result = run(tmp_path, source, "--native", "--state", "local", "--repeat", "2")
    assert result.stdout.splitlines() == [b"1550", b"2015"] * 2
    assert result.stderr.count(b"direct_hits=1 library_direct_hits=0 ") == 2, result.stderr
    assert result.stderr.count(b"stencil_hits=1 ") == 2, result.stderr


@fork
def test_direct_transitive_dependencies_obey_explicit_scope(tmp_path):
    for name in ("consumer", "provider"):
        (tmp_path / name).mkdir()
    (tmp_path / "provider" / "__init__.py").write_text(
        "def select(items, indexes): return [items[i] for i in indexes]")
    (tmp_path / "consumer" / "__init__.py").write_text(
        "import provider as lib\ndef run(args): return lib.select(*args)")
    source = """
from consumer import run
data = list(range(500))
print(next(map(run, [(data, data)]))[-1])
"""
    automatic = run(tmp_path, source, "--native", "--repeat", "1")
    limited = run(tmp_path, source, "--native", "--repeat", "1", "--library-package", "consumer")
    assert automatic.stdout == limited.stdout and automatic.stdout.splitlines() == [b"499"]
    assert b"library_direct_hits=1 " in automatic.stderr
    assert b"library_whole_hits=0 " in limited.stderr


@fork
def test_direct_caller_links_imports_in_generator_expressions(tmp_path):
    (tmp_path / "mapping.py").write_text("def term(x): return x * 3 + 5")
    source = """
from mapping import term
def total(values):
    return sum(term(x) for x in values)
print(next(map(total, [list(range(300))])))
print(next(map(total, [[1.5, 3.5]])))
term = lambda x: 1
print(total([5, 6, 7]))
"""
    result = run(tmp_path, source, "--native", "--repeat", "1")
    assert result.stdout.splitlines() == [b"136050", b"25.0", b"3"]
    assert b"direct_hits=2 library_direct_hits=0 " in result.stderr, result.stderr


def test_unproductive_probes_back_off_and_recover():
    p = Admission()
    for misses in (0, 4, 8, 16, 32, 64, 64):
        assert p.allow()
        p.observe(0)
        assert not any(p.allow() for _ in range(misses))
    assert p.allow()
    p.observe(1)
    p.observe(0)
    assert p.allow()


def test_policy_checks_listcomp_effects(tmp_path):
    path = tmp_path / "prog.py"
    for src, expected in [
        ("print([i*i for i in range(4)])", "shared"),
        ("import numpy as np\nprint(np.ones(10).tobytes().hex())", "shared"),
        ("[open('out', 'w') for i in range(2)]", "process"),
        ("[x for x in range(2) if eval('True')]", "process"),
    ]:
        path.write_text(src)
        assert SessionPolicy(src, str(path)).choose([])[0] == expected


def test_compilation_must_pay_for_itself_on_short_jobs():
    p = Admission()
    for python_ns, wait in [(150000, 0), (55000, 32)]:
        p.compare(120000, 70000)
        p.compare(100000, 70000)
        p.compare(python_ns, 0)
        assert p.wait == wait and p.samples == []


@fork
def test_native_inside_session_first_call_and_no_jit(tmp_path):
    source = """
def work(n):
    a = 0
    for i in range(n):
        a += i*i % 97
    return a
print(work(50000))
"""
    plain = run(tmp_path, source, "--repeat", "4", "--no-jit")
    assert b"native_hits" not in plain.stderr
    for args in (["--state", "auto"], ["--native"], ["--native", "--state", "local"]):
        result = run(tmp_path, source, "--repeat", "4", *args)
        assert result.stdout == plain.stdout
        assert result.stderr.count(b"native_hits=1") == 4, result.stderr
        assert b"state=process" not in result.stderr


@fork
@pytest.mark.parametrize("case,hits", [("12_array_math", 155), ("09_recursion", 1)])
def test_setup_comprehension_does_not_hide_workload(tmp_path, case, hits):
    suite = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench_suite.py"))
    source = suite["WORKLOADS"][case] + "\nprint(run())\n"
    ref = run(tmp_path, source, "--no-jit", "--repeat", "1")
    got = run(tmp_path, source, "--native", "--repeat", "1")
    assert got.stdout == ref.stdout
    assert f"stencil_hits={hits} region_hits=0".encode() in got.stderr, got.stderr


@fork
def test_region_wrapper_discovers_live_kernels_each_job(tmp_path):
    source = """
def kernel(n):
    x = 0.125
    for i in range(n):
        x = 3.72 * x * (1.0 - x)
    return x
alias = kernel
def outer(n):
    setup = [i * 3 for i in range(n)]
    result = 0.0
    for j in range(5):
        result += alias(setup[-1] + j)
    return result, setup[7]
print(outer(1000))
"""
    ref = run(tmp_path, source, "--no-jit", "--repeat", "4")
    got = run(tmp_path, source, "--native", "--repeat", "4")
    assert got.stdout == ref.stdout
    assert got.stderr.count(b"stencils=1 ") == 4, got.stderr
    assert got.stderr.count(b"stencil_hits=5 region_hits=0") == 4, got.stderr


@fork
def test_standalone_region_keeps_native_entry(tmp_path):
    source = """
def unrelated(n):
    return n + 1
def setup(n):
    values = [i * 3 for i in range(n)]
    return values[-1]
print(setup(10000))
"""
    result = run(tmp_path, source, "--native", "--repeat", "3")
    assert result.stdout.splitlines() == [b"29997"] * 3
    assert result.stderr.count(b"native_hits=1 ") == 3, result.stderr
    assert result.stderr.count(b"stencil_hits=0 region_hits=1") == 3, result.stderr


@fork
def test_session_fusion_counters(tmp_path, monkeypatch):
    source = """
def work(n):
    x = 0.22
    for i in range(n):
        x = 3.72 * x * (1.0 - x)
    return x
print(work(50000))
"""
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "0")
    plain = run(tmp_path, source, "--native", "--repeat", "1")
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    fused = run(tmp_path, source, "--native", "--repeat", "1")
    assert plain.stdout == fused.stdout
    assert b"fusion_groups=0" in plain.stderr
    assert b"carried_loops=0" in plain.stderr and b"carried_loops=1" in fused.stderr
    assert b"native_hits=1" in fused.stderr and b"fusion_groups=1" in fused.stderr
    assert b"slot_loads_saved=0" not in fused.stderr


@fork
def test_session_simd_counts_completed_calls(tmp_path, monkeypatch):
    from array import array
    from _recompyler_adapter import adapter

    if getattr(adapter, "STENCIL_SIMD_PLAN", None) != 2:
        pytest.skip("requires SIMD-enabled adapter")
    probe = array("d", [1.0]) * 4
    if adapter.run_stencil_simd((("add", (2, 0), 0),), (probe, 1.0, probe)) is None:
        pytest.skip("requires AVX2 with standard FP environment")
    source = """
from array import array
def apply(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + y[i]
x = array('d', [1.]) * 20000
y = array('d', [2.]) * 20000
apply(0.5, x, y)
print(y[-1])
"""
    monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", "0")
    scalar = run(tmp_path, source, "--native", "--repeat", "1")
    monkeypatch.delenv("RECOMPYLER_STENCIL_SIMD")
    vector = run(tmp_path, source, "--native", "--repeat", "1")
    assert scalar.stdout == vector.stdout and vector.stdout.strip() == b"2.5"
    assert b"simd_hits=0 " in scalar.stderr
    assert b"simd_hits=1 " in vector.stderr, vector.stderr


@fork
def test_session_probes_are_bounded_and_rearmed(tmp_path):
    source = """
def unsupported(n):
    for i in range(n):
        print(str(i))
unsupported(2)
"""
    result = run(tmp_path, source, "--native", "--repeat", "7")
    assert result.stdout.splitlines() == [b"0", b"1"] * 7
    assert result.stderr.count(b"deferred=1") == 4


@fork
def test_native_and_array_paths_can_coexist(tmp_path):
    pytest.importorskip("numpy")
    source = """
import numpy as np
def work(n):
    s = 0
    for i in range(n):
        s += 1 - i * i
    return s
x = np.linspace(0, 1, 65537)
for i in range(64):
    x = x * 0.9
print(work(200000), x.sum())
"""
    run1 = run(tmp_path, source, "--repeat", "3", "--arrays", "--native")
    assert run1.stdout == run(tmp_path, source, "--repeat", "3", "--no-jit").stdout
    assert run1.stderr.count(b"array_loops=1") == 3
    assert run1.stderr.count(b"closed_forms=1") == 3, run1.stderr


@fork
@pytest.mark.parametrize("expr", ["i*i", "i**2", "3*i*i - 5*i + 7", "-i", "12345", "i*i % 97",
                                  "(i + 1) * (i - 1)", "i * i * i", "(i >> 2) ^ 77"])
def test_guarded_range_reductions(expr):
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_range_regions
    ns = {}
    exec(f"""def calc(start, stop, step, initial):
    out = initial
    i = -9
    before = str(initial)
    for i in range(start, stop, step):
        out += {expr}
    return before, i, out
""", ns)
    f = ns["calc"]
    rng = random.Random(33)
    seqs = [range(k) for k in (0, 1, 16, 17, 256, 257, 50000)]
    for _ in range(50):
        start = rng.randint(-100000, 100000)
        step = rng.choice([-7, -1, 1, 2, 15])
        seqs.append(range(start, start + step*rng.randrange(300, 4000), step))
    seqs += [range(2000000000, 2000001000), range(-2000000000, -2000001000)]
    args = [(s, -73) for s in seqs] + [(range(900), 1 << 80), (range(1000), 1.5)]
    args = [(s.start, s.stop, s.step, initial) for s, initial in args]
    refs = [f(*case) for case in args]
    loops = compile_range_regions(f)
    h = adapter.install_listcomp_loops(f, loops)
    try:
        assert [f(*case) for case in args] == refs
        assert h.owner.hits > 0
        assert bool(h.owner.closed_forms) == (len(loops[0]) == 10)
        iterator = iter(range(500))
        ns["range"] = lambda *args: iterator
        assert f(0, 10, 1, 0)[1] == 499 and list(iterator) == []
    finally:
        h.close()


@fork
def test_computed_range_keeps_python_bounds_and_live_locals():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_range_regions

    def calc(start, xs, step, bound):
        before = str(start)
        i = -9
        total = 0
        for i in range(bound(start) * 2 - 1, len(xs) - 3, step):
            total += i * i
        return before, total, i

    log = []

    def once(n):
        log.append(n)
        if n is None:
            raise LookupError
        return n

    cases = [(5000, [0] * 3, -2), (0, range(10000), 3), (10, [], 1),
             (2**30, range(2**31 - 1000), -1)]
    refs = [calc(*args, once) for args in cases]
    log.clear()
    loops = compile_range_regions(calc)
    assert loops
    handle = adapter.install_listcomp_loops(calc, loops)
    try:
        assert [calc(*args, once) for args in cases] == refs
        assert handle.owner.hits >= 2
        with pytest.raises(LookupError):
            calc(None, [], 1, once)
        with pytest.raises(ValueError):
            calc(5, [], 0, once)
        assert log == [case[0] for case in cases] + [None, 5]
    finally:
        handle.close()


def test_nested_range_is_not_the_iterator():
    from recompyler._stencil_compile import compile_range_regions

    def calc(n):
        total = 0
        for i in reversed(range(2 * n)):
            total += i
        return total

    assert compile_range_regions(calc) is None


@fork
def test_partial_fallback_preserves_exceptions_and_side_effects():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_range_regions
    def divide(n, log):
        log.append("before")
        a = 0
        for i in range(n):
            a += 7 // (i - 500)
        log.append("after")
        return a
    h = adapter.install_listcomp_loops(divide, compile_range_regions(divide))
    log = []
    try:
        with pytest.raises(ZeroDivisionError):
            divide(1000, log)
        assert log == ["before"]
    finally:
        h.close()


def test_sequence_iteration_stays_available_for_warm_compilation():
    from recompyler._stencil_compile import compile_range_regions
    def accumulate(items):
        s = 0
        for item in items:
            s += item
        return s
    assert compile_range_regions(accumulate) is None


@fork
def test_inline_sequence_and_helper_guards():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil
    ns = {}
    exec("""def score(xs, i, b=2):
    return xs[i]*xs[i]+b
def work(xs):
    s = 0
    for i in range(len(xs)):
        s += score(xs, i)
    return s
""", ns)
    f, score = ns["work"], ns["score"]
    values = list(range(2000))
    expected = f(values)
    h = adapter.install_stencil(f, *compile_stencil(f, arg0=values))
    try:
        assert f(values) == expected and h.owner.hits == 1
        score.__defaults__ = (5,)
        assert f(values) == expected + 3 * len(values)
        score.__code__ = (lambda xs, i: 9).__code__
        assert f(values) == 9 * len(values)
        ns["score"] = lambda xs, i: 11
        assert f(values) == 11 * len(values)
    finally:
        h.close()


@fork
def test_readonly_slotted_fields_and_property_fallback():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil
    ns = {}
    exec("""def energy(row):
    return row.x * row.x + row.y
def work(rows):
    s = 0.0
    for row in rows:
        s += energy(row)
    return s
""", ns)
    class Point:
        __slots__ = ("x", "y")
    p = Point()
    p.x, p.y = 2., 3.
    calls = []
    class Dynamic:
        @property
        def x(self):
            calls.append("x")
            return 3.
        y = 4.
    f = ns["work"]
    h = adapter.install_stencil(f, *compile_stencil(f, arg0=[p]))
    try:
        assert f([p] * 100) == 700 and h.owner.hits == 1
        assert f([Dynamic()]) == 13. and calls == ["x", "x"]
    finally:
        h.close()


@fork
def test_one_callback_site_can_cover_multiple_kernels(tmp_path):
    source = """
def left(pair):
    k, data = pair
    s = 0
    for x in data:
        s += k * x
    return s

def right(pair):
    k, data = pair
    s = 0
    for x in data:
        s -= k * x
    return s

def dispatch(callback, data):
    return [callback((0.5, data)) for i in range(80)]

def run():
    x = [1] * 100
    return sum(dispatch(left, x)) + sum(dispatch(right, x))
print(run())
"""
    result = run(tmp_path, source, "--native", "--repeat", "3")
    assert result.stdout.splitlines() == [b"0.0"] * 3
    assert result.stderr.count(b"native_hits=160 ") == 3, result.stderr

@fork
@pytest.mark.parametrize("source", [
    # The wrapper has no global names, only a nested code constant.
    """
def run(n):
    def inner(n):
        total = 0
        for i in range(n):
            total += i * i
        return total
    return inner(n)
print(run(10000))
""",
    """
class Worker:
    def score(self, n):
        total = 0
        for i in range(n):
            total += i * i
        return total
bound = Worker().score
print(bound(10000))
""",
    """
class Worker:
    @staticmethod
    def score(n):
        total = 0
        for i in range(n):
            total += i * i
        return total
print(Worker.score(10000))
""",
    """
def score(n, *extra, scale=1, **kwargs):
    total = 0
    try:
        for i in range(n):
            total += i * i
        return total * scale
    finally:
        print(extra, kwargs)
print(score(10000, 7, scale=2, tag="ok"))
""",
    """
def make(bonus):
    def score(n):
        total = bonus
        for i in range(n):
            total += i * i
        return total
    return score
print(make(9)(10000))
""",
    """
def score(n):
    total = 0
    def report():
        return n
    for i in range(n):
        total += i * i
    return total, report()
print(score(10000))
""",
])
def test_region_entry_independent_of_enclosing_scope(tmp_path, source):
    ref = run(tmp_path, source, "--no-jit", "--repeat", "3")
    result = run(tmp_path, source, "--native", "--repeat", "3")
    assert result.stdout == ref.stdout
    assert result.stderr.count(b"closed_forms=1 ") == 3, result.stderr


@fork
def test_region_still_rejects_cell_access_in_body():
    from recompyler._stencil_compile import compile_range_regions

    def captured_index(n):
        def read():
            return i
        total = 0
        for i in range(n):
            total += i
        return total, read()

    def captured_total(n):
        def read():
            return total
        total = 0
        for i in range(n):
            total += i
        return read()

    factor = 7
    def captured_operand(n):
        total = 0
        for i in range(n):
            total += factor * i
        return total

    for fn in (captured_index, captured_total, captured_operand):
        assert compile_range_regions(fn) is None

@fork
@pytest.mark.parametrize("context", ["method", "callback"])
def test_unused_argument_does_not_require_an_integer(tmp_path, context):
    source = """
class Context:
    def __getattr__(self, name):
        raise AssertionError(name)
    def score(self, values):
        total = 0
        for x in values:
            total += x * x
        return total

def work(values, context):
    total = 0
    for x in values:
        total += x * x
    return total

values = list(range(10000))
obj = Context()
"""
    source += "print(obj.score(values))" if context == "method" else "print(work(values, obj))"
    ref = run(tmp_path, source, "--no-jit", "--repeat", "1")
    result = run(tmp_path, source, "--native", "--repeat", "3")
    assert result.stdout == ref.stdout * 3
    assert result.stderr.count(b"stencil_hits=1 ") == 3, result.stderr


@fork
def test_float_region_keeps_python_setup_and_result_bits():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import _StencilPlan

    def score(n, events):
        events.append("before")
        total = 0.0
        for i in range(n, 0, -1):
            total += i * 0.125 + 1 / i
        events.append("after")
        return total.hex(), i

    expected = score(2000, [])
    plan = _StencilPlan(score.__code__)
    assert plan.entry(score, 2000) == (None, False)
    loops = plan.regions(score)
    assert loops and plan.regions(score) is loops
    h = adapter.install_listcomp_loops(score, loops)
    events = []
    try:
        assert score(2000, events) == expected
        assert events == ["before", "after"]
        assert h.owner.hits == 1
    finally:
        h.close()


@fork
def test_float_region_restarts_at_the_backedge_on_exception():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_range_regions

    def score(n, events):
        events.append("before")
        total = 0
        try:
            for i in range(n):
                total += 1.0 / (i - 100)
        except ZeroDivisionError:
            events.append((i, total.hex()))
        return total.hex()

    expected = []
    ref = score(300, expected)
    h = adapter.install_listcomp_loops(score, compile_range_regions(score))
    events = []
    try:
        assert score(300, events) == ref
        assert events == expected
        assert h.owner.hits == 0
    finally:
        h.close()


@fork
def test_generated_region_reductions_match_python():
    from itertools import product
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_range_regions

    def outcome(fn, args):
        events = []
        try:
            value, last = fn(*args, events)
            return type(value), value.hex() if type(value) is float else value, last, events
        except (ArithmeticError, UnboundLocalError) as error:
            return type(error), events

    terms = ("i+0.5", "i/(i+1)", "i*0.125", "1.0/(i-67)", "(i%3)*1e-7",
             "(i*i-1)/17", "0.5*big", "(big+i)/7", "i*i", "i/5-i", "(-i)/3.0")
    ranges = ((0, 300, 1), (0, 0, 1), (100, 5, -2), (-1, 200, 2), (10, 20, 1), (2000, -300, -3))
    for seed, term, op in product(("0.0", "0"), terms, ("+=", "-=")):
        ns = {}
        exec(f"""def score(start, stop, step, big, events):
    events.append(1)
    total = {seed}
    for i in range(start, stop, step):
        total {op} {term}
    events.append(2)
    return total, i
""", ns)
        fn = ns["score"]
        loops = compile_range_regions(fn)
        assert loops
        for bounds, big in product(ranges, (1, 2**53 + 1, 2**70)):
            args = (*bounds, big)
            expected = outcome(fn, args)
            # A failing region can retire its handle. Isolate the cases.
            h = adapter.install_listcomp_loops(fn, loops)
            try:
                assert outcome(fn, args) == expected, (seed, term, op, args)
            finally:
                h.close()


@fork
def test_constructor_reaches_nested_predicate_and_projected_helper(tmp_path):
    source = """
def combine(left, right):
    a, b = left
    c, d = right
    return a * c + b, b * d

class Batch:
    def __init__(self, items):
        self.selected = self.check(items)

    def check(self, items):
        return any(x for x in items if x is not None)

print(Batch([None, 0, 1]).selected, combine((2**90, 4), (5, 6)))
"""
    result = run(tmp_path, source, "--native", "--repeat", "2")
    assert result.stdout == run(tmp_path, source, "--no-jit", "--repeat", "2").stdout
    assert result.stderr.count(b"stencil_hits=2 ") == 2, result.stderr

@fork
@pytest.mark.parametrize("slots", [False, True])
def test_guard_self_recursion_against_binding_changes(slots):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    class Score:
        if slots:
            __slots__ = ()

        def score(receiver, n):
            if n < 1:
                return 0
            return n * n + receiver.score(n - 1)

        def gcd(self, a, b):
            if b == 0:
                return a
            return self.gcd(b, a % b)

    class Child(Score):
        pass

    calls = []

    class Proxy(Score):
        def __getattribute__(self, name):
            calls.append(name)
            return lambda n: 33

    obj = Score()
    for fn, args, expected in [(Score.gcd, (99, 36), 9), (Score.score, (12,), 650)]:
        spec = st.compile_stencil(fn, require_loop=True, arg0=obj)
        assert spec
        h = adapter.install_stencil(fn, *spec)
        try:
            assert fn(obj, *args) == fn(Child(), *args) == expected
            assert h.owner.hits == 2
            if fn is Score.gcd:
                continue
            bound = obj.score
            assert fn(Proxy(), 2) == 37 and calls == ["score"]
            child = Child()
            child.score = lambda n: 4
            assert fn(child, 2) == 8
            child.__dict__ = {"score": lambda n: 9}
            assert fn(child, 2) == 13
            Score.score = lambda self, n: -10
            assert bound(2) == -6
            assert h.owner.hits == 2
            Score.score = fn
            assert bound(3) == 14 and h.owner.hits == 3
        finally:
            h.close()


@fork
@pytest.mark.parametrize("expr", ["i**2", "4 - i * 3", "i", "-(i * i)", "123456789", "i*(i-1)"])
def test_whole_range_formula_guards_and_exact_results(expr):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    ns = {}
    exec(f"""
def reduce(start, stop, step, *, seed):
    value = seed
    for i in range(start, stop, step):
        value -= {expr}
    return value
""", ns)
    fn = ns["reduce"]
    args = [(1, 4, 1), (-3, 5, 2), (19, -12, -5), (-(2**31), 2**31-1, 2**31-1),
            (2**31-1, -(2**31), -(2**31))]
    rng = random.Random(204)
    for _ in range(60):
        start = rng.randrange(-10000, 10000)
        step = rng.choice([-11, -2, -1, 1, 5, 34])
        args.append((start, start + step * rng.randrange(1, 800), step))
    seed = 2**63-1
    expected = [fn(*case, seed=seed) for case in args]
    result, closed = st._StencilPlan(fn.__code__).entry(fn, 1)
    assert closed and result
    h = adapter.install_stencil(fn, *result[0])
    try:
        assert [fn(*case, seed=seed) for case in args] == expected
        assert h.owner.hits == h.owner.closed_forms == len(args)
        assert fn(11, 0, 1, seed=seed) is seed
        assert fn(1, 0, -1, seed=2**100) == 2**100 - eval(expr, {"i": 1})
        with pytest.raises(ValueError, match="range"):
            fn(1, 3, 0, seed=seed)
        calls = []

        class N:
            def __index__(self):
                calls.append(1)
                return 4

        assert fn(1, N(), 1, seed=seed) == expected[0] and calls == [1]
        ns["range"] = lambda *a: [1, 2, 3]
        assert fn(8, 18, 1, seed=seed) == expected[0]
        assert h.owner.hits == len(args)
    finally:
        h.close()


@fork
def test_whole_range_formula_repeated_argument_and_unbounded_sum():
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    def total(n):
        value = n
        for i in range(n):
            value += i * i
        return value

    result, _ = st._StencilPlan(total.__code__).entry(total, 12)
    h = adapter.install_stencil(total, *result[0])
    try:
        n = 4000000
        assert total(n) == n + (n - 1) * n * (2*n - 1) // 6
        assert h.owner.hits == 1
    finally:
        h.close()


@fork
def test_single_sequence_entry_without_monitoring_or_sample():
    from recompyler._session_native import start_session

    root = compile("""
def plain(x):
    return x

def total(seq):
    n = 0
    for value in seq:
        if value is not None:
            n += value
    return n

if active:
    answer = plain(total(items))
""", "sequence.py", "exec")
    if sys.monitoring.get_tool(4) is not None:
        pytest.skip("monitoring slot in use")
    session = start_session(root)
    calls = []

    class Item:
        def __radd__(self, other):
            calls.append(other)
            return 99

    try:
        for active, items, expected, hits in [
            (False, None, None, 0), (False, None, None, 0),
            (True, [4, None, 2**100], 4 + 2**100, 1),
            (True, [4, Item()], 99, 0), (True, [2, 3], 5, 1),
        ]:
            ns = dict(active=active, items=items)
            session.begin([])
            try:
                assert sys.monitoring.get_tool(4) is None
                exec(root, ns)
                assert ns.get("answer") == expected
            finally:
                session.end()
            assert session.hits == hits
        assert calls == [4]
        # No direct handle may outlive its job.
        assert ns["total"]([7]) == 7
    finally:
        session.close()
    assert sys.monitoring.get_tool(4) is None


@fork
def test_direct_plan_miss_uses_normal_discovery_and_releases_tool(tmp_path, monkeypatch):
    from recompyler._session_native import start_session

    # A hit from a previous test run correctly bypasses lazy plan construction.
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path / "packs"))
    root = compile("""
def score(xs):
    n = 0
    for x in xs:
        n += x * x
    return n
answer = score([1, 2, 3])
""", "squares.py", "exec")
    session = start_session(root)
    code, = session.codes.values()
    facts = session.analysis(code)
    assert facts._plan is None and facts.routes is None
    assert session.analysis(code.replace()) is None
    assert list(session.analyses) == [id(code)]
    try:
        for last in (False, True):
            session.begin([])
            ns = {}
            try:
                exec(root, ns)
            finally:
                session.end(final=last)
            assert ns["answer"] == 14 and session.hits == 1
            assert session.analysis(ns["score"].__code__) is facts
            assert facts._plan is not None and facts.plan().raw is facts.ops
            if not last:
                body = facts.plan().body
                assert body is not None
            else:
                assert facts.plan().body is body
    finally:
        session.close()
    assert sys.monitoring.get_tool(4) is None


@fork
def test_direct_zip_rechecks_globals_and_counts_partial_work():
    from recompyler._session_native import start_session

    root = compile("""
def dot(xs, ys):
    total = 3
    for x, y in zip(xs, ys):
        total -= x * y
    return total

answer = dot(left, [2, 3])
""", "named_sequence.py", "exec")
    session = start_session(root)
    try:
        for ns, expected, hits, partial in [
            (dict(left=[2, 4]), -13, 1, 0),
            (dict(left=[2, 4], zip=lambda a, b: [(1, 3)]), 0, 0, 0),
            (dict(left=[2, 2**90]), -1 - 3 * 2**90, 1, 1),
            (dict(left=[5, 1]), -10, 1, 0),
        ]:
            session.begin([])
            try:
                assert not session.monitoring
                exec(root, ns)
                [(key, owner, regional)] = session.active_entries()
                assert key == id(ns["dot"].__code__) and regional
                assert owner.hits == hits
            finally:
                session.end()
            assert (session.hits, session.region_hits) == (hits, partial)
            assert ns["answer"] == expected
            assert not list(session.active_entries())
        assert not session.profiles
    finally:
        session.close()


def test_wrapper_proof_rechecks_live_class_and_keeps_inner_reductions():
    from recompyler._stencil_ops import _StencilPlan

    scope = {}
    exec("""
class Plain:
    def __init__(self, x):
        self.x = x

class Custom:
    def __init__(self, x):
        self.x = str(x)

def construct(n):
    for i in range(n):
        item = Record(i)
    return item.x

def reduce(n):
    item = Record(n)
    total = 0
    for i in range(n):
        total += i * i
    return item.x, total
""", scope)
    fn = scope["construct"]
    plan = _StencilPlan(fn.__code__)
    scope["Record"] = scope["Custom"]
    assert plan.wrapper_only(fn, 8)
    decoded = plan.decoded
    scope["Record"] = scope["Plain"]
    assert not plan.wrapper_only(fn, 8)
    assert plan.decoded is decoded
    scope["Record"] = scope["Custom"]
    fn = scope["reduce"]
    plan = _StencilPlan(fn.__code__)
    assert not plan.wrapper_only(fn, 8)
    candidates = plan.ranges(fn.__code__)
    assert candidates
    from recompyler._stencil_compile import compile_listcomp_loops
    assert not compile_listcomp_loops(fn, _plan=plan)
    assert plan.regions(fn)
    assert plan.ranges(fn.__code__) is candidates


def test_session_discovery_does_not_load_script_cache():
    probe = """
import sys
from recompyler._session_native import _FunctionAnalysis
def total(seq):
    n = 0
    for value in seq:
        if value is not None:
            n += value
    return n
facts = _FunctionAnalysis(total.__code__)
assert facts.candidate and facts.region_routes()[2]
assert "_recompyler_run" not in sys.modules
assert "recompyler._stencil_compile" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", probe], check=True,
                   env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")))


def test_region_imports_are_independent_of_whole_function_lowering():
    probe = """
import sys
from recompyler import _numeric_leaf, _stateful
from recompyler._stencil_ops import _StencilPlan
def total(n):
    result = 0
    for i in range(n):
        result += i * i
    return result
plan = _StencilPlan(total.__code__)
result, closed = plan.entry(total, 100000)
assert closed and result and plan.body is None
assert "recompyler._stencil_analysis" not in sys.modules
assert "recompyler._stencil_compile" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", probe], check=True,
                   env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")))


@fork
def test_local_function_binding_needs_only_callee_discovery():
    from recompyler._stencil_ops import _StencilPlan

    def dispatch(value):
        def inner(x):
            return x + 1
        return inner(value)

    def passthrough(value):
        return value

    plan = _StencilPlan(dispatch.__code__)
    assert plan.wrapper_only(dispatch, 7)
    assert plan.decoded is None
    assert not _StencilPlan(passthrough.__code__).wrapper_only(passthrough, 7)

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

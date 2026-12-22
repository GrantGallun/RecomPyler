"""Typed products retain their components across inlining and fused iteration."""
import builtins
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
MIXED = """\
import sys
def combine(point, offset):
    i, value, flag = point
    return (i + offset, value * 2.0, flag)
def fold(xs, ys):
    total = 0.0
    count = 0
    for x, y in zip(xs, ys):
        count += x
        total += x * y
    return combine((count, total, True), 7)
n = int(sys.argv[1])
xs = list(range(n))
ys = tuple(i*0.25 for i in range(n-1))
print(fold(xs,ys))
"""
ROTATE = """\
import sys
def rotate(t):
    t = t[1], t[0], t[2], t[3]
    return t
def run(n):
    t = (n, 7, -0.0, False)
    u = rotate(t)
    return (t[0], u[1], u[2], u[3])
print(run(int(sys.argv[1])))
"""
PAIR = """\
import sys
def rotate(t):
    t = t[1], t[0]
    return t
def run(n):
    t = (n, 7)
    u = rotate(t)
    return (t[0], u[0], u[1])
print(run(int(sys.argv[1])))
"""
EXACT = """\
import sys
def compare(t):
    if t[0] > t[1]:
        return 9
    return 1
print(compare((int(sys.argv[1]), 9007199254740992.0)))
"""
INDEXED = """\
import sys
def dot(x, y):
    s = 0.0
    for i, (a,b,c) in enumerate(zip(x, y, range(2,9)), 5):
        s += (i + c) * a * b
    return s
x = list(range(int(sys.argv[1])))
y = [i * 0.5 for i in range(12)]
print(dot(x, y))
"""
CONSTANT = """\
def f(t): return t[1], t[0], t[2]
print(f((1, 2.0, True)))
"""


@pytest.mark.parametrize("source", [MIXED, ROTATE, PAIR, EXACT, INDEXED, CONSTANT])
def test_products_plan(source):
    assert plan(source)


@pytest.mark.parametrize("name", ["zip", "enumerate"])
@pytest.mark.parametrize("where", ["globals", "builtins"])
def test_uses_original_iterators(name, where):
    ns = {"__builtins__": vars(builtins).copy()}
    (ns if where == "globals" else ns["__builtins__"])[name] = lambda *args: ()
    exec("def run(n):\n    t = 0\n    for i, j in " +
         ("zip(range(n), range(n))" if name == "zip" else "enumerate(range(n))") +
         ":\n        t += i + j\n    return t", ns)
    assert st.compile_print_entry(ns["run"], (st.ST_ARG_I64,)) is None


@pytest.mark.parametrize("expr", ["zip(range(2), range(3))", "enumerate(range(3))"])
def test_saved_cursor_is_not_restarted(expr):
    assert plan(f"""\
stream = {expr}
s = 0
for a, b in stream:
    s += a + b
for a, b in stream:
    s += a + b
print(s)
""") is None


@pytest.mark.parametrize("source", [
    "def f(t): return t[0]\nprint(f((1, 1 << 100)))",
    "def f(t): return t[0]\nprint(f((1, iter(range(2)))))",
    "def f(t): return t is t\nprint(f((1, False)))",
    "s = 0\nfor x,y in zip(range(2),range(3),strict=True):\n    s += x + y\nprint(s)",
])
def test_invalid_or_observable_products_decline(source):
    assert plan(source) is None


@pytest.mark.parametrize("source,values", [
    (MIXED, [7, 1, 0, -8, 52]),
    (INDEXED, [4, 0, 13, 1, 7]),
    (ROTATE, [19, 5, 2**53 + 1, -(2**62)]),
    (PAIR, [-6, 99, 2**53 + 3, 2**62]),
    (EXACT, [0, 1, 2**53 + 1, -2]),
])
def test_typed_fields_in_worker(tmp_path, source, values):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    app = tmp_path / "main.py"
    app.write_text(source)
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, n in enumerate(values):
            expected = subprocess.check_output([sys.executable, "-B", app, str(n)], env=env)
            result = engine.run(app, [str(n)], timeout=20)
            assert not result.returncode and result.stdout == expected and not result.stderr, result
            assert result.route == ("child" if not i else "native" if i == 1 else "reused"), result


@pytest.mark.parametrize("literal", ["[1, {}]", "[2.5, 's', 5]", "[0, 9223372036854775808, 2]"])
def test_declines_literals_that_cannot_share_one_machine_type(literal):
    assert plan(f"xs = {literal}\nprint(xs[1])") is None


@pytest.mark.parametrize("literal", [
    "[n, n + 1]", "[n, 3, n, -5]", "[3, 7, -5, 9, 1, 2, 1]",
    "[0.1, -0.0, -0.4]", "[0.25, n * 0.5, -0.0]", "[0.25, 1e16, 1.0, -1e16, -0.0]",
])
def test_numeric_literal_orders_in_portable_engine(tmp_path, literal):
    source = f"""\
import sys
def read(xs):
    ys = xs * 2
    return (ys[1], ys[-1], sum(ys[::-1]), len(ys))
n = int(sys.argv[1])
values = {literal}
print(read(values))
"""
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    app = tmp_path / "literal.py"
    app.write_text(source)
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for arg, route in [("1", "child"), ("-3", "native"), ("97", "reused")]:
            expected = subprocess.check_output([sys.executable, "-B", app, arg], env=env)
            r = engine.run(app, [arg], timeout=20)
            assert r.route == route and r.stdout == expected and not r.returncode and not r.stderr, r

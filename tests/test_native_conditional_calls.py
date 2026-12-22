"""Numeric arguments and shared owners can both be selected at a call site."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _stencil_products as products
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
HEADER = """\
import sys
n = int(sys.argv[1])
def put(x, v):
    x.append(v)
def pick(x, y, j):
    return x if j else y
def relay(x, v):
    put(x, v)
def dual(x, v, y, w):
    x[0] = v
    y.insert(1, w)
a = [9007199254740993, 2]
b = [-0.0, 0.25]
"""
CASES = [
    "put(a, n if n % 2 else -0.0)",
    "put(a, pick(n, -0.0, n % 2))",
    "c = []\nput(c, n if n % 2 else -0.0)\nprint(c)",
    "relay(a if n % 2 else b, False if n % 3 else n + 1)",
    "put(pick(a, b, n % 2), -0.0 if n % 3 else False)",
    "v = n if n % 2 else 0.25\nput(a, v)",
    "dual(a, n if n % 2 else False, b, n + 1 if n % 3 else 0.25)",
    "dual(a if n % 2 else b, n if n % 3 else False, b, -0.0 if n % 2 else n)",
    "a.insert(n, -0.0 if n % 2 else False)",
    "rows = ((n, a), (-0.0, b))\nr = rows[n % 2]\nr[1].append(True)",
    "rows = ((n, a), (-0.0, b))\nrows[n % 2][1][0] = True",
    "rows = ((n, a), (-0.0, b))\nv, dst = rows[n % 2]\nrelay(dst, v)",
]


@pytest.mark.parametrize("body", CASES)
def test_conditional_plan(body):
    assert plan(HEADER + body + "\nprint(a, b)\n")


def test_conditional_hints_do_not_authorize_bad_stores(monkeypatch):
    source = HEADER + "put(a, n if n % 2 else -0.0)\nprint(a)\n"
    assert plan(source)
    monkeypatch.setattr(products, "numeric_writes", lambda *args: {})
    assert plan(source) is None
    assert plan(HEADER + "put(a, n if n % 2 else object())\nprint(a)\n") is None


def test_projected_write_only_reaches_the_selected_column():
    def entry(n, a, b, untouched):
        rows = (((a, untouched), n), ((b, untouched), -0.0))
        pair, value = rows[n % 2]
        pair[0].append(value)

    st = products.st
    ops = st._expand_bytecode(entry.__code__)[0]
    _, writes = products.layout_hints(ops, {"n": st.T_I64}, globals(), 8)
    assert writes == {"a": {st.T_NUMBER}, "b": {st.T_NUMBER}}


def test_choices_share_one_summary_and_keep_argument_positions(monkeypatch):
    ns = {}
    exec("""
def edit(x, v, y, w):
    x[0] = v
    y.append(w)
def entry(n):
    a = [n]
    b = [n]
    c = [n]
    edit(a if n else b, True if n else -0.0, c, n if n else 2)
    edit(b, -0.0 if n else True, c, 3)
""", ns)
    st = products.st
    visits = []
    original = products.numeric_writes

    def count(*args):
        visits.append(args[1])
        return original(*args)

    monkeypatch.setattr(products, "numeric_writes", count)
    ops = st._expand_bytecode(ns["entry"].__code__)[0]
    _, writes = products.layout_hints(ops, {"n": st.T_I64}, ns, 8)
    assert writes == {"a": {st.T_NUMBER}, "b": {st.T_NUMBER}, "c": {st.T_I64}}
    assert len(visits) == 2


@pytest.mark.parametrize("body", CASES)
def test_conditional_writes_match_python(body, tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "app.py"
    path.write_text(HEADER + body + "\nprint(a, b)\n")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for i, arg in enumerate(("0", "1", "2", "3", "-1", "6")):
            expected = subprocess.run([sys.executable, "-B", path, arg], env=env,
                                      check=True, capture_output=True, timeout=20)
            result = worker.run(path, [arg], timeout=20)
            assert (result.returncode, result.stdout, result.stderr) == (0, expected.stdout, b"")
            if i >= 2:
                assert result.route == "reused"

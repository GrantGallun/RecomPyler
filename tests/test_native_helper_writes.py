"""A helper mutates its caller's storage, even through borrowed aliases."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = "import sys\nn = int(sys.argv[1])\n"
STORE = """\
def write(xs):
    xs[0] = 9007199254740993
a = [-0.0] * n
print(a)
write(a)
print(a)
"""
CASES = [STORE, """\
def write(xs, value):
    xs.append(value)
a = list(range(n))
write(a, False)
write(a, 0.5)
print(a)
""", """\
def write(xs, value):
    ys = xs
    ys.insert(-1, value)
def dispatch(k, xs):
    write(xs, k * 3)
a = [i / 2 for i in range(n)]
b = a
dispatch(n, b)
print(a, a is b)
""", """\
def write(xs, ys, value):
    xs[0] = value
    ys.append(False)
a = [-0.0] * n
b = [n] * n
write(a, b, n + 1)
print(a, b)
""", """\
def write(xs, value):
    xs.append(value)
def make(k):
    a = list(range(k))
    write(a, -0.0)
    return a
print(make(n))
""", """\
def choose(a, b, flag):
    if flag:
        return a
    return b
a = [n] * 3
b = [-0.0] * 3
item = choose(a, b, n % 2)
item.append(False)
print(a, b)
""", """\
def write(xs, v):
    value = float(v)
    xs.append(value)
a = list(range(n))
write(a, n + 1)
print(a)
""", """\
def write(xs):
    xs.append(0.25)
a = [n] * n
b = a.copy()
write(b)
print(sum(a), b)
""", """\
def write(xs, value):
    xs.append(value)
a = []
write(a, n)
write(a, False)
print(a)
"""]


@pytest.mark.parametrize("source", CASES)
def test_caller_selects_layout(source):
    assert plan(PREFIX + source)


@pytest.mark.parametrize("body, names", [
    ("pool = (a, b)\n    pool[i][0] = False", "ab"),
    ("pool = [a, b]\n    pool[i % 2].append(False)", "ab"),
    ("pool = (a, b)\n    item = pool[i]\n    item.insert(i, False)", "ab"),
    ("pool = [a, b]\n    write(pool[i], False)", "ab"),
    ("pool = (a, b)\n    pool[-1][0] = False", "b"),
    ("item = a if i else b\n    write(item, False)", "ab"),
    ("if i:\n        item = a\n    else:\n        item = b\n    item[0] = False", "ab"),
])
def test_possible_owner_hints(body, names):
    from recompyler import _stencil_products as products

    namespace = {}
    exec("def write(x, v): x.append(v)\ndef choose(a, b, i):\n    " + body, namespace)
    ops = products.st._expand_bytecode(namespace["choose"].__code__)[0]
    _, writes = products.layout_hints(ops, {}, namespace, 8)
    assert writes == {n: {products.st.T_BOOL} for n in names}


@pytest.mark.parametrize("selection, names", [
    ("return a", ("a",)),
    ("return a if i else b", ("a", "b")),
    ("if i: return a\n    return b", ("a", "b")),
    ("return a.copy()", ("item",)),
    ("a = b.copy()\n    return a", ("item",)),
])
def test_returned_alias_hints(selection, names):
    from recompyler import _stencil_products as products

    namespace = {}
    exec("def choose(a, b, i):\n    " + selection +
         "\ndef edit(a, b, i):\n    item = choose(a, b, i)\n    item.append(False)", namespace)
    ops = products.st._expand_bytecode(namespace["edit"].__code__)[0]
    _, writes = products.layout_hints(ops, {}, namespace, 8)
    assert writes == {name: {products.st.T_BOOL} for name in names}


def test_bounded_call_graph_skips_rebindings_and_cycles():
    from recompyler import _stencil_products as products

    namespace = {}
    exec("""
def edit(x):
    edit(x)
    x.append(False)
def replace(x):
    x = x.copy()
    x.append(False)
def outer(x):
    edit(x)
def entry():
    a = [1]
    b = [2]
    outer(a)
    replace(b)
""", namespace)
    ops = products.st._expand_bytecode(namespace["entry"].__code__)[0]
    assert products.layout_hints(ops, {}, namespace, 1)[1] == {}
    assert products.layout_hints(ops, {}, namespace, 8)[1] == {"a": {products.st.T_BOOL}}


def test_helper_summaries_use_scalar_kinds_and_preserve_owner_identity(monkeypatch):
    from recompyler import _stencil_products as products

    namespace = {}
    exec("""
def write(x, v):
    x.append(v)
def entry(n):
    a = [n]
    b = [n]
    write(a, n)
    write(b, n)
    write(b, float(n))
""", namespace)
    st = products.st
    ops = st._expand_bytecode(namespace["entry"].__code__)[0]
    visit = products.numeric_writes
    calls = []

    def count(*args):
        calls.append(args[1])
        return visit(*args)

    monkeypatch.setattr(products, "numeric_writes", count)
    _, writes = products.layout_hints(ops, {"n": st.T_I64}, namespace, 8)
    assert writes == {"a": {st.T_I64}, "b": {st.T_I64, st.T_F64}}
    assert len(calls) == 3  # entry and two scalar specializations


def test_helper_stores_still_validated(monkeypatch):
    from recompyler import _stencil_products as products

    monkeypatch.setattr(products, "numeric_writes", lambda *args: {})
    assert plan(PREFIX + STORE) is None
    assert plan(PREFIX + STORE.replace("9007199254740993", "0.5"))


@pytest.mark.parametrize("source", CASES)
def test_shared_storage_matches_python(source, tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "app.py"
    path.write_text(PREFIX + source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for i, arg in enumerate(("3", "2", "3", "0", "9")):
            expected = subprocess.run([sys.executable, "-B", path, arg], env=env,
                                      capture_output=True, timeout=20)
            result = worker.run(path, [arg], timeout=20)
            assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
            assert result.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
            if i in (2, 4):
                assert result.route == "reused"

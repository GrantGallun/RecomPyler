"""Closed calls keep the lexical meaning of arguments inside lazy consumers."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_bindings import normalize
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
APPLICATION = """\
import sys
def scale(i, *, k=3): return i*k
print(sum(scale(12//i) for i in range(int(sys.argv[1]), 6)))
"""


@pytest.mark.parametrize("source", [
    "def total(n, *, bias=2): return sum(i + bias for i in range(n))\nprint(total(4))",
    "def total(n, *, bias=2): return sum(map(lambda i: i + bias, range(n)))\nprint(total(4))",
    "def total(n, *, tag=object()): return sum(tag for tag in range(n))\nprint(total(4))",
    "def total(n, *, tag=object()): return sum([tag for tag in range(n)])\nprint(total(4))",
    "def total(n, *, tag=object()): return sum(map(lambda tag: tag + n, range(n)))\nprint(total(4))",
    "def total(*, k=3): return sum(k for k in range(k))\nprint(total(k=5))",
    "def total(*, k=3): return sum(k for k in range(k)) + k\nprint(total())",
    "def total(*, k=3): return sum(i for i in range(10) if i % k)\nprint(total())",
    "def f(i, *, k=2): return i*k\nprint(sum(map(lambda x: f(x), range(6))))",
    "def f(i, *, k=2): return i*k\nprint(sum(f(x, k=3) for x in range(6)))",
    "def square(i): return i*i\ndef total(n, *, k=2): return sum(map(square, range(n))) + k\nprint(total(4))",
    "def odd(i): return i%2\ndef total(n, *, k=2): return sum(filter(odd, range(n))) + k\nprint(total(4))",
])
def test_stream_bindings_match_source_and_lower(source, capsys):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate and plan(source)
    assert ast.dump(tree, include_attributes=True) == before
    exec(compile(tree, "<source>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(candidate, "<candidate>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("expression", [
    "sum(f(i, tag=1//0) for i in range(3))",
    "sum(f(i, tag=missing) for i in range(3))",
    "sum(f(i, tag=xs.pop()) for i in range(3))",
    "sum(f(i) for f in range(3))",
    "sum(f(i) for object in range(3))",
    "sum(map(lambda f: f(1), range(3)))",
    "sum(map(f, range(3))) + f(3)",
    "sum(filter(f, range(3))) + f(3)",
    "sum(map(lambda i: f(i, other=1), range(3)))",
    "sum(f(i, tag=i) for i in range(3))",
])
def test_helper_identity_and_observable_arguments_decline(expression):
    tree = ast.parse(f"def f(i, *, tag=None): return i*2\nprint({expression})")
    assert normalize(tree) is None


@pytest.mark.parametrize("expr", [
    "sum(i for i in range(tag))",
    "sum(i for i in range(n) if tag)",
    "sum(i for i in range(n) for j in range(tag))",
    "sum(map(lambda i: i + tag, range(n)))",
    "sum(tag for tag in range(n)) + tag",
])
def test_live_object_defaults_are_never_recreated(expr):
    assert normalize(ast.parse(f"def f(n, tag=object()): return {expr}\nprint(f(3))")) is None


def test_mutating_keyword_order_is_preserved_in_lazy_body():
    tree = ast.parse("""\
def combine(*, a, b): return a*10+b
xs = [1, 2, 3, 4]
result = sum(combine(b=xs.pop(), a=xs.pop()) for i in range(2))
""")
    candidate = normalize(tree)
    assert candidate
    for module in tree, candidate:
        namespace = {}
        exec(compile(module, "<example>", "exec"), namespace)
        assert namespace["result"] == 46 and namespace["xs"] == []


def test_portable_stream_binding_recovers(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires a portable launcher")
    app = tmp_path / "stream.py"
    app.write_text(APPLICATION)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for arg, route in [("1", "child"), ("2", "native"), ("3", "reused"), ("0", "child"), ("1", "reused")]:
            ref = subprocess.run([sys.executable, app, arg], env=env, capture_output=True, timeout=20)
            result = engine.run(app, [arg], timeout=20)
            assert result.route == route
            assert (result.returncode, result.stdout) == (ref.returncode, ref.stdout)
            assert result.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]

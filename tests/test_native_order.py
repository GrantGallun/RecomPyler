"""Interleaved module setup must not expose a function before its definition."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_order import normalize


PLAN = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["_plan_tree"]
DRIVER = """\
import sys
reading = int(sys.argv[1])
def square(n):
    return n * n
bias = 7
def score(n):
    return square(n) + bias
print(score(reading))
"""


@pytest.mark.parametrize("source", [
    "size = 13\ndef square(size): return size * size\nprint(square(size + 1))",
    "weight = 3\ndef scale(n): return n * weight\nbias = 4\n"
    "def shift(n): return n + bias\nprint(shift(scale(12)))",
    "def twice(x): return x * 2\nn = 20\n"
    "def adjust(x): return twice(x) + 1\nprint(adjust(n))",
    "data = [j*j for j in range(5)]\ndef weight(xs): return xs[2]+len(xs)\nprint(weight(data))",
    "base = 1\nstep = base + 2\ndef inc(v): return v + base\nprint(inc(step))",
    "'example'\nvalues = list(range(4))\ndef cube(x): return x * x * x\nprint(cube(values[2]))",
    "scale = 4.5\ndef apply(value): return value * scale\nprint(apply(2.0))",
    "def before(n): return n + correction\ncorrection = 1\n"
    "def after(n): return before(n) * 2\nprint(after(4))",
])
def test_lift_preserves_bindings_and_input_ast(source, capsys):
    tree = ast.parse(source)
    original = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate is not None
    assert PLAN(candidate)
    assert ast.dump(tree, include_attributes=True) == original
    assert not capsys.readouterr().out
    exec(compile(tree, "<original>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(candidate, "<candidate>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("source", [
    "def cost(x): return x\nprint(cost(1))",
    "cost = 1\ndef cost(x): return x",
    "x = cost(1)\ndef cost(x): return x",
    "def early(): return cost(1)\nx = early()\ndef cost(x): return x",
    "def first(): return second()\nfn = first\nx = fn()\ndef second(): return 42",
    "x = 1\ndef cost(): return 1\ndef cost(): return 2",
    "size = 1\ndef f(): return size\nsize += 1",
    "size = 1\ndef f(): return size\ndel size",
    "size = 1\ndef f():\n    global size\n    size += 1",
    "size = 1\ndef f(): return size\nfor size in range(1): pass",
    "size = 1\ndef f(): return [size for size in range(5)]",
    "size = 1\ndef f(): return 1\ndef g():\n    size = 2\n    return size",
    "size = 1\ndef f(): return size is 1",
    "x = 1\ndef len(y): return 2",
    "range = 4\ndef cost(x): return x",
    "x = 1\ndef cost(y=print('default')): return y",
    "x = 1\ndef cost(y: int): return y",
    "x = 1\ndef cost(y) -> int: return y",
    "x = 1\n@print\ndef cost(y): return y",
    "x = 1\ndef cost(*args): return 1",
    "x = 1\ndef cost(y, *, z): return y",
    "x = 1\ndef cost(y):\n    def nested(): return 1\n    return nested()",
    "x = 1\nclass C: pass\ndef cost(y): return y",
    "if True: x = 1\ndef cost(y): return y",
    "x = print('side effect')\ndef cost(y): return y",
    "x = globals()\ndef cost(y): return y",
    "x = 3\ndef cost(): return locals()",
    "x = 3\ndef cost(): return cost.__globals__",
    "x = 1\nimport sys\ndef cost(y): return y",
    "import sys as n\nx = 1\ndef cost(y): return y",
    "x = list(range(3))\ndef cost(): return x[2]",
    "x = (y := 3)\ndef cost(y): return y",
    "x = [cost(i) for i in range(5)]\ndef cost(y): return y",
    "x = [i for i in range(5)] + [i]\ndef cost(y): return y",
    "x = [i for i in range(i)]\ndef cost(y): return y",
    "x = [i for i in range(3)]\ny = i\ndef cost(y): return y",
])
def test_ambiguous_or_observable_bindings_decline(source, capsys):
    assert normalize(ast.parse(source + "\nprint(1)")) is None
    assert not capsys.readouterr().out


def test_preserve_setup_failure_order(capsys):
    original = ast.parse("a = 1 // 0\ndef f(): return 2\nb = [][1]\ndef g(): return 3\nprint(g())")
    candidate = normalize(original)
    assert candidate is not None
    for tree in [original, candidate]:
        with pytest.raises(ZeroDivisionError):
            exec(compile(tree, "<example>", "exec"), {})
    assert not capsys.readouterr().out


def test_portable_setup_uses_current_inputs_and_recovers(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    from recompyler.engine import NativeEngine

    app = tmp_path / "compute.py"
    app.write_text(DRIVER)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")
    with NativeEngine(launcher, env=env) as engine:
        for arg, route in [("3", "child"), ("-7", "native"), ("11", "reused"), ("1_0", "child"),
                           ("bad", "child"), ("13", "reused")]:
            expected = subprocess.run([sys.executable, app, arg], env=env, capture_output=True, timeout=20)
            actual = engine.run(app, [arg], timeout=20)
            assert actual.route == route
            assert actual.returncode == expected.returncode and actual.stdout == expected.stdout
            if expected.returncode:
                assert actual.stderr.count(b"ValueError:") == 1
            else:
                assert not actual.stderr


@pytest.mark.parametrize("pattern", [
    "[seed]", "[head, *seed]", "{1: seed}", "{1: v, **seed}", "[v] as seed",
    "[seed] | (seed,)", "[f]", "[sum]", "[sys]", "[__local]",
])
def test_reorder_rejects_shadowing_pattern_bindings(pattern):
    source = f"""seed = 3
def f(x):
    match x:
        case {pattern}:
            return 5
print(f([seed]))
"""
    assert normalize(ast.parse(source)) is None


@pytest.mark.parametrize("deletion", ["del x", "del tmp", "del x, tmp"])
def test_local_deletion_does_not_block_independent_setup(deletion, capsys):
    source = f"""offset = 7
def score(x):
    tmp = x * 2
    y = tmp + offset
    {deletion}
    return y
print(score(6))
"""
    original = ast.parse(source)
    candidate = normalize(original)
    assert candidate is not None
    for tree in (original, candidate):
        exec(compile(tree, "<local>", "exec"), {})
        assert capsys.readouterr().out == "19\n"


@pytest.mark.parametrize("deletion", [
    "del offset", "del score", "del range", "del __local", "del x[0]",
    "del x.field", "del x, offset", "global other\n    del other",
])
def test_deletion_cannot_target_a_protected_or_nonlocal_binding(deletion):
    source = f"""offset = 7
def score(x):
    {deletion}
    return 2
print(score(offset))
"""
    assert normalize(ast.parse(source)) is None


@pytest.mark.parametrize("pattern", ["[value]", "[value, *tail]", "[value] as entire"])
def test_reorder_preserves_local_pattern_and_outer_capture(pattern, capsys):
    source = f"""seed = 11
def f(x):
    match [x]:
        case {pattern} if value > 0:
            return value + seed
print(f(3))
print(f(-1))
"""
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    result = normalize(tree)
    assert result is not None
    assert before == ast.dump(tree, include_attributes=True)
    for candidate in (tree, result):
        exec(compile(candidate, "<pattern>", "exec"), {})
        assert capsys.readouterr().out == "14\nNone\n"


def test_reorder_rejects_module_pattern():
    source = "n = 3\ndef f(x): return x\nmatch [n]:\n    case [v]: print(f(v))"
    assert normalize(ast.parse(source)) is None

"""Only eager numeric generator consumers may reuse comprehension lowering."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_generators import normalize


@pytest.mark.parametrize("constructor", ["list", "tuple"])
@pytest.mark.parametrize("expr, source", [
    ("7", "range(0)"),
    ("k * k - 2", "range(k)"),
    ("k - 1", "range(-k, k + 2)"),
    ("(k * 13 + 4) % 37", "range(-3, 19)"),
    ("k * 0.25", "range(9, -14, -2)"),
    ("~k & 3", "range(4)"),
])
def test_eager_materialization_preserves_values_type_and_outer_local(constructor, expr, source):
    tree = ast.parse(f"def f(k):\n    xs = {constructor}({expr} for k in {source})\n"
                     "    return xs, k\n")
    original = ast.dump(tree, include_attributes=True)
    result = normalize(tree)
    assert ast.dump(tree, include_attributes=True) == original
    assert result is not None and result is not tree
    assert not any(isinstance(n, ast.GeneratorExp) for n in ast.walk(result))
    assert any(isinstance(n, ast.ListComp) for n in ast.walk(result))
    before, after = {}, {}
    exec(compile(tree, "<reference>", "exec"), before)
    exec(compile(result, "<rewrite>", "exec"), after)
    assert before["f"](15) == after["f"](15)


@pytest.mark.parametrize("prefix", [
    "list = tuple",
    "del range",
    "def range(n): return (n,)",
    "class list: pass",
    "def shadow(*, range): pass",
    "import custom as list",
    "from custom import range",
    "from custom import *",
    "import builtins\nbuiltins.list = tuple",
    "try: pass\nexcept Exception as list: pass",
    "match x:\n    case range: pass",
    "__builtins__ = {}",
])
def test_reject_ambiguous_bindings(prefix):
    assert normalize(ast.parse(prefix + "\nxs = list(x for x in range(4))")) is None


@pytest.mark.parametrize("expression", [
    "(x for x in range(4))",
    "iter(x for x in range(4))",
    "sum(x for x in range(4))",
    "factory.list(x for x in range(4))",
    "tuple((x for x in range(4)), extra=True)",
    "list((x for x in range(4)), 5)",
    "list(x for x in values)",
    "list(x for x in range(*args))",
    "list(x for x in range(outer()))",
    "list(y for x in range(4))",
    "tuple(x + z for x in range(4))",
    "tuple((y := x) for x in range(4))",
    "list(next(iterator) for x in range(7))",
    "list(obj.value for x in range(7))",
    "list(a[x] for x in range(3))",
    "list(x for x in range(2) if callback(x))",
    "list(x for x in range(2) if x is None)",
    "list(x for x in range(2) if unknown)",
    "list(x + y for x in range(2) for y in range(2))",
    "list(x for x, y in range(2))",
    "list(x for x in range(4)), (y for y in range(3))",
    "list('x' * k for k in range(3))",
])
def test_decline_partial_iteration_captures_and_observable_effects(expression):
    assert normalize(ast.parse(expression)) is None


@pytest.mark.parametrize("body", [
    "bias = 3\nbias = other()",
    "bias = 3\nif enabled: bias = other()",
    "bias = 3\ndel bias",
    "bias = 3\nbias += value",
    "bias = 3\n(bias := other())",
    "bias = [8]",
    "bias = 1 + missing",
    "bias = a[2]",
    "bias = custom.offset",
    "bias = 3\nfor bias in unknown: pass",
])
def test_uncertain_scalar_capture_declines(body):
    source = body + "\nxs = tuple(i + bias for i in range(7) if i > bias)"
    assert normalize(ast.parse(source)) is None


@pytest.mark.parametrize("body", [
    "bias = 3\ndef f():\n    xs = list(x + bias for x in range(7))",
    "bias = 3\nxs = [list(x + bias for x in range(3)) for bias in others]",
    "bias = 3\nf = lambda bias: tuple(x for x in range(5) if x > bias)",
    "class C:\n    bias = 3\n    xs = list(x + bias for x in range(2))",
])
def test_nested_scope_cannot_borrow_outer_scalar_proof(body):
    assert normalize(ast.parse(body)) is None


@pytest.mark.parametrize("constructor", ["list", "tuple"])
@pytest.mark.parametrize("bound", [-3, 0, 1, 13, 42])
def test_filters_run_in_order_before_element_with_earlier_bindings(constructor, bound):
    source = f"""\
x = 11
cutoff = 2
bias = cutoff * 3 - 1
xs = {constructor}(bias // (x - 4) for x in range({bound}) if x > cutoff if x != 4)
bias = 900
"""
    tree = ast.parse(source)
    candidate = normalize(tree)
    assert candidate is not None
    before, after = {}, {}
    exec(compile(tree, "<reference>", "exec"), before)
    exec(compile(candidate, "<candidate>", "exec"), after)
    assert (before["xs"], before["x"]) == (after["xs"], after["x"])
    assert after["x"] == 11


def test_late_arithmetic_exception_remains_eager():
    source = "xs = list(5 // (k - 4) for k in range(5))\nfirst = xs[0]"
    for tree in (ast.parse(source), normalize(ast.parse(source))):
        scope = {}
        with pytest.raises(ZeroDivisionError):
            exec(compile(tree, "<eager>", "exec"), scope)
        assert "xs" not in scope and "first" not in scope


APP = """\
import sys
def score(values):
    total = 0
    for value in values:
        total += value
    return total
n = int(sys.argv[1])
values = list((k * 13 + 4) % 37 for k in range(n))
print(score(values))
"""


def test_standalone_planner_reuses_eager_list_compiler():
    path = Path(__file__).resolve().parents[1] / "tools/_native_run.py"
    plan = runpy.run_path(str(path))["plan"]
    expected = plan(APP.replace("list((", "[(").replace("range(n))", "range(n)]"))
    assert expected and plan(APP) == expected


FILTERED = """\
import sys
n = int(sys.argv[1])
scale = int(sys.argv[2])
cutoff = int(sys.argv[3])
xs = list((x * scale + 3) % 12 for x in range(n) if x % 2 if x > cutoff)
print(sum(xs))
"""


@pytest.mark.parametrize("constructor", ["list", "tuple"])
def test_planner_binds_checked_inputs_and_closed_function_scalars(constructor):
    plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
    assert plan(FILTERED.replace("list(", constructor + "("))
    assert plan(f"""\
def f(n, scale):
    xs = {constructor}(x * scale for x in range(n) if x > 2)
    return sum(xs)
print(f(18, 7))
""")


@pytest.mark.parametrize("constructor", ["list", "tuple"])
@pytest.mark.parametrize("source", [APP, FILTERED])
def test_resident_materialization_and_guard_recovery(tmp_path, constructor, source):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to the portable executable")
    from recompyler.engine import NativeEngine

    app = tmp_path / "project.py"
    app.write_text(source.replace("list(", constructor + "("))
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), RECOMPYLER_CACHE=str(tmp_path / "plans"),
               PYTHONNOUSERSITE="1")
    # The source frontend can start the unfiltered program immediately.
    first, second = ("native", "reused") if source == APP else ("child", "native")
    with NativeEngine(launcher, env=env) as engine:
        for i, (arg, route) in enumerate([("5", first), ("14", second), ("-3", "reused"),
                                          ("1_0", "child"), ("307", "reused"), ("0", "reused")]):
            args = [arg] if source == APP else [arg, str(i - 4), str(2 * i - 1)]
            expected = subprocess.check_output([sys.executable, app, *args], env=env, timeout=15)
            result = engine.run(app, args, timeout=15)
            assert result.route == route and result.returncode == 0, result
            assert result.stdout == expected and not result.stderr, result

"""Closed function lifting must respect lexical scope and call-time capture."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
CAPTURE = """\
def compute(n):
    scale = 3
    def step(x): return x * scale + n
    first = step(2)
    scale += 4
    return first + step(3)
print(compute(11))
"""
SIBLING = """\
def compute(seed):
    def offset(x): return x - seed
    def scale(x): return offset(x) * 2
    return scale(13) + offset(23)
print(compute(4))
"""
MULTILEVEL = """\
def outer(a):
    def middle(b):
        def last(c): return a * b - c
        return last(7)
    return middle(8)
print(outer(13))
"""
FACTORY = """\
def factory(a):
    def score(n):
        total = a
        for i in range(n):
            total += i * i
        return total
    return score
print(factory(12)(10))
"""
UNUSED = """\
def outer(n):
    def score(n):
        total = 0
        for i in n:
            total += i + 3
        return total
    return score(n)
print(outer(list(range(37))))
"""
CASES = [
    CAPTURE, SIBLING, MULTILEVEL, FACTORY, UNUSED,
    CAPTURE.replace("step(2)", "step(x=2)"),
    SIBLING.replace("offset(x) *", "offset(x=x) *"),
    FACTORY.replace("factory(12)(10)", "factory(a=12)(10)"),
    FACTORY.replace("factory(12)(10)", "factory(a=12)(n=10)"),
]


def normalize(tree, **opts):
    from recompyler._native_closures import normalize
    return normalize(tree, **opts)


def execute(tree, capsys):
    exec(compile(tree, "<case>", "exec"), {})
    return capsys.readouterr().out


@pytest.mark.parametrize("source", CASES + [
    CAPTURE.replace("def compute", "_rp_closure_0 = 2\ndef compute"),
    SIBLING.replace("def offset(x): return x - seed\n    def scale(x): return offset(x) * 2",
                    "def scale(x): return offset(x) * 2\n    def offset(x): return x - seed"),
    FACTORY.replace("factory(12)(10)", "factory(7)(10) + factory(2)(12)"),
    MULTILEVEL.replace("middle(b)", "middle(b, /)"),
    """\
def indirect(base):
    def local(x): return factory(base)(x)
    return local(12)
""" + FACTORY + "print(indirect(4))\n",
    """\
def adjust(x):
    def recurse(n):
        if n == 0: return x
        return recurse(n - 1) + n
    return recurse(7)
print(adjust(6))
""",
])
def test_lifting_preserves_values_and_source(source, capsys):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    lifted = normalize(tree)
    assert lifted and lifted is not tree
    assert ast.dump(tree, include_attributes=True) == before
    assert execute(tree, capsys) == execute(lifted, capsys)
    assert all(fn in lifted.body for fn in ast.walk(lifted) if isinstance(fn, ast.FunctionDef))


@pytest.mark.parametrize("source", [
    CAPTURE.replace("scale = 3", "if n > 1: scale = 3"),
    CAPTURE.replace("scale = 3", "pass"),
    CAPTURE.replace("first = step(2)", "del scale\n    first = step(2)"),
    CAPTURE.replace("scale = 3", "scale = step(3)"),
    CAPTURE.replace("def step", "alias = step\n    def step"),
    CAPTURE.replace("def step", "@print\n    def step"),
    CAPTURE.replace("step(x)", "step(x=42)"),
    CAPTURE.replace("step(x)", "step(*x)"),
    CAPTURE.replace("step(x):", "step(x):\n        nonlocal n\n       "),
    CAPTURE.replace("step(2)", "step(2, 3)"),
    CAPTURE.replace("step(2)", "step(x=2, scale=4)"),
    CAPTURE.replace("step(x)", "step(x, /)").replace("step(2)", "step(x=2)"),
    CAPTURE.replace("step(2)", "step(2, x=3)"),
    CAPTURE.replace("step(2)", "step"),
    CAPTURE.replace("scale += 4", "step = compute"),
    CAPTURE.replace("def step(x):", "if n:\n        def step(x):"),
    SIBLING.replace("scale(x): return offset(x)", "scale(seed): return offset(seed)"),
    FACTORY.replace("factory(12)(10)", "factory(12)"),
    FACTORY + "also = factory\n",
    FACTORY.replace("factory(12)(10)", "factory(a=12)(a=10)"),
    FACTORY.replace("factory(12)(10)", "factory(n=12)(n=10)"),
    FACTORY.replace("return score", "print(9)\n    return score"),
    FACTORY + "def caller(factory): return factory(4)(3)\n",
    FACTORY + "factory = print\n",
    SIBLING.replace("def offset", "seed = scale(5)\n    def offset"),
    SIBLING.replace("compute(seed)", "compute(start)").replace(
        "return scale(13)", "seed = scale(start)\n    return scale(13)"),
    CAPTURE.replace("first = step(2)", "first = [step(i) for i in range(4)][0]"),
    CAPTURE.replace("scale = 3", "pass").replace("scale += 4", "scale = 4"),
])
def test_unknown_binding_timing_or_escape_declines(source):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    assert normalize(tree) is None
    assert ast.dump(tree, include_attributes=True) == before


def test_factory_requires_all_callers_in_view():
    assert normalize(ast.parse(FACTORY), factories=False) is None
    assert normalize(ast.parse(SIBLING), factories=False)


@pytest.mark.parametrize("call", ["factory(observe(3))(observe(0))", "factory(a=observe(3))(n=observe(0))"])
def test_factory_arguments_keep_order_and_exception_timing(capsys, call):
    tree = ast.parse("""\
def observe(n):
    print(n)
    return 1 // n
""" + FACTORY.replace("factory(12)(10)", call))
    lifted = normalize(tree)
    assert lifted is not None
    for module in (tree, lifted):
        with pytest.raises(ZeroDivisionError):
            execute(module, capsys)
        assert capsys.readouterr().out == "3\n0\n"


@pytest.mark.parametrize("source", CASES)
def test_integrated_plan(source):
    plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
    assert plan(source)


@pytest.mark.parametrize("source", CASES)
def test_resident_closures(source, tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    from recompyler.engine import NativeEngine

    app = tmp_path / "closure.py"
    app.write_text(source, encoding="utf8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")
    expected = subprocess.check_output([sys.executable, app], env=env)
    with NativeEngine(launcher, env=env) as worker:
        for route in ("child", "native", "reused"):
            result = worker.run(app)
            assert result.route == route and result.returncode == 0, result
            assert result.stdout == expected and not result.stderr

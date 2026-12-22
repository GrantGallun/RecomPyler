"""Check whole-program eligibility before loading or calling the compiler."""
import ast
from pathlib import Path
import runpy
import subprocess
import sys

import pytest
from test_native_run import launch


ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("source, expected", [
    ("x = 4\nprint(x + 1)", 1),
    ("def report(): print(2)\nreport()", 1),
    ("def square(x): return x * x\nprint(square(4))", 1),
    ("def f(x, unused): return x\nn = 2\nprint(f(n, 0))", 2),
])
def test_compile_once_per_required_tree(source, expected, monkeypatch):
    calls = []

    def record(tree, *a, **kw):
        calls.append(tree)
        return compile(tree, *a, **kw)

    monkeypatch.setitem(plan.__globals__, "compile", record)
    assert plan(source)
    assert len(calls) == expected


@pytest.mark.parametrize("source", [
    "def report(x, x): print(x)\nreport()",
    "def bad(x, x): return x\nprint(2)",
    "print(1, sep='!', sep='?')",
    "try:\n    continue\nfinally: pass\nprint(1)",
])
def test_invalid_module_never_repaired_by_driver(source):
    with pytest.raises((SyntaxError, ValueError)):
        plan(source)


def test_reject_unresolved_operands_without_loading_stencil_compiler():
    sources = [
        "def f(x): return unsupported(x)\nprint(f(3))",
        "def f(x): return x.unknown()\nprint(f(3))",
        "def f(x): return x\nprint(f(3,4))",
        "class A:\n    def __init__(self, n): self.n = n\n"
        "    def read(self): return invalid(self.n)\nprint(A(3).read())",
        "class A:\n    def __init__(self, n): self.n = n\nprint(missing(A(2)))",
    ]
    script = f"""
import sys
sys.path[:0] = {[str(ROOT / 'src'), str(ROOT / 'tools')]!r}
from _native_run import plan
for source in {sources!r}:
    assert plan(source) is None
    assert 'recompyler._stencil_compile' not in sys.modules, source
assert plan("def f(x): return sum(range(x))\\nprint(f(3))")
"""
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script], check=True)


def test_entry_replacement_uses_wrapper_code():
    # The original entry and the wrapper have the same name and arity.
    assert plan("def report(): print(2)\nreport()") == plan("print(2)")


@pytest.mark.parametrize("value", [
    "[1, {}, 3]", "[{1: 3}, 4] * 2", "2 * [1, b'first']",
    "[1, {2}] + [4]", "[1, 'x']", "[2j, 4.]",
])
def test_impossible_list_field_skips_compilation(value, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unsupported element should decline before code generation")

    # The inexpensive rejection must agree with the actual backend even
    # if future changes add another representation for these elements.
    source = f"items = {value}\nprint(len(items))"
    tree = ast.parse(source)
    facts = plan.__globals__["_PlanFacts"](tree)
    assert facts.unsupported_list
    facts.unsupported_list = False
    assert plan.__globals__["_plan_tree"](tree, facts) is None

    monkeypatch.setitem(plan.__globals__, "compile", unexpected)
    # Dictionary and set literals can also take the independent closed
    # program path. The ordinary list representation still declines them.
    if facts.kinds.isdisjoint((ast.Dict, ast.Set)):
        assert plan(source) is None
    else:
        closed = plan.__globals__["_closed_script"](tree)
        assert closed and plan(source) == closed


@pytest.mark.parametrize("value,length", [
    ("[1, {}, 3]", 3), ("[{1: 3}, 4] * 2", 4), ("[1, {2}] + [4]", 3),
])
def test_closed_list_length_without_ordinary_list_fields(launch, value, length):
    source = f"items = {value}\nprint(len(items))"
    for bare, mode in [(False, b"native-cold"), (True, b"native-run")]:
        result = launch(source if not bare else None, bare=bare)
        assert result.returncode == 0 and result.stdout.strip() == str(length).encode()
        assert b"mode=" + mode in result.stderr


@pytest.mark.parametrize("source", [
    "if False: x = [1, {}]\nprint(3)",
    "def unused(): x = [{1: 2}]\nprint(3)",
    "x = [len('a'), 2]\nprint(x)",
    "x = [1, 2.0, False]\nprint(x)",
    "x = [None, [1, 2]]\nprint(x[1])",
])
def test_nested_or_representable_literals_reach_compiler(source):
    assert plan(source)


def test_early_decline_still_records_unreachable_dependency():
    tree = ast.parse("x = [{}]\nif False: import private_module")
    facts = plan.__globals__["_PlanFacts"](tree)
    assert facts.unsupported_list and facts.local_imports

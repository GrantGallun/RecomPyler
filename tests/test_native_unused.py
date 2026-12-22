"""No repeated code generation for unchanged declarations or guaranteed failures."""
import ast
from hashlib import sha256
from pathlib import Path
import runpy

import pytest


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("source, compiles", [
    ("x = 4\ndef twice(n): return n*2\nprint(twice(x))", 1),
    ("def total(xs): return sum(xs)\nx = list(i*2 for i in range(5))\nprint(total(x))", 1),
    ("x = list(i for i in range(5))\ndef size(xs): return len(xs)\nprint(size(x))", 1),
    ("x = 2\nclass Shift:\n    def __init__(self, i): self.i = i\nprint(Shift(x).i)", 1),
    ("def bump(i): return i+1\nif __name__ == '__main__':\n    x = 4\n"
     "    def twice(n): return n*2\n    print(bump(twice(x)))", 2),
    ("x = 4\ndef twice(n): return n*x\nprint(twice(2))", 2),
    ("x = [1,2]\ndef at(i): return x[i]\nprint(at(0))", 2),
    ("def f(n): return sum(list(i for i in range(n)))\nprint(f(5))", 2),
    ("x = 4\ndef f(n, unused): return n\nprint(f(x, 0))", 2),
])
def test_compile_original_with_entry_only_when_declarations_survive(source, compiles, monkeypatch):
    calls = []

    def record(tree, *args, **kwargs):
        calls.append(tree)
        return compile(tree, *args, **kwargs)

    monkeypatch.setitem(plan.__globals__, "compile", record)
    tree = ast.parse(source)
    original = ast.dump(tree, include_attributes=True)
    assert plan.__globals__["_plan_tree"](tree)
    assert len(calls) == compiles
    assert calls[0].body[:len(tree.body)] == tree.body
    assert ast.dump(tree, include_attributes=True) == original


@pytest.mark.parametrize("source", [
    "x = 4\ndef f(i,i): return i\nprint(f(x, x))",
    "x = list(i for i in range(5))\nprint(x, sep=' ', sep='!')",
    "import os\nx = list(i for i in range(5))\nprint(x, sep=' ', sep='!')",
    "x = 4\ndef f(i,i): return i\nprint(f(x, x), flush=True)",
    "x = 1 // 0\nprint(x, sep=' ', sep='!')",
])
def test_original_still_validated(source):
    with pytest.raises(SyntaxError):
        plan(source)


@pytest.mark.parametrize("source", [
    "print(1 // 0)", "x = 4 % 0\nprint(x)", "print(1)\nprint(1 / 0.0)",
    "print([2, 3][2])", "print([2, 3][-3])", "print(-1 / -0.0)",
])
def test_constant_failure_skips_lowering(source, monkeypatch):
    from recompyler import _stencil_compile

    def unexpected(*args, **kwargs):
        pytest.fail("the driver cannot finish on any inputs")

    monkeypatch.setattr(_stencil_compile, "compile_print_entry", unexpected)
    assert plan(source) is None


@pytest.mark.parametrize("source", [
    "print(1 // 0 if False else 2)",
    "print(3 or 1 // 0)",
    "def unused(): return 1 // 0\nprint(3)",
    "print([1, 2][-2])", "print([1, 2][1])",
    "import sys\nn = int(sys.argv[1])\nprint(3 // n)",
    "import sys\nn = int(sys.argv[1])\nprint([1, 2][n])",
    "import sys\nn = int(sys.argv[1])\nprint(1 // 0 if n else 3)",
])
def test_possible_success_keeps_plan(source):
    assert plan(source)


def test_literal_guards_do_not_assume_string_arithmetic_or_fixed_unpacking():
    failure = plan.__globals__["_literal_failure"]
    for expression in ("'%d' % 0", "[*items][2]", "(1, *items)[-3]", "[2][-0]"):
        assert not failure(ast.parse(expression, mode="eval").body)


def test_only_closed_literal_failure_can_publish_a_negative(tmp_path, monkeypatch):
    from recompyler import _stencil_cache

    class Adapter:
        def run_cache_build(self):
            return True

    published = []

    def publish(adapter, path, key, payload, *, retain):
        published.append((key, payload, retain))
        return True

    monkeypatch.setattr(_stencil_cache, "_publish_recipe", publish)
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path))
    monkeypatch.delenv("PYTHONNOUSERSITE", raising=False)
    source = b"x = 1 // 0\nprint(x)"
    script = tmp_path / "app.py"
    prepare = plan.__globals__["prepare"]
    script.write_bytes(source + b"\nif False: import rp_unresolved")
    assert not prepare(Adapter(), script, b"abi", [])
    assert not published
    script.write_bytes(source)
    assert not prepare(Adapter(), script, b"abi", [])
    assert published == [(sha256(b"abi" + source).digest(), b"\0", None)]

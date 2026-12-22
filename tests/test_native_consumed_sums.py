"""Fresh integer producers consumed by an unshadowed sum."""
import ast
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import sys

import pytest

from recompyler._native_reductions import normalize
from test_native_opcode_worker import worker


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


def source(body):
    return ("import sys\ndef emit(n):\n    " + body.replace("\n", "\n    ") +
            "\nprint(sum(emit(int(sys.argv[1]))))\n")


def result(tree):
    with redirect_stdout(StringIO()) as output:
        exec(compile(tree, "source", "exec"), {"__name__": "__main__"})
    return output.getvalue()


MULTIPLE = """for i in range(n):
    if i % 4 == 1: continue
    yield i
    if i == 6: return
    yield 2*i + 1"""


@pytest.mark.parametrize("body", [
    MULTIPLE,
    "for i in range(n):\n    if i==11: break\n    a=i-3\n    yield a*a",
    "yield from (x*x for x in range(n) if x%5)",
    "yield from range(n-1, -1, -2)",
    "return (n+3 for n in range(n) if n%3)",
    "return (i*j for i in range(n) for j in range(i) if j%2)",
    "for i in range(n):\n    if i: yield 100 // i",
    "for _fold0 in range(n):\n    yield _fold0+1",
])
def test_immediate_sum_preserves_order_and_binding(monkeypatch, body):
    text = source(body)
    tree = ast.parse(text)
    before = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate and plan(text)
    assert not any(isinstance(n, (ast.Yield, ast.YieldFrom, ast.GeneratorExp)) for n in ast.walk(candidate))
    assert ast.dump(tree, include_attributes=True) == before
    for stop in (-1, 0, 1, 6, 7, 17):
        monkeypatch.setattr(sys, "argv", ["case.py", str(stop)])
        assert result(tree) == result(candidate)


def test_nested_consumption_precedes_target_renaming():
    text = """def units(n):
    for x in range(n):
        yield x+1
def total(n):
    return sum(sum(units(k)) for k in range(n))
print(total(7))
"""
    tree = ast.parse(text)
    assert result(normalize(tree)) == result(tree) == "56\n"
    assert plan(text)


@pytest.mark.parametrize("body", [
    "yield", "x = yield n", "yield from other(n)", "yield 1.25", "yield n/2",
    "try:\n    yield n\nfinally:\n    n = 0", "yield n\nreturn n",
    "for x in range(n):\n    yield next(iter(()))",
])
def test_unsupported_suspension_or_arithmetic(body):
    assert normalize(ast.parse(source(body))) is None


@pytest.mark.parametrize("suffix", [
    "print(emit(2))", "print(sum(emit(3), 1))", "print(sum(emit(3))+next(emit(2)))",
    "print(sum(emit(3)) + int(emit is emit))", "a=emit(2)\nprint(sum(a))",
    "def g(emit): return sum(emit(3))\nprint(sum(emit(4)))",
    "def g(sum): return sum(emit(3))\nprint(g(1))",
    "def g():\n    v = emit(4)\n    return sum(v)+sum(v)\nprint(g())",
])
def test_private_stream_must_be_exhausted_once(suffix):
    text = source(MULTIPLE).split("print(")[0] + suffix
    assert normalize(ast.parse(text)) is None


def test_worker_guard_then_reuse(worker, tmp_path):
    engine, _ = worker
    script = tmp_path / "emit.py"
    script.write_text(source("for i in range(n):\n    yield 20 // (i-6)"))
    for n, route in ((1, "child"), (6, "native"), (7, "child"), (4, "reused")):
        r = engine.run(script, [str(n)], timeout=15)
        assert r.route == route
        if n == 7:
            assert r.returncode == 1 and not r.stdout and r.stderr.count(b"ZeroDivisionError:") == 1
        else:
            assert not r.returncode and not r.stderr
            assert int(r.stdout) == sum(20 // (i-6) for i in range(n))

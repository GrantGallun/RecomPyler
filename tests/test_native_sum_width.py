"""Output-only carry propagation for dynamic private producers."""
import ast
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import sys

import pytest

from recompyler._native_driver import WIDE_INTEGER
from recompyler._native_reductions import normalize
from recompyler._native_wide import BASE
from test_native_opcode_worker import worker


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
SOURCE = """import sys
def values(n, k):
    for i in range(n):
        yield k-i
print(sum(values(int(sys.argv[1]), int(sys.argv[2]))))
"""


def capture(tree):
    def render(pair):
        high, low = pair
        assert 0 <= low < BASE
        return high * BASE + low

    with redirect_stdout(StringIO()) as stream:
        exec(compile(tree, "stream", "exec"), {WIDE_INTEGER: render})
    return stream.getvalue()


@pytest.mark.parametrize("n,k", [
    (0, 1), (4, 2**62-1), (4, 2**62), (4, -(2**62)), (4, -(2**62)+1),
    (5, 2**63-1), (3, -2**63+3), (100, -999999999), (2, 0), (100, 50),
])
@pytest.mark.parametrize("body", [
    "for i in range(n):\n        yield k-i",
    "return (k-i for i in range(n) if i%3)",
    "for i in range(n):\n        yield k-i\n        yield i-k",
])
def test_output_carry_matches_python(monkeypatch, n, k, body):
    text = SOURCE.replace("for i in range(n):\n        yield k-i", body)
    monkeypatch.setattr(sys, "argv", ["case.py", str(n), str(k)])
    tree = ast.parse(text)
    old = ast.dump(tree, include_attributes=True)
    alternatives = []
    narrow = normalize(tree, alternatives=alternatives)
    wide, = alternatives
    assert ast.dump(tree, include_attributes=True) == old
    assert capture(tree) == capture(narrow) == capture(wide)
    assert plan(text)


@pytest.mark.parametrize("text", [
    SOURCE.replace("yield k-i", "if i: return\n        yield k-i"),
    SOURCE.replace("print(sum(", "print(1+sum("),
    SOURCE.replace("print(sum(", "print(sum(values(2, 3)) + sum("),
    SOURCE.replace("yield k-i", "abs = i\n        yield k-i"),
    SOURCE.replace("int(sys.argv[1]), int(sys.argv[2])", "3, 4"),
])
def test_only_exclusive_direct_output_can_change_representation(text):
    alternatives = []
    normalize(ast.parse(text), alternatives=alternatives)
    assert not alternatives


def test_worker_exact_total_and_term_overflow(worker, tmp_path):
    engine, _ = worker
    path = tmp_path / "total.py"
    path.write_text(SOURCE)
    for n, k, route in [(1, 1, "child"), (8, 2**62, "native"), (8, -2**62, "reused"),
                        (4, -2**63, "child"), (3, 2**63-1, "reused")]:
        r = engine.run(path, [str(n), str(k)], timeout=15)
        assert r.route == route and not r.returncode and not r.stderr
        assert int(r.stdout) == sum(k-i for i in range(n))

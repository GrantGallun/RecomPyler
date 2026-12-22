"""Only final, owned numeric sequences may reach the launcher formatter."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
CHAIN = """\
def outer(numbers):
    return change(numbers)
def change(items):
    items.append(-2)
    return items
xs = list(range(n))
print(outer(xs))
"""
SNAPSHOT = """\
xs = [i * -0.25 for i in range(n)]
saved = tuple(xs)
alias = xs
alias.append(44.0)
print(saved)
"""
BOUNDARY = """\
xs = [0] * n
xs[-1] = int(sys.argv[2])
print(xs)
"""
PREFIX = "import sys\nn = int(sys.argv[1])\n"


@pytest.mark.parametrize("source, tag", [
    ("xs = [0] * n\nxs[0] = True\nprint(xs)", 160),
    ("print([])", 150), ("print([n])", 150), (CHAIN, 150),
    ("print([i*0.5 for i in range(n)])", 151),
    ("print(tuple(range(n))*2)", 152), (SNAPSHOT, 153),
])
def test_terminal_descriptor_has_container_and_element_kind(source, tag):
    payload = plan(PREFIX + source)
    assert payload and payload[-2] == tag


@pytest.mark.parametrize("source", [
    "print([n, object()])", "print([n, sys.argv[1]])", "print(sys.argv[1])",
    "xs = [0] * n\nxs[0] = object()\nprint(xs)",
    "xs = list(range(n))\nprint(xs, xs.pop(), sys.argv[1])",
    "xs = list(range(n))\nprint(xs[::-1])",
])
def test_no_borrowed_untyped_or_observable_result(source):
    assert plan(PREFIX + source) is None


@pytest.mark.parametrize("expr", ["data", "data * 3"])
def test_array_typecode_is_not_a_list(expr):
    assert plan("from array import array\ndata = array('q', [2] * 4)\nprint(" + expr + ")") is None


@pytest.mark.parametrize("source", [CHAIN, SNAPSHOT, BOUNDARY,
                                  "print(tuple(range(n)))", "print([-0.0, 1e20, 5e-324])"])
def test_sequence_output_is_atomic_and_request_local(tmp_path, source):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "sequence.py"
    path.write_text(PREFIX + source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    cases = [(7, 1, "child"), (1, 2, "native"), (80, 3, "reused")]
    if source == BOUNDARY:
        # Cross the inline buffer, then exercise exactly 65535 printable
        # bytes, one byte too many, recovery and an exception.
        cases.extend([(1535, 100, "reused"), (1535, 1000, "reused"),
                      (5000, 0, "reused"), (21845, 0, "reused"),
                      (21845, 10, "child"), (1535, 1000, "reused"), (0, 0, "child")])
    else:
        cases.append((0, 0, "reused"))
    cases.append((4, -7, "reused"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for n, last, route in cases:
            args = [str(n), str(last)]
            expected = subprocess.run([sys.executable, "-B", path, *args], env=env,
                                      capture_output=True, timeout=20)
            result = engine.run(path, args, timeout=20)
            assert result.route == route, result
            assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
            if expected.returncode:
                assert result.stderr.splitlines()[-1] == expected.stderr.splitlines()[-1]
            else:
                assert not result.stderr

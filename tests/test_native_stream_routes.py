"""A closed callback and a direct call must agree on binding and execution."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = """\
import sys
def f(x):
    return x * 3 - 1
"""
CALL = "\nprint(run(int(sys.argv[1])))"


@pytest.mark.parametrize("expr", [
    "sum(map(f, range(n)))",
    "sum(map(f, filter(None, range(n, 0, -1))))",
    "sum(map(lambda x: x + 7, range(1, n, 3)))",
    "sum(f(x) for x in range(1, n, 3))",
    "sum(map(abs, list(range(-n, n))))",
    "sum(filter(None, range(n)))",
    "max(filter(lambda x: x % 2, range(n)))",
    "sum([x ** 3 for x in range(n)])",
    "sum(x ** 5 for x in range(n))",
    "sum(map(lambda x: x ** 4, range(n)))",
])
def test_single_consumer(expr):
    assert plan(PREFIX + f"def run(n): return {expr}" + CALL)


@pytest.mark.parametrize("source", [
    "xs = map(f, range(n))\n    return sum(xs) + sum(xs)",
    "xs = filter(None, range(n))\n    ys = xs\n    return sum(xs) + sum(ys)",
    "return sum(map(f, range(n), range(n)))",
    "return sum(map(None, range(n)))",
    "return sum(map(lambda x, y: x + y, range(n)))",
    "return sum(filter(lambda x, y: x + y, range(n)))",
])
def test_escaped_or_unbound_callback(source):
    assert plan(PREFIX + "def run(n):\n    " + source + CALL) is None


@pytest.mark.parametrize("signature", ["x, y", "x, *, y", "*x", "x, **kw"])
def test_invalid_or_variable_callback_signature(signature):
    assert plan(PREFIX.replace("f(x)", f"f({signature})")
                + "def run(n): return sum(map(f, range(n)))" + CALL) is None


def test_shared_power_fallback_and_recovery(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "power.py"
    path.write_text("import sys\nprint(int(sys.argv[1]) ** int(sys.argv[2]))\n")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    cases = [
        (2, 4, "child"), (-3, 5, "native"), (0, 0, "reused"), (-2, 63, "reused"),
        (2, 63, "child"), (3, -1, "child"), (0, -1, "child"), (1, 10000, "reused"),
        (-1, 9999, "reused"), (-(2**63), 1, "reused"), (-(2**63), 2, "child"),
        (7, 11, "reused"),
    ]
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for base, exp, route in cases:
            args = [str(base), str(exp)]
            expected = subprocess.run([sys.executable, "-B", path, *args], env=env,
                                      capture_output=True, timeout=20)
            result = engine.run(path, args, timeout=20)
            assert result.route == route, (args, result)
            assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
            assert result.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]

"""A predicate can be a value as well as a branch condition."""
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
def test(x):
    return x % 3 == 1
def compute(n):
    """
END = "\nprint(compute(int(sys.argv[1])))"
BODIES = [
    "return sum(map(test, range(n)))",
    "return sum(test(x) for x in range(n))",
    "return any(test(x) for x in range(n))",
    "return all(x < 19 and x != 4 for x in range(n))",
    "return any([test(x) for x in range(n)])",
    "return min(test(x) for x in range(n))",
    "return [x < 4 or x > 7 for x in range(n)]",
    "return tuple([not test(x) for x in range(n)])",
    "return sum([test(x) for x in range(n)][::-2])",
    "return sum(map(bool, range(n)))",
    "return (test(n) is True, test(n) == 1, n is test(n))",
    "return (n < 5) ^ (n == 0)",
    "return (n > 0) + (n < 8)",
    "flag = test(n)\n    return flag if n else not flag",
    "a = [False] * n\n    b = a\n    b[0] = n < 5\n    return a",
    "a = []\n    for i in range(n):\n        a.append(test(i))\n    return a",
    "a = [test(n), False]\n    b = tuple(a)\n    a.append(n > 2)\n    return [b, a, a.pop()]",
    "return any(3 // (3 - x) > 0 for x in range(n))",
    "return any([3 // (3 - x) > 0 for x in range(n - 6)])",
    "return not not (n - 3)",
    "return n or 7",
    "return 1 < n < 10",
    "return sum(not not x for x in range(n))",
    "a = [n]\n    flag = not not a\n    a.clear()\n    return flag",
    "a = [False] * n\n    a[0] = 1\n    return a",
    "a = [True, False]\n    a.append(0)\n    return a",
    "a = [i == 1 for i in range(n)]\n    a[0] = 0.0\n    return a",
]


@pytest.mark.parametrize("body", BODIES)
def test_boolean_values(body):
    assert plan(PREFIX + body + END)


@pytest.mark.parametrize("body", [
    "return test(n) or n",
])
def test_different_observable_types_decline(body):
    assert plan(PREFIX + body + END) is None


def test_shadowed_reducer():
    assert plan(PREFIX.replace("def test", "def any(seq): return False\ndef test")
                + "return any(test(x) for x in range(n))" + END) is None


def test_predicate_execution(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, body in enumerate(BODIES):
            path = tmp_path / f"predicate{i}.py"
            path.write_text(PREFIX + body + END)
            for n in (7, 9, 3, 0, -2, 1, 14, 8):
                args = [str(n)]
                expected = subprocess.run([sys.executable, "-B", path, *args], env=env,
                                          capture_output=True, timeout=20)
                result = engine.run(path, args, timeout=20)
                assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout), (body, n)
                assert result.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
                if n in (9, 8):
                    assert result.route == ("native" if n == 9 else "reused"), (body, n, result)


@pytest.mark.parametrize("body", [
    "return any([9 // (3 - x) > 0 for x in range(n)])",
    "return all([9 // (3 - x) < 0 for x in range(n)])",
    "return any(map(abs, [9 // (3 - x) for x in range(n)]))",
    "for x in [9 // (3 - i) for i in range(n)]:\n        if x: break\n    return 12",
])
def test_eager_fallback_visits_late_exceptions(tmp_path, body):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "eager.py"
    path.write_text(PREFIX + body + END)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    for mode in ([], ["--native"]):
        for n in ("3", "6", "0", "5"):
            ref = subprocess.run([sys.executable, "-B", path, n], env=env, capture_output=True, timeout=20)
            r = subprocess.run([launcher, "run", *mode, path, n], env=env, capture_output=True, timeout=20)
            assert (r.returncode, r.stdout) == (ref.returncode, ref.stdout)
            assert r.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]

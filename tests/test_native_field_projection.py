"""Runtime row selection snapshots numbers and keeps the selected list alive."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = "import sys\nn = int(sys.argv[1])\n"
PAIR = "a = [9007199254740993, n, False]\nb = [-0.0, True]\n"
ROWS = PAIR + "rows = ((n, a), (-0.0, b), (True, a))\n"
CASES = [
    PAIR + "r = (a, b, a)[n]\nprint(r is a, r is b, r[-1], r)",
    PAIR + "r = [a, b][n]\nr.insert(0, -0.0)\nprint(r.pop(), a, b)",
    "r = ([9007199254740993, False], [-0.0, n])[n]\nprint(r[n], r)",
    "def pick(k, x, y):\n    if k: return x\n    return y\n" +
    PAIR + "r = pick(n, a, b)\nr.append(n)\nprint(r is a, a, b)",
    ROWS + "row = rows[n]\nprint(row, row[1] is a, row[0])",
    ROWS + "value, owner = rows[n]\nowner[0] = value\nprint(owner is b, a, b)",
    ROWS + "for j in range(3):\n    r = rows[j]\n    r[1].append(r[0])\nprint(a, b)",
    "def choose(rows, i): return rows[i]\n" +
    ROWS + "r = choose(rows, n)\nr[1].append(r[0])\nprint(a,b,r)",
    "def edit(r):\n    r[1][0] = r[0]\n    return r\n" +
    ROWS + "r = rows[n]\nprint(r)\nprint(edit(r), a, b)",
    "rows = ((9007199254740993, False), (-0.0, True))\nprint(rows[n][n], rows[n])",
    "rows = ((n, -0.0), (True, 9007199254740993))\nprint(rows[n][n], rows[n])",
    "x = n if n else -0.0\nrows = ((x, n), (True, 4.25))\nprint(rows[n][n], rows[n])",
    PAIR + "rows = (((a, n), True), ((b, False), -0.0))\nr = rows[n]\nprint(r[0], r[1])",
    PAIR + "print(a)\nprint((a, b)[n][n])",
    PAIR + "i, j, k = a\nprint(i, j, k, a[::-1], tuple(b))",
]


@pytest.mark.parametrize("body", CASES)
def test_field_plan(body):
    assert plan(PREFIX + body)


@pytest.mark.parametrize("body", [
    "print(((a, n), (True, b))[n])",
    "print(((a, n), (b,))[n])",
    "r = ((a, n), (b, False))[n]\nr[0] = a\nprint(r)",
    "r = (a, b)[n]\nr[0] = r\nprint(r)",
    "r = (a, b)[n]\nr.append(object())\nprint(r)",
])
def test_unsupported_layouts_decline(body):
    assert plan(PREFIX + PAIR + body) is None


def test_row_surviving_repeated_selection_declines():
    assert plan(PREFIX + ROWS + """\
for j in range(3):
    r = rows[j]
    if j == 0:
        saved = r
print(saved)
""") is None


def test_projected_fields_match_python(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for i, body in enumerate(CASES):
            path = tmp_path / f"projection{i}.py"
            path.write_text(PREFIX + body)
            for j, arg in enumerate(("0", "1", "-1", "2", "-3", "8", "0")):
                expected = subprocess.run([sys.executable, "-B", path, arg], env=env,
                                          capture_output=True, timeout=20)
                actual = worker.run(path, [arg], timeout=20)
                details = body, arg, actual
                assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout), details
                assert actual.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:], details
                route = "child" if not j or expected.returncode else "native" if j == 1 else "reused"
                assert actual.route == route, details

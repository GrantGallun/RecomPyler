"""Closed numeric owner choices preserve identity, width and mutation order."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = "import sys\nn = int(sys.argv[1])\n"
PAIR = "a = [9007199254740993, n]\nb = [-0.0, 0.25]\n"
CASES = [
    PAIR + "rows = (a,b,a)\nr = rows[n]\nprint(r is a, r is b, r[-1], r, len(r))",
    PAIR + "rows = [a,b]\nr = rows[n%2]\nr[-1] = False\nprint(a, b, r is b)",
    PAIR + "rows = [a,b]\nr = rows[n%2]\nr.insert(1,True)\nprint(r.pop(-1),a,b)",
    PAIR + "r = a if n%2 else b\nr.append(True)\nprint(a,b,r is a)",
    PAIR + "if n%2:\n    r = b\nelse:\n    r = a\nprint(r.pop(), r is a, a,b)",
    "def pick(k, x, y):\n    if k: return x\n    return y\n" +
    PAIR + "r = pick(n%2,b,a)\nr.append(-0.0)\nprint(a,b,r is b)",
    PAIR + "rows = (a,b)\nr = rows[n%2]\nu = r.copy()\nr.clear()\nprint(a,b,u)",
    PAIR + "rows = (a,b)\nr = rows[n%2]\nprint(r)\nr.clear()\nprint(a,b)",
    PAIR + "rows = ((a,b),(b,a))\nr = rows[n%2]\nprint(r[0] is a, r[1][-1])",
    PAIR + "rows = (a,b)\nr = rows[n%2]\nprint(r.pop(0),r[0],r is a, a,b)",
    PAIR + "rows = (a,b)\nprint(a)\nprint(rows[n][-1])",
    PAIR + "rows = (a,b)\nr = rows[n%2]\nr[-1] += n\nprint(a,b)",
    "def combine(a,b):\n    s = 0\n    for x,y in zip(a,b):\n        s += x*y\n    return s\n"
    "a = list(range(n))\nb = [j if j%2 else j/4 for j in range(7)]\n"
    "rows = ((a,b),(a,a))\nr = rows[n%2]\nprint(combine(r[0],r[1]))",
    "a = [i if i%2 else i/2 for i in range(5)]\nb = [True, False]\n"
    "rows = (a,b)\nr = rows[n%2]\nprint(len(r), r.pop(0),r[-1],a,b)",
    "a = [i if i%2 else i/2 for i in range(6)]\nb = [True,False]\n"
    "rows = (a,b)\nr = rows[n%2]\nprint([x for x in r])",
    PAIR + "rows = (a,b)\nfor j in range(n+2):\n    r = rows[j%2]\n    r.append(False)\nprint(a,b)",
]


@pytest.mark.parametrize("body", CASES)
def test_selected_owner(body, tmp_path):
    source = PREFIX + body + "\n"
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "app.py"
    path.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for i, arg in enumerate(("0", "1", "0", "-1", "4", "-2", "9", "1", "0")):
            expected = subprocess.run([sys.executable, "-B", path, arg], env=env,
                                      capture_output=True, timeout=20)
            actual = worker.run(path, [arg], timeout=20)
            assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout)
            assert actual.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
            if not i or expected.returncode:
                assert actual.route == "child"
            else:
                assert actual.route == ("native" if i == 1 else "reused")


@pytest.mark.parametrize("body", [
    "print((a, (1,2))[n][0])",
    "print(((a,b),(b,))[n][0])",
    "r = [a,b][n]\nr.append(object())\nprint(a,b)",
    "r = (a,b)[n]\nr[0] = r\nprint(a,b)",
])
def test_unknown_or_incompatible_owner_declines(body):
    assert plan(PREFIX + PAIR + body) is None

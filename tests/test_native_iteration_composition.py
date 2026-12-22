"""Composition of nested owners, iteration scopes and private consumers."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
ROWS = """a = [[i, i + 1, i + 2] for i in range(4)]
b = n * a
"""
INDEX = """def reduce_rows(rows, indices):
    total = 0
    for row in rows:
        total += EXPR
    return total
"""
CASES = [
    ROWS + "print(len(b))",
    ROWS + "print(b[-1] is a[3])",
    ROWS + "a.append([11, 12])\nb[-1].append(7)\nprint(a)",
    ROWS + "for r in b: r[0] += 3\nprint(a)",
    ROWS + "a[0].clear()\nb[-1].insert(0, 7)\nprint(b[3])",
    ROWS + "print(sum(sum(r[-2:]) for r in b))",
    ROWS + "print(sum(sum(r[::-1]) for r in b))",
    ROWS + "print(sum(sum(r[n:-1:2]) for r in b))",
    "a = [[i] for i in range(n)]\nb = a * 7\na.append([18])\nprint(len(b))",
    "a = [tuple(j + i for j in range(5)) for i in range(n)]\nprint(sum(sum(r) for r in a))",
    "def f(v):\n    t = 0\n    for x in v: t += x\n    return t\nprint(f([i*.25 for i in range(n)]))",
    "def f(a,b):\n    s = 0\n    for x,y in zip(a,b): s -= x*y\n    return s\n"
    "print(f([i*.1 for i in range(n)], [2,3]))",
    "r = range(9, -4, n)\nprint(sum(r) + sum(r))",
    "r = range(n)\na = tuple(r)\nprint(list(r))",
    "r = range(n, 2, n)\nprint(n)",
    "print(len(set(i % 11 for i in range(n))))",
    "s = set(range(n))\ns.add(8)\nprint(len(s))",
    "s = set(i % 2 == 0 for i in range(n))\nprint(len(s))",
    "xs = bytes(i * n for i in range(5))\nprint(sum(xs[::-2]))",
    "xs = bytearray(range(n))\nprint(sum(xs[1:-1]))",
    "xs = bytes([n, 2, 3])\nprint(xs[0])",
] + [
    INDEX.replace("EXPR", expr) + ROWS + "print(reduce_rows(b, " + positions + "))"
    for expr in ("sum(row[i] for i in indices)", "len(set(row[i] % 2 for i in indices))")
    for positions in ("range(2, -1, -1)", "list(range(3))", "tuple(range(3))")
]


def script(body):
    return "import sys\nn = int(sys.argv[1])\n" + body + "\n"


@pytest.mark.parametrize("body", CASES)
def test_composed_program(body, tmp_path):
    source = script(body)
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "app.py"
    app.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for arg in ("1", "4", "3", "0", "-2", "257", "5"):
            ref = subprocess.run([sys.executable, "-B", app, arg], env=env,
                                 capture_output=True, timeout=20)
            got = worker.run(app, [arg], timeout=20)
            assert (got.returncode, got.stdout) == (ref.returncode, ref.stdout)
            assert got.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]
            if ref.returncode:
                assert got.route == "child"
            elif arg in ("3", "5"):
                assert got.route == "reused"


@pytest.mark.parametrize("body", [
    ROWS + "s = b[1][:]\na[0].append(9)\nprint(s)",
    ROWS + "s = b[1][:]\na[1][0] = 123\nprint(sum(s))",
    ROWS + "b[1][:][0] = 123\nprint(a)",
    ROWS + "b.append([4])\nprint(a)",
    ROWS + "for r in b: g = (i + r[0] for i in range(3))\nprint(sum(g))",
    "def f(a):\n    s=0\n    for x in a:\n        if x > 1: s+=x\n    return s\nprint(f([.5, .75]))",
    "print(bytes(range(n)))",
    "b = bytearray(range(n))\nb[0] = 258\nprint(sum(b))",
    "print(list(set(range(n))))",
    "print(len(set(i * 1.5 for i in range(n))))",
])
def test_unsupported_observations(body):
    assert plan(script(body)) is None

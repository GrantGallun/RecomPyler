"""Generalized driver inputs are bound on each call to a closed program."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
planner = runpy.run_path(str(ROOT / "tools/_native_run.py"))
plan = planner["plan"]

DIRECT = """\
import sys
def shift(x):
    return x * 2 + 1
print(shift(shift(int(sys.argv[1]))) + int(sys.argv[2]))
"""
BUILD = """\
import sys
def energy(values):
    total = 0
    for x in values:
        total += x * x
    return total
size = int(sys.argv[1]) + 1
print(energy(list(range(size))))
"""
TEXT = """\
if __name__ == "__main__":
    import sys
    total = 0
    for character in sys.argv[1]:
        total += ord(character)
    print(total + len(sys.argv[1]))
"""
OUTPUT = """\
import sys
def convert(x, scale):
    return x * scale
weight = float(sys.argv[1])
print('value', convert(weight, 0.25), weight)
"""
KEYWORDS = """\
import sys
def distance(a, /, b, c):
    return (a - b) * c
print(distance(int(sys.argv[1]), b=3, c=2))
"""
PERIODIC = """\
import sys
def shift(values):
    result = 1
    for item in values:
        result -= item
    return result
inputs = ([int(sys.argv[1]), -3], [7, 3], [11, 2])
for position in range(17):
    values = inputs[position % 3]
    print(shift(values))
"""
CASES = [(DIRECT, ("23", "400"), ("-51", "33")),
         (PERIODIC, ("712",), ("-327",)),
         (BUILD, ("13",), ("103",)),
         (TEXT, ("fish",), ("\U0001f30d \u00e9",)),
         (OUTPUT, ("-2.50",), ("4.5",)),
         (KEYWORDS, ("100",), ("-2",))]


@pytest.mark.parametrize("source,first,second", CASES)
def test_driver_accepts_closed_setup_and_expressions(source, first, second, capsys):
    binary = plan(source)
    assert binary and binary == plan(source.encode())
    assert capsys.readouterr().out == ""


def test_wrapper_does_not_mutate_source_tree_or_rebind_arguments():
    tree = ast.parse(TEXT)
    original = ast.dump(tree, include_attributes=True)
    from recompyler._native_driver import driver
    _, inputs, wrapper = driver(tree.body, set(), False, planner["_input"])
    assert ast.dump(tree, include_attributes=True) == original
    assert len(inputs) == len(wrapper.args.args) == 1


@pytest.mark.parametrize("source", [
    "print('first', flush=True)\nprint(2)",
    "import sys\nsys.argv[1] = '8'\nprint(int(sys.argv[1]))",
    "import sys\nx = sys.argv\nprint(len(x))",
    "import sys\nint = float\nprint(int(sys.argv[1]))",
    "import sys\nsys = 1\nprint(int(sys.argv[1]))",
    "import sys\nprint(int(sys.argv[0]))",
    "import sys\nprint(int(sys.argv[17]))",
    "import sys\nprint(int(sys.argv[1], 16))",
    "import sys\nprint(int(sys.argv[1]) + __rp_arg_0)",
    "m = m + 1\nprint(m)",
    "def calc(x): return x + 1\ncalc = 9\nprint(calc)",
    "def calc(x): return x + 1\nprint(calc(y=1))",
    "def calc(x, /): return x + 1\nprint(calc(x=1))",
    "def calc(a,b): return a+b\nprint(calc(b=1, a=2))",
    "def calc(x): return x + 1\nprint(calc(1, x=2))",
    "print(1, 2, sep=3)",
    "with open('never-created', 'w') as sink: pass\nprint(5)",
    "if True: print('bad')\nprint(2)",
])
def test_observable_or_ambiguous_setup_declines(source, capsys):
    try:
        payload = plan(source)
    except ValueError:
        payload = None
    assert payload is None
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("source,first,second", CASES)
def test_portable_and_resident_calls_match_python(source, first, second, tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable engine")
    from recompyler.engine import NativeEngine

    app = tmp_path / "arbitrary.py"
    app.write_text(source, encoding="utf8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")
    with NativeEngine(launcher, env=env) as worker:
        for route, args in (("child", first), ("native", second), ("reused", first)):
            expected = subprocess.check_output([sys.executable, app, *args], env=env)
            result = worker.run(app, args)
            assert result.route == route and result.returncode == 0, result
            assert result.stdout == expected and not result.stderr
        bad = worker.run(app)
        assert bad.route == "child" and bad.returncode and b"IndexError" in bad.stderr
        assert not bad.stdout
        assert worker.run(app, first).route == "reused"

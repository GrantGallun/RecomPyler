"""Mixed containers retain their field types, scalar values and child identities."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = "import sys\nn = int(sys.argv[1])\n"
SHALLOW = """\
def row(n):
    values = [i * i for i in range(n)]
    return [n, 0.25, True, values]
current = row(n)
saved = current.copy()
current[0] += 1
current[3].append(-1)
print((current, saved, current[3] is saved[3]))
"""
MARKERS = """\
marker = object()
other = object()
items = [marker, None, n, False, other, marker]
def inspect():
    return [items[0] is marker, items[1] is None, items[-2] is marker, items[-1] is items[0]]
print(inspect())
"""
ORDER = """\
def change(items):
    items[0] += 7
    return items[0]
row = [n, -0.0, True, None]
print([row[0], change(row), row[0], row])
"""
COPIES = """\
def borrow(xs):
    return xs
xs = list(range(n))
ys = list(borrow(xs))
zs = xs.copy()
xs.append(-3)
ys.append(7)
print((xs, ys, zs, xs is ys, borrow(xs) is xs))
"""
UNPACK = """\
row = [n, -0.0, None, True]
a, b, c, d = row
row[0] = 14
row[1] = 1e20
print([a, b, c, d, row])
"""
WINDOW = """\
xs = list(range(n))
row = [n, xs, False, -0.0]
rev = row[::-1]
tail = tuple(row[1:])
row[0] = 18
xs.append(-2)
print([rev, tail, row[0]])
"""
BOUNDARY = """\
items = list(range(n))
print([items, -0.0, None, items, True])
"""
CASES = [SHALLOW, MARKERS, ORDER, COPIES, UNPACK, WINDOW, BOUNDARY,
         "print([n, True])", "print([n, 0.5])", "print([2.5, 3, 5])",
         "def take(pair): return pair[0]\nprint(take((n, list(range(2)))))",
         "xs = list(range(n))\nprint(list(xs) is xs)",
         "row = [1, True]\nprint(row[1])", "row = [2.5, 3, 5]\nprint(row[1])",
         "xs = [n, None, False]\nprint(xs[1] is None)"]


@pytest.mark.parametrize("source", CASES)
def test_mixed_plan(source):
    assert plan(PREFIX + source)


def test_linked_product_rechecks_the_returning_helper(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    app = tmp_path / "main.py"
    lib = tmp_path / "rp_columns.py"
    definition, body = SHALLOW.split("current = row(n)")
    app.write_text("import sys\nfrom rp_columns import row\ncurrent = row(int(sys.argv[1]))" + body)
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for offset in (3, 7):
            lib.write_text(definition.replace("i * i", f"i * i + {offset}"))
            for n, route in [(4, "child"), (5, "native"), (0, "reused")]:
                expected = subprocess.check_output([sys.executable, "-B", app, str(n)], env=env)
                result = engine.run(app, [str(n)], timeout=20)
                assert result.route == route and result.stdout == expected, result
                assert not result.returncode and not result.stderr


@pytest.mark.parametrize("observer", [
    "row[0] = 2.0\nprint(row)", "row[2] = 1\nprint(row)",
    "row[n] = 5\nprint(row)", "print(row[n])", "print(row[5])",
    "print(row[0] is n)", "print(row[::0])", "print(row[::n])",
    "row[0] = row\nprint(row)", "row.append(object())\nprint(row)",
    "t = tuple(row)\nt[1] = 3.0\nprint(t)", "print(row.copy(3))",
    "print(row.copy() == row)", "print([row, object()])",
])
def test_unproven_observations_decline(observer):
    assert plan(PREFIX + "row = [n, 0.25, True, None]\n" + observer) is None


def test_product_expansion_is_bounded():
    source = "p0 = [n, False]\n" + "".join(
        f"p{i+1} = [p{i}, p{i}]\n" for i in range(23))
    assert plan(PREFIX + source + "print(p23)") is None


@pytest.mark.parametrize("source", CASES)
def test_mixed_results_match_python(tmp_path, source):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "fields.py"
    path.write_text(PREFIX + source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    cases = [(2, "child"), (7, "native"), (-3, "reused"), (0, "reused")]
    if source == BOUNDARY:
        cases.extend([(470, "reused"), (500, "child"), (3000, "child")])
    elif "range(" not in source:
        cases.append((2**53 + 1, "reused"))
    cases.append((9, "reused"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for n, route in cases:
            expected = subprocess.check_output([sys.executable, "-B", path, str(n)], env=env)
            result = engine.run(path, [str(n)], timeout=20)
            assert result.route == route, (n, result)
            assert not result.returncode and not result.stderr and result.stdout == expected


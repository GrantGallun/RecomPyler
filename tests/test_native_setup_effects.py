"""Module setup can edit private lists without moving executable work."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_order import normalize
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
APP = """\
import sys
values = list(range(7))
alias = values
def weight(i): return i * 2
alias[int(sys.argv[1])] += sum(weight(i) for i in range(4) if i % 2)
def read(): return values[-1] + values[0]
print(read())
"""


@pytest.mark.parametrize("source", [
    "a = list(range(7))\na[-1] = 3\ndef total(xs): return sum(xs)\nprint(total(a))",
    "a = [8, 2, 3]\ndef read(): return k + a[-1]\na[-1] = 2\nk = 7\nprint(read())",
    "a = [i*i for i in range(7)]\nb = a\ndef read(i): return a[i]\n"
    "b[-1] += read(i=1)\ndef result(): return read(-1)\nprint(result())",
    "def shift(k): return k + 1\nn = sum(shift(k=i) for i in range(5))\n"
    "def read(): return n\nprint(read())",
    "a = [1, 2, 3]\na[0] = sum(i for i in a)\ndef total(): return sum(a)\nprint(total())",
])
def test_setup_preserves_values_and_original_tree(source, capsys):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate and plan(source)
    assert ast.dump(tree, include_attributes=True) == before
    exec(compile(tree, "<original>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(candidate, "<candidate>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("edit, failure, remaining", [
    ("a[take()] = take()", None, [9, 0]),
    ("a[take()] += take()", None, [10, 3]),
    ("a[10] = take()", IndexError, [9, 3, 1]),
    ("a[10] += take()", IndexError, [9, 3, 1, 0]),
    ("a[10] = sum(6 // i for i in range(3, -1, -1))", ZeroDivisionError, [9, 3, 1, 0]),
])
def test_setup_preserves_value_and_index_order(edit, failure, remaining):
    helper = "def take(): return a.pop()\n" if "take()" in edit else ""
    tree = ast.parse("a = [9, 3, 1, 0]\n" + helper + edit
                     + "\ndef total(): return sum(a)\nresult = total()")
    candidate = normalize(tree)
    assert candidate
    for module in (tree, candidate):
        scope = {}
        if failure:
            with pytest.raises(failure):
                exec(compile(module, "<setup>", "exec"), scope)
        else:
            exec(compile(module, "<setup>", "exec"), scope)
        assert scope["a"] == remaining


@pytest.mark.parametrize("setup", [
    "a = [2]\na[-1] = late()",
    "a = [2]\ndef early(): return late()\na[early()] = 7",
    "a = [2]\na[missing] += 4",
    "a = [2]\na[0] = sum(i for i in range(i))",
    "a = [2]\na[0] = sum(a for a in range(5))",
    "a = [2]\na[0] = sum(late() for i in range(5))",
    "a = [2]\na[0] = sum(i for i in range(5) if missing)",
    "a = [2]\na[0] = (i for i in range(5))",
    "a = [2]\na[0] = (lambda: 3)()",
    "a = [2]\na = [3]\na[0] = 7",
    "import sys\na = sys.argv\na[0] = 7",
    "a = (1, 2)\na[0] = 7",
    "a = [2]\na[0] = b = 3",
])
def test_setup_rejects_unproven_owners_or_reads(setup):
    assert normalize(ast.parse(setup + "\ndef late(): return 0\nprint(late())")) is None


def test_portable_setup_guards_and_fresh_owners(tmp_path):
    assert plan(APP)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "setup.py"
    app.write_text(APP)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for arg, route in [("1", "child"), ("0", "native"), ("-1", "reused"),
                           ("7", "child"), ("-8", "child"), ("2", "reused")]:
            ref = subprocess.run([sys.executable, app, arg], env=env, capture_output=True, timeout=20)
            result = worker.run(app, [arg], timeout=20)
            assert result.route == route, result
            assert (result.returncode, result.stdout) == (ref.returncode, ref.stdout)
            assert result.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]

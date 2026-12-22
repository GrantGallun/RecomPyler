"""Every call must follow the bindings it can actually observe."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys
from textwrap import indent

import pytest

from recompyler._native_closures import normalize as lift
from recompyler._native_order import normalize
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
APPLICATION = """\
import sys
data = [3, 5, 7]
def take(i): return data[i]
def relay(i): return take(i)
selected = relay(int(sys.argv[1]))
def total(): return selected + sum(data)
def report():
    print(total(), selected)
if __name__ == "__main__":
    report()
"""


def scoped(body, nested):
    if nested:
        return "def run():\n" + indent(body, "    ") + "\nrun()"
    return body


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("body", [
    "xs = [5, 7]\ndef take(): return xs.pop()\nx = take()\n"
    "def plus(): return x + xs[0]\nprint(plus())",
    "def relay(i): return first(i)\ndef first(i): return i + k\n"
    "k = 7\nx = relay(i=3)\ndef out(): return x * k\nprint(out())",
    "def square(i): return i * i\nx = square(5)\ndef twice(i): return i + i\nprint(twice(x))",
])
def test_interleaved_calls_preserve_bindings(nested, body, capsys):
    source = scoped(body, nested)
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    candidate = (lift if nested else normalize)(tree)
    assert candidate and plan(source)
    assert ast.dump(tree, include_attributes=True) == before
    exec(compile(tree, "<source>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(candidate, "<candidate>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("body", [
    "def early(): return late()\nx = early()\ndef late(): return 7",
    "def read(): return k\ndef relay(): return read()\nx = relay()\nk = 7",
    "def read(): return xs[0]\ndef relay(): return read()\nxs = [relay()]",
    "def left(n): return right(n-1) if n else k\ndef right(n): return left(n)\nx = left(2)\nk = 9",
    "def first(): return later\nx = first()\ndef later(): return 3",
])
def test_transitive_early_reads_decline(nested, body):
    tree = ast.parse(scoped(body + "\nprint(x)", nested))
    assert (lift if nested else normalize)(tree) is None


@pytest.mark.parametrize("source", [
    APPLICATION,
    "def square(i): return i*i\nxs = [square(j) for j in range(4)]\n"
    "def total(): return sum(xs)\nif __name__ == '__main__': print(total())",
    "def report(n): print(2*n)\nn = 3\nreport(n)",
])
def test_closed_entry_uses_initialized_bindings(source):
    assert plan(source)


@pytest.mark.parametrize("source", [
    "def report(x): print(x)\nx = 3\nreport()",
    "def report(x): print(x)\nx = 3\nreport(x+1)",
    "def report(x): print(x)\nx = 3\ny = 4\nreport(y)",
    "def report(): print(x)\nx = 3\nreport(x)",
    "def report():\n print(x)\n x = 1\nprint(report())",
    "def report():\n x = x + 1\n print(x)\nx = 3\nreport()",
    "def report(): print(1)\ncopy = report\nreport()",
])
def test_entry_cannot_change_an_argument_or_merge_locals(source):
    try:
        payload = plan(source)
    except ValueError:
        payload = None
    assert payload is None


def test_portable_interleaved_entry_recovers(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    app = tmp_path / "entry.py"
    app.write_text(APPLICATION)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for arg, route in [("1", "child"), ("0", "native"), ("2", "reused"), ("3", "child"), ("1", "reused")]:
            ref = subprocess.run([sys.executable, app, arg], env=env, capture_output=True, timeout=20)
            result = engine.run(app, [arg], timeout=20)
            assert result.route == route
            assert (result.returncode, result.stdout) == (ref.returncode, ref.stdout)
            assert result.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]

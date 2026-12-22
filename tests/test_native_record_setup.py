"""Check application setup across record and helper declarations."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_order import normalize
from recompyler.engine import NativeEngine


planner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
RECORD = """\
class Meter:
    __slots__ = ('value',)
    def __init__(self, value):
        self.value = value
    def read(self):
        return self.value * 2
"""
APPLICATION = "import sys\nstart = int(sys.argv[1])\n" + RECORD + """\
meter = Meter(start)
alias = meter
alias.value += 12 // int(sys.argv[2])
def report():
    return meter.read()
print(report(), alias.value)
"""


def reorder(tree):
    return normalize(tree, record_layout=planner["_record_layout"])


@pytest.mark.parametrize("program", [
    RECORD + "def make(v): return Meter(v)\ndef relay(v): return make(v)\n"
    "obj = relay(6)\nobj.value += 1\ndef report(): return obj.read()\nprint(report())",
    "def build(n): return list(range(n))\nvalues = build(7)\nvalues[3] += 2\n"
    "def at(i): return values[i]\nprint(at(3))",
    "value = 17\n" + RECORD + "print(Meter(value).read())",
    "start = 5\n" + RECORD + "meter = Meter(start)\nalias = meter\nalias.value += 3\n"
    "def current(): return meter.read()\nprint(current(), alias.value)",
    "def score(i): return Meter(i).read()\nstart = 11\n" + RECORD + "print(score(start))",
    "factor = 5\n" + RECORD.replace("* 2", "* factor") + "print(Meter(3).read())",
    RECORD.replace("* 2", "* factor") + "factor = 5\nprint(Meter(3).read())",
    "def double(n): return n * 2\nvalue = 11\n"
    + RECORD.replace("self.value * 2", "double(self.value)") + "print(Meter(value).read())",
    RECORD + "meters = [Meter(i) for i in range(5)]\n"
    "def read(i): return meters[i].read()\nprint(read(3))",
    RECORD + "n = Meter(3).read()\ndef total(): return n + 3\nprint(total())",
])
def test_record_setup_uses_original_bindings(program, capsys):
    tree = ast.parse(program)
    original = ast.dump(tree, include_attributes=True)
    candidate = reorder(tree)
    assert candidate and planner["plan"](program)
    assert ast.dump(tree, include_attributes=True) == original
    exec(compile(tree, "<source>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(candidate, "<candidate>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("program", [
    RECORD + "def make(Meter): return Meter(1)\nm = make(list)\nm.value += 1\ndef use(): return 2",
    RECORD + "def make(): return Meter((yield 3))\nm = make()\nm.value += 1\ndef use(): return 2",
    RECORD + "def make(): return make()\nm = make()\nm.value += 1\ndef use(): return 2",
    RECORD + "def make(): return 3\nm = make()\nm.value += 1\ndef use(): return 2",
    RECORD + "def make(): return Meter(3)\nm = make()\nm[0] += 1\ndef use(): return 2",
    "object = 3\n" + RECORD.replace("class Meter:", "class Meter(object):"),
    "m = Meter(3)\n" + RECORD,
    "def build(): return Meter(3)\ndef proxy(): return build()\nm = proxy()\n" + RECORD,
    "def build(): return Meter\nm = build()\n" + RECORD,
    "def build(): return Meter(3)\nms = [build() for i in range(4)]\n" + RECORD,
    "def build(): return Meter(3)\n" + RECORD.replace("* 2", "* later()")
    + "m = build()\nn = m.read()\ndef later(): return 7",
    RECORD.replace("* 2", "* factor") + "m = Meter(3)\nn = m.read()\nfactor = 5",
    "factor = 3 + 4\n" + RECORD.replace("* 2", "* factor") + "m = Meter(3)",
    "value = 3\n" + RECORD.replace("* 2", "* __hidden"),
    "value = 3\n" + RECORD.replace("self, value", "self, value=print(3)"),
    "value = 3\n" + RECORD.replace("class Meter:", "class Meter(object, metaclass=type):"),
    "value = 3\n" + RECORD.replace("class Meter:", "class Meter:\n    print(3)"),
    "value = 3\n" + RECORD + "def build(Meter): return Meter(3)",
    "value = 3\n" + RECORD + "m = Meter(5)\nm.read = 3\ndef use(): return m.read()",
    "value = 3\n" + RECORD + "m = Meter(5)\nm[0] = 1\ndef use(): return m.read()",
])
def test_reject_unavailable_or_observable_bindings(program, capsys):
    assert reorder(ast.parse(program + "\nprint(3)")) is None
    assert not capsys.readouterr().out


@pytest.mark.parametrize("failure", ["1 // 0", "[][0]"])
def test_record_edits_keep_order_on_failure(failure):
    tree = ast.parse(RECORD + "m = Meter(3)\nm.value += 1\na = m\na.value += " + failure
                     + "\ndef read(): return m.value\nprint(read())")
    candidate = reorder(tree)
    assert candidate
    for script in tree, candidate:
        namespace = {}
        with pytest.raises(IndexError if failure == "[][0]" else ZeroDivisionError):
            exec(compile(script, "<setup>", "exec"), namespace)
        assert namespace["m"] is namespace["a"] and namespace["m"].value == 4


def test_portable_record_setup(tmp_path):
    assert planner["plan"](APPLICATION)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "setup.py"
    app.write_text(APPLICATION)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for x, y, route in [(1, 2, "child"), (7, 1, "native"), (-5, 3, "reused"),
                            (3, 0, "child"), (2, 4, "reused")]:
            args = [str(x), str(y)]
            expected = subprocess.run([sys.executable, app, *args], env=env, capture_output=True, timeout=20)
            actual = engine.run(app, args, timeout=20)
            assert actual.route == route
            assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout)
            assert actual.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]

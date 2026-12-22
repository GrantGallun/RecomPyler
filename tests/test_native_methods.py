"""Method receivers may disappear only when neither lookup nor binding has effects."""
import ast
import os
from pathlib import Path
import runpy
import subprocess

import pytest

from recompyler._native_methods import normalize

ROOT = Path(__file__).resolve().parents[1]


INSTANCE = """\
class Scale:
    def apply(receiver, x, y):
        return x * y + 1
"""
STATIC = """\
class Offset:
    @staticmethod
    def add(x, y):
        return x + y
"""


@pytest.mark.parametrize("source", [
    INSTANCE + "print(Scale().apply(4, 6))",
    INSTANCE + "print(Scale().apply(x=2, y=3))",
    INSTANCE.replace("x * y", "x - y") + "data = [2, 3]\nprint(Scale().apply(x=data.pop(), y=data.pop()), data)",
    STATIC + "print(Offset.add(3, y=7))",
    STATIC + "print(Offset.add(5, 8))",
    INSTANCE + STATIC + "inst = Scale()\nf = inst.apply\ng = Offset.add\nprint(g(f(3, 4), 6))",
    INSTANCE + "def compute(a):\n    return Scale().apply(a, 7)\nprint(compute(8))",
    INSTANCE + "f = Scale().apply\ndef compute(x):\n    return f(x, 5)\nprint(compute(9))",
    STATIC + "def _rp_method_0(x): return x * 2\nprint(Offset().add(_rp_method_0(8), 13))",
    "class Metric:\n    def cost(self, /, x): return x + 3\nprint(Metric().cost(2))",
])
def test_closed_method_calls_match_original_program(source, capsys):
    original = ast.parse(source)
    before = ast.dump(original, include_attributes=True)
    tree = normalize(original)
    assert tree is not None
    assert not any(isinstance(n, ast.ClassDef) for n in ast.walk(tree))
    assert ast.dump(original, include_attributes=True) == before
    exec(compile(original, "<original>", "exec"), {})
    expected = capsys.readouterr().out
    exec(compile(tree, "<lowered>", "exec"), {})
    assert capsys.readouterr().out == expected


@pytest.mark.parametrize("source", [
    INSTANCE.replace("return x", "return receiver.z + x"),
    INSTANCE.replace("def apply", "@property\n    def apply"),
    INSTANCE.replace("def apply", "@classmethod\n    def apply"),
    INSTANCE.replace("class Scale:", "class Scale(object):"),
    INSTANCE.replace("class Scale:", "class Scale(metaclass=type):"),
    INSTANCE.replace("class Scale:", "@print\nclass Scale:"),
    INSTANCE.replace("class Scale:", "class Scale:\n    print('decline')"),
    INSTANCE.replace("class Scale:", "class Scale:\n    def __init__(self): print('init')"),
    INSTANCE.replace("class Scale:", "class Scale:\n    def __del__(self): print('cleanup')"),
    INSTANCE.replace("class Scale:", "class Scale:\n    def __getattribute__(self, x): return 0"),
    INSTANCE.replace("x, y):", "x, y=1):"),
    INSTANCE.replace("x, y):", "x: int, y):"),
    INSTANCE.replace("return x", "return __private + x"),
    INSTANCE.replace("return x", "return __class__.a + x"),
    INSTANCE.replace("return x", "return super().a + x"),
    INSTANCE + "Scale.apply = print\n",
    INSTANCE + "class Child(Scale): pass\n",
    INSTANCE + "Scale = 12\n",
    INSTANCE + "inst = Scale()\ninst.apply = print\n",
    INSTANCE + "f = Scale().apply\nf = print\n",
    INSTANCE + "print(Scale().apply)\n",
    INSTANCE + "f = Scale.apply\n",
    INSTANCE + "def call(Scale): return Scale().apply(1, 3)\n",
    INSTANCE + "def call():\n    global Scale\n    return 2\n",
    INSTANCE + "def call():\n    def nested(): return 1\n    return nested()\n",
    INSTANCE + "print(Scale().apply(1))\n",
    INSTANCE + "print(Scale().apply(*(1, 2)))\n",
    INSTANCE + "print(Scale().apply(y=3, x=2))\n",
    INSTANCE + "print(Scale().apply(2, x=3))\n",
    INSTANCE + "print(Scale().apply(2, 3, y=4))\n",
    INSTANCE + "print(Scale().apply(2, receiver=3))\n",
    INSTANCE + "print(Scale().apply(2, **dict(y=3)))\n",
    INSTANCE.replace("x, y):", "x, /, y):") + "print(Scale().apply(x=2, y=3))\n",
    INSTANCE + "print(Scale(1).apply(1, 2))\n",
    INSTANCE + "print(f(4, 7))\nf = Scale().apply\n",
    INSTANCE + "def f(): return 0\nf = Scale().apply\n",
    "def staticmethod(x): return print\n" + STATIC + INSTANCE,
    "import sys as Scale\n" + INSTANCE,
])
def test_unsafe_or_ambiguous_lookup_declines_without_execution(source, capsys):
    assert normalize(ast.parse(source + "print(Scale().apply(3, 7))")) is None
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("bind,call", [
    ("", "Scale().apply"),
    ("instance = Scale()", "instance.apply"),
    ("f = Scale().apply", "f"),
    ("", "Offset.add"),
    ("f = Offset.add", "f"),
])
def test_shared_planner_lowers_stateless_receiver(bind, call, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
    prefix = INSTANCE + STATIC + bind + "\nprint(" + call
    positional = plan(prefix + "(3, 7))")
    assert positional and plan(prefix + "(x=3, y=7))") == positional


def test_portable_method_uses_new_arguments(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to a portable Windows exe")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env["RECOMPYLER_LIBRARY_CACHE"] = str(tmp_path / "cache")
    script = tmp_path / "program.py"
    script.write_text("import sys\n" + INSTANCE +
                      "f = Scale().apply\nprint(f(int(sys.argv[1]), 7))")
    for i, mode in ((4, b"native-cold"), (-8, b"native-run")):
        p = subprocess.run([launcher, "run", "--native", "--stats", script, str(i)],
                           capture_output=True, env=env, timeout=30)
        assert p.returncode == 0 and p.stdout.strip() == str(i * 7 + 1).encode()
        assert b"mode=" + mode in p.stderr, p.stderr

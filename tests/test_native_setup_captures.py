"""Module setup is evaluated once and forwarded to closed helpers."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_order import normalize
from recompyler._native_closures import normalize as lift
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
APPLICATION = """\
import sys
scale = int(sys.argv[1])
def at(i):
    return data[i] + scale
data = [k*k for k in range(11)]
def update(i, alias):
    alias[i] += scale
    return at(i)
print(update(int(sys.argv[2]), data), data[3])
"""


@pytest.mark.parametrize("source", [
    "scale = 2.5 * 4.5\ndef mul(n): return n * scale\nprint(mul(n=3))",
    "def get(n, /): return xs[n]\nxs = tuple(range(7))\nprint(get(2))",
    "nums = list(range(7))\ndef take(): return nums.pop()\n"
    "def weight(n): return n * len(nums)\nprint(weight(take()), len(nums))",
    "xs = list(range(9))\ndef a(i): return xs[i]\ndef b(i): return a(i) + len(xs)\n"
    "def c(i): return a(i) - b(i)\nprint(c(5), c(4))",
    "nums = list(range(6))\ndef f(i): return nums[i]\nresult = 0\n"
    "for j in range(6): result += f(j)\nprint(result)",
    "data = list(range(3))\ndef f(i):\n data[i] += 1\n return data[i]\n"
    "print(f(1), f(1), data[1])",
])
def test_calls_use_live_bindings(source, capsys):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate and plan(source)
    assert ast.dump(tree, include_attributes=True) == before
    exec(compile(tree, "<source>", "exec"), {})
    expected = capsys.readouterr()
    exec(compile(candidate, "<candidate>", "exec"), {})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("tail", [
    "def relay(data): return read(0)\nprint(relay([7]))",
    "def relay(): return read(1)\nalias = relay\nprint(alias())",
    "data = [3]\nprint(read(0))",
    "del data\nprint(read(0))",
    "print([read(0) for data in range(3)])",
    "print(read(data=0))",
    "print(read())",
    "print(read(0, 1))",
    "print(read(0, data=9))",
    "print(read(*[0]))",
    "print(read is read)",
    "print(read.__code__)",
])
def test_cannot_change_observed_binding_or_repair_invalid_calls(tail):
    source = "data = list(range(5))\ndef read(i): return data[i]\n" + tail
    assert normalize(ast.parse(source)) is None


def test_setup_failure_precedes_later_helper_arguments():
    tree = ast.parse("data = 1 // 0\ndef read(i): return data + i\nprint(read([][0]))")
    candidate = normalize(tree)
    assert candidate
    for module in tree, candidate:
        with pytest.raises(ZeroDivisionError):
            exec(compile(module, "<setup>", "exec"), {})


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("shadow", [False, True])
def test_transitive_captures_keep_owners_across_mutual_recursion(nested, shadow, capsys):
    body = """\
left = [5]
right = [7]
def down(n):
    if n: return up(n=n-1)
    return left[0]
def up(n):
    if n: return down(n=n-1)
    return right[0]
def relay(x):
    return down(n=x)
print(relay(4), relay(3))
"""
    if shadow:
        body = body.replace("relay(x)", "relay(left)").replace("down(n=x)", "down(n=left)")
    if nested:
        from textwrap import indent
        body = "def outer():\n" + indent(body, "    ") + "outer()\n"
    tree = ast.parse(body)
    before = ast.dump(tree, include_attributes=True)
    candidate = (lift if nested else normalize)(tree)
    assert ast.dump(tree, include_attributes=True) == before
    if shadow:
        assert candidate is None
    else:
        for module in tree, candidate:
            exec(compile(module, "<cycle>", "exec"), {})
            assert capsys.readouterr().out == "5 7\n"


def test_portable_setup_preserves_aliases_and_recovers(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "capture.py"
    app.write_text(APPLICATION)
    assert plan(APPLICATION)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for scale, index, route in [(2, 3, "child"), (-4, 3, "native"), (5, 2, "reused"),
                                    (3, 11, "child"), (7, 3, "reused")]:
            args = [str(scale), str(index)]
            expected = subprocess.run([sys.executable, app, *args], env=env, capture_output=True, timeout=20)
            actual = engine.run(app, args, timeout=20)
            assert actual.route == route
            assert actual.returncode == expected.returncode and actual.stdout == expected.stdout
            if expected.returncode:
                assert actual.stderr.count(b"IndexError:") == 1
            else:
                assert not actual.stderr

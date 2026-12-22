"""Closed records retain the identity of borrowed fields and projected rows."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PROGRAM = """import sys
class Box(object):
    __slots__ = "item"
    def __init__(self, item=None):
        self.item = item
    def add(self, x=2):
        self.item += x
        return self.item
    def read(self):
        return self.item

class Outer:
    __slots__ = ["data"]
    def __init__(self, n):
        self.data = Box(n)

def run(n):
    BODY
print(run(int(sys.argv[1])))
"""


def script(body):
    return PROGRAM.replace("BODY", body.replace("\n", "\n    "))


@pytest.mark.parametrize("body", [
    "return Box(n).add()",
    "b = Box(Box(n))\nreturn b.item.add() + b.read().item",
    "a = [n, 2]\nb = Box(a)\na.append(n)\nb.item[1] += 3\nreturn sum(b.item) + a[1]",
    "b = Box()\nreturn b.item is None",
    "a = [Box(i) for i in range(n)]\nreturn sum(x.item for x in a)",
    "a = [Box(i) for i in range(3)]\nb = a * n\nb[-1].add()\nreturn sum(x.item for x in a)",
    "a = [Box(i) for i in range(3)]\nb = a * n\nreturn b[n] is a[-1]",
    "a = [Box(i) for i in range(n)]\nb = Box(a)\nreturn sum(x.item for x in b.item)",
    "a = Box([])\na.item.append(n)\nreturn a.item[0]",
    "a = [Box(i % 2 == 0) for i in range(n)]\nreturn sum(x.item for x in a)",
    "a = [Box(i) for i in range(3)]\nb = n * a\na.append(Box(n))\nfor x in b: x.add()\nreturn a[-2].item + len(b)",
    "a = Box(n)\nb = Box(a)\nreturn b.item is a",
    "b = Box(item=n)\nreturn b.add(x=3)",
    "v = Box(n)\nreturn sum(v.item+i for i in range(4))",
    "a = Box(n)\nif a:\n    return 7\nreturn n",
    "a = Box([n])\nb = a.item\na.item.append(3)\nreturn sum(b)",
    "a = Box(n)\nb = Box(a)\nreturn b.item.item + a.add()",
    "a = Box()\nif a.item is None:\n    return n\nreturn 3",
    "a = [Box(i) for i in range(3)]\nb = a[-1]\na.append(Box(n))\nreturn b is a[2]",
    "a = Box(n)\nb = Box(n)\nreturn a is not b",
    "a = Box(object())\nreturn a.item is a.read()",
    "a = Box(n)\nb = Box(a)\nreturn b.item is not None",
    "a = [Box(i) for i in range(4)]\nb = Box(a[n])\nb.item.add(n)\nreturn a[n].item",
    "a = [Box(i) for i in range(4)]\nreturn sum(b.item for b in a if b.item % 2)",
    "return Outer(n).data.add()",
    "total = 0\nfor i in range(n):\n    a = Box(Box(i))\n    b = Box(Box(i + 1))\n    p = a.read()\n    total += p.add() + a.item.item + b.item.item\nreturn total",
])
def test_record_owners(body, tmp_path):
    source = script(body)
    assert plan(source)
    launcher = os.getenv("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "program.py"
    app.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for arg in ("2", "1", "3", "0", "-2", "17", "3"):
            ref = subprocess.run([sys.executable, "-B", app, arg], env=env,
                                 capture_output=True, timeout=20)
            got = worker.run(app, [arg], timeout=20)
            assert (got.returncode, got.stdout) == (ref.returncode, ref.stdout)
            assert got.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]
            if ref.returncode:
                assert got.route == "child"
            elif arg == "3":
                assert got.route == "reused"


@pytest.mark.parametrize("source", [
    script("b = Box([n])\nb.item = [3]\nreturn b.item[0]"),
    script("a = Box(n)\nb = Box(a)\nb.item = Box(3)\nreturn b.item.item"),
    script("a = Box(n)\nb = [a, a]\nreturn b[0] is b[1]"),
    script("b = [Box([i]) for i in range(n)]\nreturn b[-1].item[0]"),
    script("return Box(n).item").replace("item=None", "item=print(3)"),
    script("return Box(n).item").replace("item=None", "item=[]"),
    script("return Box(n).item").replace("self.item = item", "self.item = self"),
    script("return Box(n).item").replace("Box(object)", "Box(int)"),
    script("return Outer(n).data.item").replace("Box(n)", "Box(self)"),
])
def test_unproven_record_lifetimes(source):
    assert plan(source) is None


@pytest.mark.parametrize("reachable, safe", [
    ((1, 2), True),
    ((1, 3), False),
    ((3, 4), False),
])
def test_alias_depends_only_on_reachable_allocations(reachable, safe):
    from recompyler import _stencil_compile as st
    from recompyler._stencil_liveness import dead_before_reuse

    def example(make, pair):
        left = make()
        right = make()
        saved = pair(left, right)
        other = make()
        return saved, other

    ops, offsets, _ = st._expand_bytecode(example.__code__)
    stores = {name: i for i, (_, op, _, name) in enumerate(ops) if op == "STORE_FAST"}
    sites = {k: stores[name] - 1 for k, name in enumerate(("left", "right", "other", "saved"), 1)}
    assert all(ops[i][1] == "CALL" for i in sites.values())
    bindings = {stores["saved"]: frozenset(reachable)}
    assert dead_before_reuse(ops, offsets, sites, bindings) is safe

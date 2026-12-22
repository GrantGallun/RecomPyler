"""Exact iteration of closed constructor inputs, including hash collisions."""
import ast
import runpy
import sys
import subprocess

import pytest

from recompyler._native_sets import normalize
from test_native_run import ROOT, launch, plan


literal = runpy.run_path(str(ROOT / "tools/_native_run.py"))["_literal_number"]
MIX = """def mix(values):
    n = 1
    for x in values:
        n = (n*17 + x) % 104729
    return n
"""


def check(launch, source, expected):
    assert plan(source) == plan(source.encode()) is not None
    for fresh, mode in ((True, b"native-cold"), (False, b"native-run")):
        q = launch(source if fresh else None, bare=not fresh)
        assert q.returncode == 0 and q.stdout.splitlines() == [str(expected).encode()], q.stderr
        assert b"mode=" + mode in q.stderr


def mix(values):
    n = 1
    for x in values:
        n = (n*17 + x) % 104729
    return n


@pytest.mark.parametrize("factory", [set, frozenset])
@pytest.mark.parametrize("values", [
    [33, 1, 17, 9], [1, 33, 17, 9], [0, 32, 8, 40, 16, 0, 32],
    (17, 49, 33, 1, 41, 9, 25, 57), (62, 0, 7), range(60, 0, -6),
    range(1, 50, 4), [9, 9, 9],
])
def test_order(launch, factory, values):
    src = MIX + f"print(mix({factory.__name__}({values!r})))"
    check(launch, src, mix(factory(values)))


def test_scoped_origins_and_repeated_loops(launch):
    src = """def consume(a):
    b = a
    n = 0
    for i in range(500):
        for v in b:
            n = (n*17 + v + i) % 104729
        for x in a:
            n = (n*13 + x) % 104729
    return n
a = set([17,49,33,1,41,9])
print(consume(a))"""
    tree = ast.parse(src)
    before = ast.dump(tree)
    reduced = normalize(tree, literal=literal)
    assert ast.dump(tree) == before
    assert len([node for node in ast.walk(reduced) if isinstance(node, ast.List)]) == 1
    values = set([17, 49, 33, 1, 41, 9])
    n = 0
    for i in range(500):
        for v in values:
            n = (n*17 + v + i) % 104729
        for x in values:
            n = (n*13 + x) % 104729
    check(launch, src, n)


def test_constructor_inside_loop(launch):
    check(launch, """n=1
for x in set([62, 17, 49, 1]):
    n=(n*17+x)%104729
print(n)""", mix(set([62, 17, 49, 1])))


@pytest.mark.parametrize("source", [
    MIX + "print(mix({1,9,17,25}))",
    MIX + "print(mix(set({1,9,17,25})))",
    MIX + "print(mix(set([1,2]) | {3}))",
    MIX + "print(mix(set([1,2])) + mix(set([2,1])))",
    MIX + "x=4\nprint(mix(set([x,2])))",
    MIX + "print(mix(frozenset([0, 63])))",
    MIX + "print(mix(set([True, 1])))",
    MIX + "print(mix(set(range(64))))",
    MIX + "a=set([1])\nif 1: a=set([2])\nprint(mix(a))",
    MIX + "a=set([1])\na.add(2)\nprint(mix(a))",
    MIX.replace("n = 1", "values = set([1])\n    n = 1") + "print(mix(set([2])))",
    MIX + "print(mix(set()))",
    MIX + "set=list\nprint(mix(set([1,2,1])))",
    MIX + "print(mix(set([object()])))",
    MIX + "print(mix(set([x for x in range(4)])))",
])
def test_unproven_order(source):
    assert normalize(ast.parse(source), literal=literal) is None


def test_lightweight_proof():
    source = """import sys
sys.path.insert(0, 'src')
from recompyler._native_sets import Decline, require
assert 'recompyler._stencil_frames' not in sys.modules
assert 'recompyler._stencil_compile' not in sys.modules
from recompyler import _stencil_frames
assert Decline is _stencil_frames.Decline and require is _stencil_frames.require
"""
    subprocess.run([sys.executable, "-I", "-B", "-c", source], cwd=ROOT, check=True, timeout=15)

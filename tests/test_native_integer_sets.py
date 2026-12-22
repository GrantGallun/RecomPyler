"""Private integer sets on the scalar launcher."""
import ast
import runpy

import pytest

from recompyler._native_sets import normalize
from test_native_run import ROOT, launch, plan


literal = runpy.run_path(str(ROOT / "tools/_native_run.py"))["_literal_number"]


def check(launch, source, expected):
    assert plan(source) == plan(source.encode()) is not None
    for fresh, mode in ((True, b"native-cold"), (False, b"native-run")):
        p = launch(source if fresh else None, bare=not fresh)
        assert p.returncode == 0 and p.stdout.splitlines() == [str(expected).encode()], p.stderr
        assert b"mode=" + mode in p.stderr


@pytest.mark.parametrize("expr, expected", [
    ("set()", 0), ("frozenset(range(63))", 63), ("set(range(62,-1,-2))", 32),
    ("set([0,62,62,0,4])", 3), ("frozenset((1,2,1))", 2),
    ("{2,2,3} | frozenset({4})", 3), ("set(range(4)) ^ {0,4}", 4),
    ("{0,62,4} - {62}", 2), ("{1,62} & {62}", 1),
    ("{2,3}.intersection({3})", 1), ("set().union({1,2})", 2),
    ("{2,3}.difference(set(range(3)))", 1),
    ("{2,3}.symmetric_difference({1,3})", 2),
])
def test_cardinality(launch, expr, expected):
    check(launch, f"def size(x): return len(x)\nprint(size({expr}))", expected)


@pytest.mark.parametrize("condition, expected", [
    ("a < b", 0), ("b < a", 1), ("a <= b", 0), ("a >= b", 1),
    ("a > a", 0), ("b <= b", 1), ("a != b", 1), ("a == b", 0),
    ("a.issuperset(b)", 1), ("b.issubset(a)", 1), ("a.isdisjoint(b)", 0),
    ("b.isdisjoint({0,62})", 1), ("not a", 0), ("a", 1),
    ("62 in a", 1), ("62 not in b", 1),
])
def test_relations(launch, condition, expected):
    check(launch, f"""def ok(a, b):
    if {condition}:
        return 1
    return 0
print(ok({{0,2,62}}, frozenset({{2}})))""", expected)


def test_dynamic_alias_and_iteration(launch):
    check(launch, """def f(a, i):
    old = a
    a = a - {i}
    n = len(a)
    for v in old:
        n += v*v - 2
    return n
print(f(set([62,0,1,1]),62))""", 3841)


def test_large_recursive_body(launch):
    check(launch, """def subsets(items, k):
    if k == 0:
        return 1
    n = len(items)
    if n < k:
        return 0
    rest = items - {n-1}
    return subsets(rest,k-1) + subsets(rest,k)
print(subsets(set(range(12)), 5))""", 792)


def test_scalar_recursion_reuses_body_without_sets(launch):
    steps = "".join(f"    s = (s + {i}) % 31\n" for i in range(12))
    source = ("def go(n,s):\n    if n == 0: return s\n" + steps
              + "    return go(n-1,s)\ndef start(): return go(16,3)\nprint(start())")
    assert len(compile(source, "job", "exec").co_consts[0].co_code) > 256
    check(launch, source, (3 + 16 * sum(range(12))) % 31)


def test_recursive_depth_still_replays(launch):
    source = """def descend(s,n):
    if n <= 0:
        return len(s)
    return descend(s | {n % 52},n-1)
print(descend(set(),140))"""
    assert plan(source)
    for body in (source, None):
        p = launch(body)
        assert p.returncode == 0 and p.stdout.splitlines() == [b"52"], p.stderr
        assert b"mode=native-" not in p.stderr


@pytest.mark.parametrize("index", [-7, 63, 64, 128])
def test_late_guard_replays_once(launch, index):
    source = f"""def f(n):
    total = 0
    for i in range(3):
        total += len({{0, i, i * (i-1) // 2 * n}})
    return total
print(f({index}))"""
    assert plan(source)
    for body in (source, None):
        p = launch(body)
        assert p.returncode == 0 and p.stdout.splitlines() == [b"6"], p.stderr
        assert b"mode=native-" not in p.stderr


@pytest.mark.parametrize("source", [
    "print(len({-1}))", "print(len(set([63])))", "print(len({True}))",
    "print(len({1.0}))", "print(len(set([object()])))", "print(len({1, *[2]}))",
    "x={3}\nprint(x)", "a={0}\nb=a\na |= {1}\nprint(len(b))",
    "a={1}\na.add(2)\nprint(len(a))", "a={1}\nprint(int(a is a))",
    "def f(a): return a\nprint(len(f({1})))",
    "def f(a): return 1\nprint(f({1}) + f(2))",
    "def f(a=print(2)): return 1\nprint(f({1}))",
    "def f(set): return len(set)\nprint(f({1}))",
    "set = list\nprint(len(set([1,1])))",
    "x=0\nfor v in {11,2}:\n x += v\nprint(v)",
    "x=0\nfor v in {11,2}:\n x += x + v\nprint(x)",
    "x=0\nfor v in {11,2}:\n x = 2*x + v\nprint(x)",
    "x=0\nfor v in {11,2}:\n x += 1.0\nprint(x)",
    "x=0\nfor v in {11,2}:\n x += v\nelse: x=2\nprint(x)",
    "x=0\nif {1}.issubset([1]): x=1\nprint(x)",
    "print(len({1}.union([2])))", "print(len({1} | 2))",
])
def test_decline(source):
    tree = ast.parse(source)
    before = ast.dump(tree)
    assert normalize(tree, literal=literal) is None
    assert ast.dump(tree) == before

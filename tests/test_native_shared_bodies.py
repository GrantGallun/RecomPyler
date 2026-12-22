"""Large private call sites use the same semantics and limits as inline sites."""
import ast

import pytest

from recompyler import _native_graphs as graphs
from recompyler import _stencil_ops as st
from recompyler._native_tree import Decline
from test_native_graphs import check
from test_native_run import launch


HEADER = """class Value:
    def __init__(self, x):
        self.x = x
        self.items = []
    def step(self, a, b):
        self.x = (a * 3 + b * 7 + self.x) % 4093
        return self.x
    def take(self, amount):
        self.x += amount
        return self.x
class Weighted(Value):
    def step(self, a, b):
        return super(Weighted, self).step(b, a) * 2
"""


def shared(launch, source, native=True):
    tree = ast.parse(source)
    removals = any(isinstance(n, ast.Attribute) and n.attr in ('pop', 'remove')
                   for n in ast.walk(tree))
    ordinary = graphs.Program(removals)
    with pytest.raises(Decline):
        ordinary.build(tree)
    assert len(ordinary.rows) + len(ordinary.constants) >= st.STENCIL_MAX_INSTS
    spec = graphs.lower(tree)
    assert spec and len(spec[2]) <= st.STENCIL_MAX_INSTS
    check(launch, source, native=native)


@pytest.mark.parametrize("count", [89, 95, 96, 127, 128, 129])
def test_shared_dispatch_retains_receiver_arguments_and_caller_locals(launch, count):
    statements = "".join(
        "    total = (total + " + ("a" if j % 3 else "b") +
        f".step(total, {j % 7})) % 10007\n" for j in range(count))
    shared(launch, HEADER + """def run(a, b):
    total = 17
    keep = a.x + b.x
""" + statements + """
    return keep * 3 + a.x + b.x + total
print(run(Value(3), Weighted(17)))""")


def test_left_to_right_calls_and_multiple_live_results(launch):
    shared(launch, HEADER + """def run(a, b):
    total = 0
""" + "    total += b.step(a.take(1), a.take(2)) + b.step(a.take(3), a.take(4))\n" * 41 + """
    return total + a.x
print(run(Value(1), Weighted(2)))""")


def test_shared_list_edits_and_tuple_call(launch):
    shared(launch, HEADER + """def pair(row, x, y=2):
    row.items.append(row.items.pop(0))
    return (x * 3 + y + row.items[0].x) % 99991, x
def run(row):
    for i in range(9):
        row.items.append(Value(i))
    x = 3
    y = 11
""" + "    x, y = pair(row, y, x)\n    y, x = pair(row, x)\n" * 27 + """
    return x * 17 + y + row.items[-1].x
print(run(Value(2)))""")


def test_later_subclass_changes_dispatch(launch):
    group = "    total = obj.step(total, 3)\n" * 49
    shared(launch, HEADER + """def before(obj):
    total = 13
""" + group + """
    return total
saved = before(Value(1))
class Late(Value):
    def step(self, a, b):
        return (self.x + a + b) % 101
def after(obj):
    total = 31
""" + group + """
    return total
print(saved, after(Late(41)))""")


@pytest.mark.parametrize("flag", [0, 1])
def test_locals_reinitialized_at_every_entry(launch, flag):
    source = HEADER + """def compute(row, flag):
    if flag:
        y = row.x + 7
    return (y + row.x) * 2
def run(row):
    total = 0
""" + "    total += compute(row, 1)\n" * 225 + f"""
    total += compute(row, {flag})
    return total
print(1, run(Value(5)))"""
    shared(launch, source, native=bool(flag))


def test_shared_results_of_distinct_kinds(launch):
    shared(launch, HEADER + """def choose(row, x):
    if row.x == 0:
        return x
    return x + x
def run(row):
    a = 0
    b = 0.0
""" + "    a += choose(row, 3)\n    b += choose(row, 2.5)\n" * 117 + """
    return a + b
print(run(Value(2)).hex())""")


def test_inline_success_keeps_original_bytes(monkeypatch):
    source = HEADER + "print(Weighted(7).step(1, 2))"
    tree = ast.parse(source)
    expected = graphs.Program().build(tree)
    monkeypatch.setattr(graphs, "CompactProgram", lambda *a: pytest.fail("unexpected retry"))
    assert graphs.lower(tree) == expected


def test_no_retry_on_unproved_effect(monkeypatch):
    source = HEADER + "def f(): print(1)\nprint(f())"
    monkeypatch.setattr(graphs, "CompactProgram", lambda *a: pytest.fail("unexpected retry"))
    assert graphs.lower(ast.parse(source)) is None


def test_limits_still_apply():
    source = HEADER + """def run(obj):
    a = 0
""" + "    a = obj.step(a, 2)\n" * 440 + """
    return a
print(run(Value(4)))"""
    assert graphs.lower(ast.parse(source)) is None


def test_syntax_analyzed_once_per_tree_even_on_retry(monkeypatch):
    source = HEADER + """def run(obj):
    a = 0
""" + "    a = obj.step(a, 2)\n" * 113 + """
    return a
print(run(Value(4)))"""
    tree = ast.parse(source)
    seen = []
    analyze = graphs.numeric.FunctionFacts

    def count(fn):
        seen.append(fn)
        return analyze(fn)

    monkeypatch.setattr(graphs.numeric, "FunctionFacts", count)
    assert graphs.lower(tree)
    assert len(seen) == len(set(seen))
    first = list(seen)
    seen.clear()
    assert graphs.lower(tree)
    assert seen == first


@pytest.mark.parametrize("body", [
    "global state", "yield 5", "del value", "import os", "def nested(): pass",
    "class Child: pass", "if (v := value): pass",
])
def test_skipped_bindings_remain_ineligible(body):
    source = HEADER + f"""def run(value):
    if False:
        {body}
    return value.step(7, 1)
print(run(Value(3)))"""
    assert graphs.lower(ast.parse(source)) is None

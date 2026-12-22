"""Reference lists preserve order and aliases through removal and growth."""
import ast

import pytest

from recompyler import _native_graphs as graphs
from test_native_graphs import check
from test_native_run import launch


ITEMS = """class Queue(list):
    pass
class Item:
    def __init__(self, n):
        super(Item, self).__init__()
        self.n = n
    def read(self, x):
        return self.n + x
class Child(Item):
    def __init__(self, n):
        super(Child, self).__init__(n * 3)
    def read(self, x):
        return super(Child, self).read(x) + 1
"""


@pytest.mark.parametrize("ctor", ["Queue()", "list()", "[]"])
@pytest.mark.parametrize("n", [1, 2, 3, 7, 8, 9, 63, 128])
def test_wrap_grow_and_drain(launch, ctor, n):
    check(launch, ITEMS + f"""
def run(n):
    q = {ctor}
    alias = q
    for i in range(n):
        q.append(Child(i))
    for i in range(n * 2 + 1):
        q.append(alias.pop(0))
    for i in range(n + 3):
        alias.append(Item(i))
    q[-1] = alias.pop(-2)
    total = 0
    for row in q:
        total = (total * 19 + row.read(3)) % 1000003
    for i in range(len(q)):
        total += alias.pop().n
    alias.append(Item(7))
    return total + q[0].n
print(run({n}))""")


def test_first_identity_duplicate_none_and_live_iteration(launch):
    check(launch, ITEMS + """
def run():
    a = Item(1)
    b = Item(1)
    q = [a, b, a, None]
    alias = q
    result = alias.remove(a)
    assert result is None
    assert q[0] is b
    q.remove(None)
    for i in range(10):
        alias.append(Child(i))
    n = 0
    for x in alias:
        n = n * 3 + x.n
        if len(q) > 6:
            q.remove(x)
    return n + q[-1].n
print(run())""")


def test_mutating_index_reloads_descriptor(launch):
    check(launch, ITEMS + """
def index(rows):
    rows.append(Item(37))
    return -1
def run():
    rows = []
    rows.append(Item(2))
    return rows.pop(index(rows)).n + rows[0].n
print(run())""")


def test_custom_record_method_is_not_a_list_operation(launch):
    check(launch, ITEMS + """
class Owner:
    def __init__(self):
        self.values = []
    def pop(self):
        return 42
print(Owner().pop())""")


def test_refill_reuses_storage(launch):
    check(launch, ITEMS + """
def run():
    a = Item(3)
    q = Queue()
    for i in range(1050000):
        q.append(a)
        a = q.pop()
    return a.n
print(run())""")


@pytest.mark.parametrize("expr", [
    "q.pop()", "q.pop(-1)", "q.pop(1)", "q.remove(None)", "q.remove(Item(5))",
    "super(Child, Item(3)).read(1)",
])
def test_replay_without_partial_output(launch, expr):
    check(launch, ITEMS + f"""
def run():
    q = Queue()
    x = Item(1)
    {expr}
    return x.n
print(1, run())""", native=False)


@pytest.mark.parametrize("declaration", [
    "class Q(list):\n    def pop(self): return 1",
    "class Q(list):\n    def __len__(self): return 2",
    "class Q(list):\n    size = 1",
    "class Q(list, Item): pass",
    "@wrap\nclass Q(list): pass",
    "class Q(list, metaclass=Meta): pass",
    "class Q(Queue): pass",
    "class Q(Item):\n    def __eq__(self, other): return True",
])
def test_list_subclass_and_equality_limits(declaration):
    tree = ast.parse(ITEMS + declaration + "\nq = Q()\nq.append(Item(1))\nprint(q.pop().n)")
    assert graphs.lower(tree) is None

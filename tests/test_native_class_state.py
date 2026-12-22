"""Ordered class binding and effective receiver checks for private records."""
import ast

import pytest

from recompyler import _native_graphs as graphs
from test_native_graphs import check
from test_native_run import launch


HEADER = """class Base:
    value = 17
    chosen = None
    @classmethod
    def get(cls, x=1):
        return cls.value + x
    @classmethod
    def combine(cls, x):
        return cls.get(x) * 3
    @classmethod
    def bump(cls):
        cls.value += 1
        return cls.value
    def __init__(self, n=0):
        self.n = n
    def read(self):
        return self.__class__.value + self.n
class Sub(Base):
    @classmethod
    def get(cls, x=1):
        return cls.value * x
class Leaf(Sub):
    pass
"""


def test_class_reads_and_shadowing_in_source_order(launch):
    check(launch, HEADER + """
a = Leaf(2)
first = a.combine(3)
Base.value = 23
second = Leaf.combine(5)
Sub.value = 4
third = a.read()
Base.value = 37
old = Leaf.value
Leaf.value = 9
print(first, second, third, old, a.combine(7), Sub.combine(7), Base.value)""")


def test_argument_order_and_snapshots(launch):
    check(launch, HEADER + """
def join(a, b, c):
    return a * 10000 + b * 100 + c
print(Base.value, join(Base.value, Base.bump(), Sub.value), Base.bump(), Base.value)""")


def test_alias_and_receiver_through_mutation(launch):
    check(launch, HEADER + """
Base.chosen = Leaf(3)
other = Sub.chosen
def update(row):
    row.n += 2
    return Base.chosen.read()
first = update(other)
Sub.chosen = Base(4)
second = update(Leaf.chosen)
print(first, second, Base.chosen.n, Leaf.chosen.n, other is Base.chosen)""")


@pytest.mark.parametrize("receiver", ["Base", "Sub", "Leaf"])
def test_classmethod_constructor_and_inherited_binding(launch, receiver):
    code = HEADER.replace("    value = 17", """    value = 17
    @classmethod
    def create(cls, n):
        return cls(n)""")
    check(launch, code + f"""
Sub.value = 11
obj = {receiver}.create(3)
print(obj.read(), obj.combine(4), isinstance(obj, Leaf))""")


def test_empty_instance_layout(launch):
    check(launch, """class Config:
    factor = 5
    alias = factor
    @classmethod
    def get(cls, x):
        return cls.factor * x + cls.alias
class Other(Config):
    factor = -2
print(Config.get(3), Other().get(4), Other().factor)""")


@pytest.mark.parametrize("n", [0, 1, 7, 113])
def test_method_updates_existing_cell(launch, n):
    check(launch, HEADER + f"""
Sub.value = 10
def run(n):
    total = 0
    for i in range(n):
        total += Base.bump() - Sub.bump()
        total += Leaf.combine(i)
    return total
print(run({n}), Sub.value, Base.value)""")


def test_shared_body_cannot_reuse_earlier_class_binding(launch):
    source = HEADER + """def compute(obj, x):
    return (obj.combine(x) + obj.read()) % 101
def first(row):
    total = 1
""" + "    total = compute(row, total)\n" * 41 + """
    return total
def second(row):
    total = 2
""" + "    total = compute(row, total)\n" * 41 + """
    return total
row = Leaf(5)
saved = first(row)
Sub.value = 43
print(saved, second(row))"""
    with pytest.raises(graphs.Decline):
        graphs.Program().build(ast.parse(source))
    check(launch, source)


def test_missing_receiver_replays_without_printing_prefix(launch):
    check(launch, HEADER + """
def read(obj):
    return obj.combine(1)
print(Base.value, read(None))""", native=False)


@pytest.mark.parametrize("source", [
    "def classmethod(fn): return fn\n" + HEADER + "print(Base.get(2))",
    HEADER.replace("    value = 17", "    classmethod = 3\n    value = 17") + "print(Base.get(2))",
    HEADER.replace("@classmethod", "@staticmethod") + "print(Base.get(2))",
    HEADER.replace("@classmethod", "@wrapper\n    @classmethod") + "print(Base.get(2))",
    HEADER.replace("def get(cls, x=1):", "def get(cls, x=1):\n        cls = Base") + "print(Base.get(2))",
    HEADER + "Base.get = 9\nprint(Base.value)",
    HEADER + "Base.value = 2.5\nprint(Base.value)",
    HEADER + "print(Leaf.bump())",
    HEADER + "def mutate(row):\n    old = row.value\n    row.value = 1\n    return old\nprint(mutate(Base()))",
    HEADER + "def mutate():\n    Base.new = 1\n    return Base.new\nprint(mutate())",
])
def test_unsupported_rebinding_and_decorators(source):
    assert graphs.lower(ast.parse(source)) is None

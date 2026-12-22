"""Closed callbacks use ordinary inline guards and tuple projection."""
from pathlib import Path
import runpy
import struct

import pytest


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


SCALAR = """def step(v):
    return v * 3 + 1
def apply(op, x):
    return op(x)
def through(action, x):
    return apply(action, x)
print(through(step, 11))
"""

TRANSFORM = """import sys
def weighted(pair):
    i, values = pair
    total = 0
    for j, x in enumerate(values):
        total += (i + j + 1) * 0.25 * x
    return total

def transform(action, xs):
    return [action((i, xs)) for i in range(len(list(xs)))]

def repeat(rounds):
    data = [3, -2, 7, 4, 1]
    for _ in range(rounds):
        data = transform(weighted, data)
    return data
print(repeat(int(sys.argv[1])))
"""


def test_closed_callback_forwarding():
    assert plan(SCALAR)
    assert plan(SCALAR.replace("op(x)", "op(v=x)"))


def test_length_only_conversion_shares_the_source_descriptor():
    direct = plan(TRANSFORM.replace("len(list(xs))", "len(xs)"))
    assert direct and direct == plan(TRANSFORM)
    assert direct == plan(TRANSFORM.replace("list(xs)", "tuple(xs)"))
    assert struct.unpack_from("<4I", direct)[1] == 1


@pytest.mark.parametrize("before, after", [
    ("i, values = pair", "i, values, extra = pair"),
    ("i, values = pair", "i, values = pair\n    print(i)"),
    ("i, values = pair", "i, values = pair\n    return pair"),
    ("i, values = pair", "i, values = pair\n    values[0] = 2"),
    ("return total", "return pair[0] + total"),
    ("transform(weighted, data)", "transform(missing, data)"),
    ("action((i, xs))", "action(i, xs)"),
    ("def weighted(pair):", "def weighted(pair, extra):"),
    ("return total", "return action(total)"),
])
def test_decline_unproved_tuple_consumers(before, after):
    assert plan(TRANSFORM.replace(before, after)) is None


@pytest.mark.parametrize("expression", ["op", "op(x, x)", "op(unknown=x)", "op.__name__", "op is step"])
def test_reject_callable_escape_or_invalid_call(expression):
    assert plan(SCALAR.replace("op(x)", expression)) is None


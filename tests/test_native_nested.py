"""Shared nested private calls, checked storage reuse and replay."""
import ast

import pytest

from recompyler import _native_graphs as graphs
from recompyler import _native_nested as nested
from recompyler import _stencil_ops as st
from test_native_graphs import check
from test_native_run import launch


def pipeline(body, run, depth=12):
    # Each level has its own caller state live across two different
    # continuations. Each stage also has scratch that dies before the call.
    pieces = [body]
    for i in range(1, depth + 1):
        pieces.append(f"""
def stage{i}(x, item):
    a = x + {i}
    b = a - {i + 1}
    c = b + 1
    d = c * 2
    e = d - x
    f = e + 1
    g = f - 1
    h = g - 1
    if h % 2 == 1:
        z = stage{i-1}(h + 1, item)
        return a + z
    z = stage{i-1}(g + 2, item)
    return b - z
""")
    return ''.join(pieces) + run.replace('pipeline(', f'stage{depth}(')


BASE = """class Counter:
    scale = 1
    def __init__(self, n):
        self.n = n
    def take(self, x):
        self.n += x * Counter.scale
        return self.n
class Reverse(Counter):
    def take(self, x):
        self.n -= x
        return self.n
def stage0(x, item):
    return item.take(x)
"""


def verify(launch, program, native=True):
    tree = ast.parse(program)
    first = graphs.Program()
    with pytest.raises(nested.Decline):
        first.build(tree)
    assert first.words >= st.STENCIL_MAX_SLOTS
    plan = graphs.lower(tree)
    assert plan and plan == graphs.lower(ast.parse(program))
    assert plan[1] <= st.STENCIL_MAX_SLOTS and len(plan[2]) <= st.STENCIL_MAX_INSTS
    check(launch, program, native)


@pytest.mark.parametrize('start,stop,step', [(-3, 86, 1), (201, -9, -3), (71, 13, 1)])
def test_nested_calls_and_stepped_cursors(launch, start, stop, step):
    verify(launch, pipeline(BASE, f"""
def run():
    u = Counter(7)
    v = Reverse(-2)
    total = 0
    for i in range({start}, {stop}, {step}):
        total += pipeline(i, u) + pipeline(i + 1, v)
    return total + u.n - v.n
print(run())
"""))


@pytest.mark.parametrize('index', [3, 8, 13])
def test_checked_private_lookup(launch, index):
    verify(launch, pipeline(BASE, f"""
def run(k):
    u = Counter(7)
    v = Reverse(-2)
    seed = pipeline(k, v)
    choices = {{8: u, 3: u, 3: v}}
    return pipeline(seed, choices[k])
print(run({index}))
"""), index != 13)


@pytest.mark.parametrize('initial,native', [(73, True), (1 << 53, False), (2 ** 53 + 1, False)])
def test_unobserved_numeric_kind(launch, initial, native):
    verify(launch, pipeline(BASE + """
class Gauge:
    def __init__(self, n):
        self.reading = n
    def halve(self):
        self.reading = self.reading / 2
""", f"""
def run():
    item = Counter(7)
    seed = pipeline(1, item)
    gauge = Gauge({initial})
    gauge.reading = gauge.reading + 1
    gauge.halve()
    if gauge.reading > 36:
        return pipeline(seed, item)
    return 42
print(run())
"""), native)


def test_caller_survives_nested_global_rebinding(launch):
    verify(launch, pipeline(BASE + """
target = Counter(4)
def replace():
    global target
    target = Reverse(27)
    return stage12(3, target)
""", """
def run():
    before = target
    target.n += replace()
    return before.n - target.n
print(run())
"""))

"""Private text, rebinding, inactive protocols and guarded record kinds."""
import ast

import pytest

from recompyler import _native_graphs as graphs
from test_native_graphs import check
from test_native_run import launch


HEADER = """class Row:
    marker = 1
    def __init__(self, name, n):
        self.name = name
        self.n = n
    def __repr__(self):
        print('shown')
        return self.name
    def __len__(self):
        print('length')
        return 0
    def __getitem__(self, index):
        print('index')
        return self.n
"""


def test_opaque_text_preserves_effects(launch):
    check(launch, HEADER + """
count = 0
def next_item(i):
    global count
    count += 1
    return i - count * 2
def run(n):
    total = 0
    for i in range(n):
        row = Row('part%s!' % next_item(i), i)
        clone = Row(row.name, row.n)
        total += clone.n
    return total
print(count, run(300), count)""")


def test_global_read_before_later_argument(launch):
    check(launch, HEADER + """
active = None
def swap(n):
    global active
    active = Row('label', n)
    return active
def pair(x, y):
    return x.n * 100 + y.n
a = swap(7)
print(pair(active, swap(9)), active.n, a.n)""")


def test_conditional_rebinding_and_local_shadow(launch):
    check(launch, HEADER + """
state = 41
def update(n):
    global state
    if n > 2:
        state += n
    return state
def local(state):
    state += 5
    return state
print(state, update(1), state, update(3), local(state), state)""")


def test_global_snapshot_in_range_and_class(launch):
    check(launch, HEADER + """
limit = 4
class Other:
    stop = limit
def advance():
    global limit
    limit += 1
    return limit
def run():
    total = 0
    for i in range(limit):
        total += advance()
    return total
print(limit, run(), Other.stop, limit)""")


@pytest.mark.parametrize('action', [
    'print(row.name)', 'print(row.name == "abc")', 'print(not row.name)',
    'print(row)', 'print(len(row))', 'print(not row)', 'print(row[0])',
    'print(row.name[0])', 'print(row.name is row.name)',
    'print("%s" % row)', 'print(row.n + row.name)',
    'print("text%" % row.n)', 'print("%s%s" % row.n)',
    'print(row.__repr__())',
])
def test_observed_text_or_protocol_declines(action):
    assert graphs.lower(ast.parse(HEADER + "row = Row('abc', 4)\n" + action)) is None


@pytest.mark.parametrize('body', [
    'global missing\n    missing = 1',
    'global n\n    n = Row("x", 3)',
    'global n\n    n = "text"',
    'global n\n    del n',
])
def test_uncertain_rebinding_declines(body):
    src = HEADER + 'n = 0\ndef f():\n    ' + body + '\nf()\nprint(n)'
    assert graphs.lower(ast.parse(src)) is None


@pytest.mark.parametrize('bad', [True, False])
def test_diagnostic_replay(launch, bad):
    check(launch, HEADER + f"""
def run(n):
    if n < 0:
        print("error", Row("failed", n))
    return n
print(run({-3 if bad else 3}))""", native=not bad)


MIXED = """class Code:
    group = 1
    def __init__(self, n):
        self.entry = n
    def get(self):
        return self.entry
class Ticket:
    def __init__(self, c):
        self.entry = c
    def read(self):
        return self.entry.get()
class Child(Ticket):
    pass
c = Code(17)
t = Child(c)
"""


def test_guarded_owner_and_inherited_read(launch):
    check(launch, MIXED + """
def compare(row, value):
    return row.entry == value
print(t.read(), c.get(), compare(t, c))""")


def test_guarded_owner_replay_after_alias_write(launch):
    check(launch, MIXED + """
def reset(alias):
    alias.entry = 27
reset(t)
print(c.get(), t.read())""", native=False)


def test_guarded_owner_replay_wrong_receiver(launch):
    check(launch, MIXED + """
def compare(row, value):
    return row.entry == value
print(compare(t, c), compare(c, c))""", native=False)


def test_format_operand_raises_before_dead_store(launch):
    check(launch, HEADER + """
def f(n):
    r = Row("n=%s" % (10 // n), 12)
    return r.n
print(f(0))""", native=False)

"""Integer record graphs run entirely on private checked storage."""
import ast
import subprocess
import sys

import pytest

from recompyler import _native_records as records
from test_native_run import launch, plan


BASE = """class Link:
    def __init__(self, value, following):
        self.following = following
        self.value = value
        self.items = [0] * 3
    def put(self, n):
        self.items[-1] = n
        return self.following
    def locate(self):
        return self
class Back(Link):
    def __init__(self, n, peer):
        Link.__init__(self, n, peer)
    def put(self, n):
        self.items[0] += n
        return self.following
"""


def compare(launch, source, *, native=True):
    tree = ast.parse(source)
    before = ast.dump(tree)
    assert records.lower(tree) is not None
    assert ast.dump(tree) == before
    assert plan(source) == plan(source.encode()) is not None
    expected = subprocess.run([sys.executable, '-I', '-c', source], capture_output=True)
    for fresh, mode in ((True, b'native-cold'), (False, b'native-run')):
        q = launch(source if fresh else None, bare=native and not fresh)
        assert q.returncode == expected.returncode, q.stderr
        assert q.stdout == expected.stdout
        if expected.returncode:
            error = expected.stderr.splitlines()[-1].split(b':', 1)[0]
            assert error in q.stderr
        if native:
            assert b'mode=' + mode in q.stderr, q.stderr
        else:
            assert b'mode=native-' not in q.stderr


@pytest.mark.parametrize('size', [0, 1, 3, 15, 49])
@pytest.mark.parametrize('step', [1, 3])
def test_links(launch, size, step):
    compare(launch, BASE + f"""
def run(n):
    a = Link(2, None)
    b = Back(3, a)
    a.following = b
    pool = [None] * 2
    pool[0], pool[-1] = a, b
    item = pool[0]
    for i in range(0, n, {step}):
        old = item
        item = item.put(i)
        assert old is item.following
        assert isinstance(old, Link)
    a.value, b.value = b.value, a.value
    return item.locate()
x = run({size})
print(isinstance(x, Back), x.value, x.items[0], x.items[-1], x.following.items[0])""")


def test_alias_at_call_entry(launch):
    compare(launch, BASE + """
def mutate(o):
    o.items[-1] = 75
    o.value = 13
    return o.value
def pair(x, y):
    return x*100 + y
a = Back(7, None)
b = a.items
n = pair(a.value, mutate(a))
print(n, b[2], a.value, a.following is None, a.locate() is a)""")


def test_shadowed_range_and_short_circuit(launch):
    compare(launch, BASE + """
FLAG = False
N = 4
STEPS = range(N)
def run(FLAG, N):
    a = Link(7, None)
    for i in STEPS:
        if FLAG and (a.following is None or a.following.value > 3):
            a.value += i
    return a.value + N
print(run(True, 23))""")


def test_null_and_inherited_guards(launch):
    compare(launch, BASE + """
x = Link(3, None)
print(isinstance(x.following, Link), x is not None, isinstance(x, Back), not x.following)""")


def test_fixed_integer_lists(launch):
    compare(launch, BASE + """
def f(x):
    other = x.items
    other[-3] += 4
    x.items[-1] = len(other) + 2
    return x.items[0] + other[-1]
print(f(Link(0,None)))""")


@pytest.mark.parametrize('body', [
    'print(a.items[3])', 'print(a.items[-4])', 'print(a.following.value)',
    'print(a.following.locate().value)', 'assert a is None\nprint(a.value)',
    'print(a.value * 9000000000000000000)',
    'print(a.items[0] // 0)', 'class Extra:\n    def missing(self): return 1\nprint(a.missing())',
    'def f(n):\n    if n: item = 1\n    return item\nprint(f(1), f(0))',
    'def f():\n    for i in range(500): x = Link(i, None)\n    return x.value\nprint(f())',
    'class Empty: pass\nprint(Empty().value)',
    'class Empty: pass\nprint(Empty().put(1).value)',
    'class Other:\n    def __init__(self): return a\nprint(Other().value)',
])
def test_runtime_replay(launch, body):
    compare(launch, BASE + 'a = Link(7, None)\na.put(12)\n' + body, native=False)


@pytest.mark.parametrize('body', [
    'class C:\n    def __del__(self): print(1)',
    'class C:\n    def __getattr__(self, key): return 0',
    'class C:\n    @property\n    def prop(self): return 7',
    'class C(Link, Back): pass',
    'class C:\n    def __init__(self): self.value = False\nx = C()',
    'def f(x): return f(x)\nf(a)', 'def f(x=print(1)): pass',
    'a = Link(9, None)', 'print(111)', 'range = 3', 'ord = 1', 'isinstance = 1',
    'def f(x): x.items[0] = x\nf(a)', 'def f(x): x.put = 3\nf(a)',
    'def f(x): x.value = x.following\nf(a)', 'def f(x): x.items = [None]\nf(a)',
    'def f(x): x.items[0] = 1.5\nf(a)', 'def f(x): x.value /= 2\nf(a)',
    'def f(x): x.items.append(1)\nf(a)',
    'FLAG = False\ndef f():\n    if FLAG:\n        def a(): pass\n    return a.value\nf()',
    'def f():\n    global a\n    a = None\nf()',
])
def test_reject_alias_or_effect_uncertainty(body, capsys):
    tree = ast.parse(BASE + 'a = Link(2, None)\n' + body + '\nprint(a.value)')
    assert records.lower(tree) is None
    assert capsys.readouterr().out == ''

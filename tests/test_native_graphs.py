"""Growing reference lists, nested record updates and reentrant calls."""
import ast
import subprocess
import sys

import pytest

from recompyler import _native_graphs as graphs
from test_native_run import launch


NODE = """class Node:
    def __init__(self, weight=1.0):
        self.children = []
        self.weight = weight
    def totals(self, scale):
        if len(self.children) == 0:
            return self.weight * scale, scale
        acc, norm = 0, 0
        for child in self.children:
            x, y = child.totals(scale * 0.875)
            acc += x
            norm += y
        return acc, norm
"""


def check(launch, source, native=True):
    tree = ast.parse(source)
    before = ast.dump(tree)
    assert graphs.lower(tree) is not None and ast.dump(tree) == before
    expected = subprocess.run([sys.executable, '-I', '-c', source], capture_output=True)
    for first, mode in ((True, b'native-cold'), (False, b'native-run')):
        result = launch(source if first else None, bare=native and not first)
        assert result.returncode == expected.returncode, result.stderr
        assert result.stdout == expected.stdout
        if native:
            assert b'mode=' + mode in result.stderr, result.stderr
        else:
            assert b'mode=native-' not in result.stderr
        if expected.returncode:
            assert expected.stderr.splitlines()[-1].split(b':', 1)[0] in result.stderr


@pytest.mark.parametrize('n', [1, 2, 3, 4, 5, 15, 16, 17, 255, 1025, 2751])
def test_list_resize_and_return_pair(launch, n):
    check(launch, NODE + f"""
def run(n):
    rows = []
    alias = rows
    for i in range(n):
        rows.append(Node(i*0.25))
        if i > 0:
            alias[(i-1)//2].children.append(rows[-1])
    x, y = alias[0].totals(2.0)
    return x/y
print(run({n}).hex())""")


@pytest.mark.parametrize('count', [0, 1, 3, 11, 29])
def test_multiple_call_sites_preserve_locals(launch, count):
    check(launch, """class Path:
    def __init__(self):
        self.history = []
    def count(self, n):
        if n < 2:
            return 1
        k = n + 2
        if n % 3 == 0:
            return self.count(n-1) + self.count(n-2) + k
        return self.count(n-1) + k
p = Path()
print(p.count(""" + str(count) + '))')


@pytest.mark.parametrize('zero', ['0.0', '-0.0', '5e-324', '-5e-324'])
def test_field_signed_zero_and_subnormal(launch, zero):
    check(launch, NODE + f"""
def sign(value):
    item = Node()
    item.weight = value
    x = item.weight * 1.0
    return x
print(sign({zero}).hex())""")


def test_iterate_while_growing(launch):
    check(launch, NODE + """
def walk():
    v = []
    alias = v
    v.append(Node())
    acc = 0.0
    for node in alias:
        acc += node.weight
        if len(v) < 515:
            v.append(Node(acc * 0.001))
    return acc
print(walk().hex())""")


def test_inner_reference_and_zero_transition(launch):
    check(launch, NODE + """
class Wrapper:
    def __init__(self):
        self.entry = Node(0)
def update(row):
    for i in range(200):
        row.entry.weight += i * 0.125
    return row.entry.weight * 1.0
print(update(Wrapper()).hex())""")


def test_alias_during_recursive_allocation(launch):
    check(launch, NODE + """
def branch(root, n):
    if n <= 0:
        return 1
    old = root.children
    left = Node(0.25)
    old.append(left)
    x = branch(left, n-1)
    old.append(Node(0.5))
    return x + branch(root.children[-1], n-1) + len(old)
print(branch(Node(), 9))""")


@pytest.mark.parametrize('body', [
    'print(a.children[0].weight * 1.0)',
    'print(a.children[-2].weight * 1.0)',
    'def f(n):\n    if n <= 0: return 1\n    return 1 + f(n-1)\nprint(f(620))',
    'def f(x):\n    x.weight = 0\n    return x.weight * -3\nprint(f(a) + 0.0)',
    'def f():\n    for i in range(220000): x = Node()\n    return 1\nprint(f())',
    'def f():\n    if len(a.children): x = 1.0\n    return x\nprint(f())',
    'def f(x):\n    x.weight = 0\n    return 1.0/x.weight\nprint(f(a))',
])
def test_replay_before_print(launch, body):
    check(launch, NODE + 'a = Node()\n' + body, native=False)


@pytest.mark.parametrize('body', [
    'def f(x): x.children.append(1)\nf(a)',
    'def f(x): x.children.append([1])\nf(a)',
    'def f(x): x.children[-1] = 1\nf(a)',
    'def f(x): x.weight = 4\nf(a)',
    'def f(x): return x.weight + 1\nf(a)',
    'def f(x): return -x.weight\nf(a)',
    'def f(x): return int(x.weight)\nf(a)',
    'def f(n): return f(n)\nf(1)',
    'def f(n):\n    if n: return 1\n    return f(2.5)\nf(3)',
    'def f(n):\n    if n: return 1,2\n    return 3\nf(1)',
    'def int(x): return 0',
    'import sys', 'for x in a.children: a.children.append(x)',
])
def test_declines(body, capsys):
    source = NODE + 'a = Node()\n' + body + '\nprint(1)'
    assert graphs.lower(ast.parse(source)) is None
    assert capsys.readouterr().out == ''

"""Private numeric state, call order, guarded loops and final rendering."""
import ast
import subprocess
import sys

import pytest

from recompyler import _native_numeric as numeric
from test_native_run import launch


HEADER = "from array import array\nimport math\n"
DRIVER = """class Series:
    size = 2 * 5
    def __init__(self, start):
        self.position = start
        self.data = array('d', [-0.0]) * self.size
    def advance(self):
        self.position += 1
        return self.position
    def sample(self, x):
        if x < 0:
            return -0.5 * self.advance()
        return math.cos(x / self.size) + self.advance()
    def run(self, n):
        data = self.data
        for i in range(n - 1, -1, -1):
            data[i] += self.sample(i - 3)
        return array('d', [data[i] * self.advance() for i in range(n)])
class Extras(Series):
    def unused(self, option=None):
        print(option)
registry = {'sample': (Series, Extras, 2 * 3)}
"""


def compare(launch, source, *, native=True):
    expected = subprocess.run([sys.executable, '-I', '-c', source], capture_output=True)
    for fresh, mode in ((True, b'native-cold'), (False, b'native-run')):
        result = launch(source if fresh else None, bare=native and not fresh)
        assert result.returncode == expected.returncode, result.stderr
        assert result.stdout == expected.stdout
        if expected.returncode:
            assert expected.stderr.splitlines()[-1] in result.stderr
        if native:
            assert b'mode=' + mode in result.stderr, result.stderr
        else:
            assert b'mode=native-' not in result.stderr


@pytest.mark.parametrize('size', [0, 1, 5, 10])
@pytest.mark.parametrize('collection', ['tuple', 'list'])
def test_series(launch, size, collection):
    compare(launch, HEADER + DRIVER + f"""
values = Series(8).run({size})
print({collection}(v.hex() for v in values))""")


@pytest.mark.parametrize('items', [
    '[-0.0, 0.0, 5e-324, -5e-324, 1.7976931348623157e308, 1e999, -1e999, 1e999 - 1e999]',
    '[1.0 / (1 + x) for x in range(1300)]', '[math.sin(i) for i in range(9, -8, -2)]',
])
def test_hex_format(launch, items):
    compare(launch, HEADER + f"a=array('d', {items})\nprint(tuple(x.hex() for x in a))")


def test_left_to_right(launch):
    compare(launch, HEADER + DRIVER + """
def combine(left, right):
    return left * 7 - right
s = Series(3)
a = s.data
a[-1] = combine(s.position, s.advance())
s.position, a[0] = s.advance(), s.position
a[0], a[-1] = a[-1], a[0]
print((s.data[0] * s.position + a[-1]).hex())""")


def test_range_arguments_snapshotted(launch):
    compare(launch, HEADER + """
a = array('d', [1]) * 7
start, stop, step = 0, len(a), 2
for i in range(start, stop, step):
    step = -1
    stop = 1
    a[i] += 1
    i = 5
print(list(t.hex() for t in a))""")


@pytest.mark.parametrize('body', [
    'a[-9] = 1', 'a[0] /= 0', 'for i in range(1, 4, 0): a[i] = 5',
    'if len(a) > 0: raise ValueError("no")', 'a[1] = 5000000000 * 5000000000',
    'if 9007199254740993 > 9007199254740992.0: a[1] = 11',
    "a[1] = math.sin(1e999)",
])
def test_replay(launch, body):
    compare(launch, HEADER + "a = array('d', [2.0, 3.0])\na[0] += 2\n" + body +
            "\nprint(tuple(t.hex() for t in a))", native=False)


def test_render_limit(launch):
    compare(launch, HEADER + "a=array('d', [i for i in range(4000)])\n"
            "print(tuple(t.hex() for t in a))", native=False)


@pytest.mark.parametrize('extra', [
    'a[0] = missing', 'print(a)', 'range = 11', 'a = array("d", [1])',
    'def f(x=print(3)): pass', '@print\ndef f(): pass', 'class Host:\n    print(0)',
    'class Host:\n    def __del__(self): print(1)', 'class C:\n    @property\n    def f(self): return 1',
    'class C:\n    def __init__(self):\n        if len(a): return\n        self.x = 1\nc = C()\na[0] = c.x',
    'def f(x): return f(x)\nf(1)', 'def f():\n    a[0] = n\n    n = 0\nn=3\nf()',
    'def f():\n    if len(a): return 1\na[0]=f()', 'if len(a): x = 3\na[0] = x',
    'd = {"foo": (print(1),)}', 'for i in range(1): b = array("d", [1])',
    'def f():\n    global a\n    a[0] = 3\nf()', 'a[0] = len([0])',
])
def test_decline_without_effects(monkeypatch, capsys, extra):
    monkeypatch.setattr(sys, 'builtin_module_names', (*sys.builtin_module_names, 'math', 'array'))
    tree = ast.parse(HEADER + "a=array('d', [1])\n" + extra + "\nprint(a[0])")
    before = ast.dump(tree)
    assert numeric.lower(tree) is None
    assert before == ast.dump(tree)
    assert capsys.readouterr().out == ''


def test_requires_known_provider(monkeypatch):
    monkeypatch.setattr(sys, 'builtin_module_names', ('math',))
    assert numeric.lower(ast.parse(HEADER + "a=array('d', [1])\nprint(a[0])")) is None


def test_budget_without_emitted_rows(monkeypatch):
    monkeypatch.setattr(sys, 'builtin_module_names', (*sys.builtin_module_names, 'math', 'array'))
    source = HEADER + "a = array('d', [0])\ndef f0(): pass\n"
    for i in range(1, 6):
        source += f'def f{i}():\n' + f'    f{i-1}()\n' * 6
    assert numeric.lower(ast.parse(source + 'f2()\nprint(a[0])')) is not None
    assert numeric.lower(ast.parse(source + 'f5()\nprint(a[0])')) is None

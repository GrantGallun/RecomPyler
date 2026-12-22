"""Variants of complete drivers, including checked replay after a partial result."""
import ast
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _native_programs
from test_native_opcode_worker import worker


ROOT = Path(__file__).resolve().parents[1]
planner = runpy.run_path(str(ROOT / "tools/_native_run.py"))


VALID = [
    """class Origin:
    def __init__(self, a):
        self.a = a
    def score(self):
        return self.a + 4
class Second(Origin):
    def __init__(self, x):
        super().__init__(x * 3)
class Third(Second):
    def score(self):
        return super().score() + 20
x = Third(-11)
print(x.score())
x.a = 10
print(x.score())
""",
    """class Label:
    def __init__(self, code):
        if code < 0:
            raise ValueError(f"bad code {code}")
        self.code = code
try:
    print(Label(82).code)
    Label(-27)
except ValueError as error:
    print(error)
finally:
    print("done")
""",
    """class Context:
    def __enter__(self):
        print("in")
        return "abc"
    def __exit__(self, kind, exc, tb):
        print("out")
        if isinstance(exc, IndexError):
            print(exc)
            return True
with Context() as word:
    print(word[1])
    print(word[12])
print("after")
""",
    """def parts(n):
    yield n * 2
    yield n + 1
def stream():
    for n in range(4):
        yield from parts(n)
it = stream()
print(next(it), next(it))
print(next(it), next(it), next(it))
""",
    """def sum_all(*items):
    s = 3
    for item in items:
        s += item
    return s
a = [13, -4, 18]
head, *rest = a
print(sum_all(*rest, *a))
del a[-1]
print(a, rest, head)
""",
    """def report(title, **kw):
    print(title)
    for key, value in kw.items():
        print(f'{key} = {value}')
a = {"hot": 3, "cold": 4}
b = {"cold": 17}
report('test', **{**a, **b})
""",
    """try:
    raise ExceptionGroup("test", [IndexError(), NameError(), IndexError()])
except* LookupError:
    print("lookup")
except* NameError:
    print("name")
""",
    """a = [3, 12, -3, 4]
b = {n ** 2 for n in a}
print(b)
b.add(100)
print(b)
""",
    """def calc(n):
    rows = [[0] * n for i in range(n)]
    for i in range(1, n):
        rows[i][0] = i
        for j in range(1, n):
            rows[i][j] = max(rows[i-1][j], rows[i][j-1]) + 1
    return rows[n-1][-1]
x = {1: 4}
print(calc(4))
print(x)
""",
    """def change():
    global current
    current = 21
current = 20
print(current)
change()
print(current)
""",
    """d = {"first": 1, "next": 2}
while True:
    try:
        print(d.popitem())
    except KeyError:
        print("done")
        break
""",
    """a = ["start", "end"]
print(a)
del a[1]
print(a)
""",
]


@pytest.mark.parametrize("source", VALID)
def test_complete_program(source, worker, tmp_path):
    assert _native_programs.lower(ast.parse(source))
    assert planner["plan"](source)
    engine, env = worker
    script = tmp_path / "program.py"
    script.write_text(source, encoding="utf8")
    expected = subprocess.check_output([sys.executable, "-I", "-B", script], env=env)
    for route in ("child", "native", "reused"):
        response = engine.run(script, [], timeout=20)
        assert response.route == route
        assert response.returncode == 0 and not response.stderr
        assert response.stdout == expected


INDEXED = [
    """offsets = {3: 1}
print(["wrong", "right"][offsets[3]])
print("abcd"[offsets[3]])
""",
    """k = 7
offsets = {5: 2}
i = offsets[k - 2]
a = [10, 20, 30]
del a[i]
print(a)
for j in range(i):
    print(j)
""",
    """x = 8
offsets = {9: x - 7}
print({offsets[9], 0})
print(max(0, offsets[9]))
""",
    """x = 9
offsets = {3: 7}
print(offsets[x // 3])
""",
    "d = {3: 1}\nx = 9\nprint('ab'[d[x // 3]])",
    "d = {3: 1}\nx = 9\nfor i in range(d[x // 3]): print(i)",
    "d = {-3: 1}\nx = 7\nprint('ab'[d[x // -3]], x % -3)",
    "d = {-2: 1}\nx = -7\nprint('ab'[d[(x >> 2) | 0]])",
    "d = {6: 1}\nx = 7\nx &= 3\nprint('ab'[d[(x << 1) ^ 0]])",
]


@pytest.mark.parametrize("source", INDEXED)
def test_integer_map_lookup_preserves_value(source, worker, tmp_path):
    assert _native_programs.lower(ast.parse(source))
    engine, env = worker
    script = tmp_path / "lookup.py"
    script.write_text(source)
    expected = subprocess.check_output([sys.executable, "-I", "-B", script], env=env)
    for route in ("child", "native", "reused"):
        response = engine.run(script, [], timeout=20)
        assert response.route == route
        assert response.returncode == 0 and not response.stderr
        assert response.stdout == expected


@pytest.mark.parametrize("source", [
    "d = {3: 1}\nx = 0\nprint('ab'[d[9 // x]])",
    "d = {3: 1}\nx = 1 << 34\nfor i in range(d[x * x]): print(i)",
    "d = {3: 1}\nx = 1\nprint('ab'[d[x << 1000000000]])",
    "d = {3: 1}\nx = 7\nprint('before')\nprint(d[x // 3])",
    "d = {3: 1}\nprint('before')\nprint(d[4])",
    "d = {}\nprint('before')\nrange('bad')\nprint('after')",
    "d = {}\nrange([], 3)\nprint('after')",
    "try:\n    range(2.5)\nexcept TypeError:\n    print('caught')\nprint('end')",
])
def test_decline_unproven_map_index_or_invalid_range(source):
    assert _native_programs.lower(ast.parse(source)) is None


@pytest.mark.parametrize("source", [
    "import os\nprint(os.getcwd())",
    "class A:\n    def __del__(self): print('bye')\na=A()\nprint(1)",
    "class A:\n    @property\n    def x(self): return 2\na=A()\nprint(a.x)",
    "class A:\n    def __bool__(self): return False\na=A()\nif a: print(1)",
    "class A:\n    def __exit__(self, *args): print(args)\na=A()\nprint(1)",
    "class A:\n    def __exit__(self, k, v, tb): return tb\na=A()\nprint(1)",
    "a = {1: 4}\nprint(locals())",
    "a = {'x', 'y', 'z'}\nprint(a)",
    "a = [1]\ndel a[3]\nprint(a)",
    "a = (1, 2)\ndel a[0]\nprint(a)",
    "a = [1]\nx, *mid, z = a\nprint(x)",
    "a = {}\nprint('side effect')\nraise ValueError('bad')",
    "a = {}\nprint('first')\nwhile True: pass",
    "def f(**kw): print(kw)\na = {'x': 1}\nf(**a, **a)",
    "def f():\n    try: yield 3\n    finally: print('cleanup')\ng=f()\nprint(next(g))",
    "def f():\n    yield 1\ng=f()\nprint(next(g))\nprint(next(g))",
    "try: raise ExceptionGroup('x', [ValueError()])\nexcept* TypeError: print(1)",
    "try: raise ExceptionGroup('x', [ValueError()])\nexcept* ExceptionGroup: print(1)",
    "a = []\nprint(a, end='')",
    "a = [0] * 10000\nprint(a)",
    "a = {}\nprint(set(map(str, range(4))))",
])
def test_decline_incomplete_program(source):
    assert _native_programs.lower(ast.parse(source)) is None


def test_guard_failure_restarts_without_partial_output(worker, tmp_path):
    source = """def product(a):
    return a * a
data = {"a": 4}
print("one line")
print(product(1 << 34))
"""
    engine, env = worker
    script = tmp_path / "program.py"
    script.write_text(source)
    expected = subprocess.check_output([sys.executable, "-I", "-B", script], env=env)
    for _ in range(3):
        response = engine.run(script, [], timeout=20)
        assert response.route == "child"
        assert response.returncode == 0 and not response.stderr
        assert response.stdout == expected

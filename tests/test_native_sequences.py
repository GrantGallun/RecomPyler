"""Independent controls for closed private sequence plans."""
import ast
import subprocess
import sys

import pytest

from recompyler import _native_sequences as seq
from test_native_engine import engine, settings
from test_native_run import launch


IMPORT = 'from bisect import bisect\n'


def arrangements(n, take):
    return IMPORT + f"""
def choose(source, remaining, path, output, rank=bisect):
    if remaining == 0:
        word = ''.join(map(str, path))
        output.insert(rank(output, word), word)
        return
    for digit in source:
        other = source[:]
        other.remove(digit)
        child = path[:]
        child.append(digit)
        choose(other, remaining - 1, child, output)

rows = []
choose(list(range({n})), {take}, [7], rows)
print(rows)
"""


def traversal(n, fan):
    return f"""
def visit(children, node, depth, counts):
    counts[depth] = counts[depth] + 1
    if depth > 0:
        for index in children[node]:
            visit(children, index, depth - 1, counts)

graph = [[(x+y+1)%13 for y in range({fan})] for x in range(13)]
counts = [0]*{n+1}
visit(graph, min(frozenset([7, 3])), {n}, counts)
print(counts)
"""


def compare(launch, source, native=True):
    tree = ast.parse(source)
    original = ast.dump(tree)
    spec = seq.lower(tree)
    assert ast.dump(tree) == original
    if native:
        assert spec is not None and spec == seq.lower(ast.parse(source))
    ref = subprocess.run([sys.executable, '-I', '-c', source], capture_output=True, timeout=15)
    for first, expected in [(True, b'native-cold'), (False, b'native-run')]:
        r = launch(source if first else None, bare=native and not first)
        assert (r.returncode, r.stdout) == (ref.returncode, ref.stdout), r.stderr
        if native:
            assert not ref.returncode and b'mode=' + expected in r.stderr, r.stderr
        else:
            assert b'mode=native-' not in r.stderr
            if ref.returncode:
                assert ref.stderr.splitlines()[-1].split(b':')[0] in r.stderr


@pytest.mark.parametrize('n,k', [(0, 0), (1, 2), (3, 2), (5, 3), (6, 4)])
def test_shared_strings(launch, n, k):
    compare(launch, arrangements(n, k))


@pytest.mark.parametrize('n,k', [(0, 1), (4, 2), (8, 3), (10, 3)])
def test_no_library_recursion(launch, n, k):
    compare(launch, traversal(n, k))


@pytest.mark.parametrize('values', [
    [-1, -2, -1, -3], [8, 0, 32, 16, 24], list(range(16, 0, -1)),
    [999999999, 7, 15, 7, -1, 63, -2, 127, -128, -256, 8191, 255],
])
def test_small_set_order(launch, values):
    compare(launch, IMPORT + f'print(list(set({values})))')


@pytest.mark.parametrize('body', [
    """def run(v):
    out = []
    for x in v:
        out.append(x)
        v = [9]
    return out
print(run([1, 2, 3]))""",
    """def run(v):
    out = []
    for x in v:
        out.append(x)
        if len(v) < 6:
            v.append(3)
    return out
print(run([1, 2]))""",
    """def run(x):
    stream = (x*3 for x in range(4))
    values = [x + y for y in stream]
    return values
print(run(91))""",
    """def mark(s, xs):
    for i in s:
        xs[i] = fill
fill = 7
data = [3]*63
mark(frozenset([0, 13, 62, 13]) - frozenset([0]), data)
print(data)""",
    """def run(a):
    b = a
    c = a[:-1]
    b[-1] = 7
    c.insert(-100, b[-1])
    c.append(a[-1])
    return c
print(run([2, 3, 5]))""",
    """def table(x, m={1:9, 2:5, 2:7}):
    return [m[y] for y in x if y in m]
print(table([0, 2, 1, 6/2, 4/2]))""",
    """a = ['06','15','2345678901']
s = '501'[::-1]
a.insert(bisect(a, s), s)
assert a == ['06','105','15','2345678901']
print(a)""",
    """def count(n, v):
    if n > 0:
        count(n-1, v)
    v.append(n)
out = []
count(63, out)
print(out)""",
])
def test_value_and_effect_order(launch, body):
    compare(launch, IMPORT + body)


@pytest.mark.parametrize('body', [
    'a = [1,2]\na.remove(3)\nprint(a)',
    'print(min(frozenset([])))', 'print(len(frozenset([63])))',
    'print(len(frozenset([-1])))', 'print(list(set(list(range(17)))))',
    'a = [4]\nprint(a[-2])', 'a = [4]\na[1] = 2\nprint(a)',
    'a = ["12"]\nassert a == ["21"]\nprint(a)',
    'a = [9, 10]\nprint(["".join(map(str, a))])',
    'print(9007199254740991 + 1)', 'print(1000000000 * 1000000000)',
    'print({2:4}[7])', 'print(2 // 0)', 'print([0]*30000)',
    'def f(i, a):\n    if i > 0:\n        f(i-1,a)\n    a.append(i)\na=[]\nf(65,a)\nprint(a)',
])
def test_guard_replays_all_output(launch, body):
    compare(launch, IMPORT + body, False)


@pytest.mark.parametrize('body', [
    'a = [1, 4/2]\nprint(a)', 'print([1,2][2/2])', 'print(list(range(4/2)))',
    'print(frozenset([1]))', 'print(1/2)', 'print([1,"2"])',
    'def len(x): return 5\nprint(len([1]))', 'print(1)\nprint(2)',
    'a = [1]\nb = a\nb.append(2/2)\nprint(a)',
    'def run(x):\n    for i in range(2):\n        x = x+2/2\n    return x\nprint(run(2))',
    'def f(x, a):\n    if x>0:\n        a.append([x])\n        f(x-1,a)\na=[]\nf(2,a)\nprint(len(a))',
    'def f(s):\n    for i in s:\n        return i\n    return 0\nprint(f(frozenset([1])))',
    'def f(x):\n    a = (i for i in x)\n    return 3\nprint(f(9))',
    'def f(x):\n    if x>0:\n        y=7\n    return y\nprint(f(0))',
    'def f(x):\n    for a in x:\n        x.append(a)\n    return a\nprint(f([]))',
    'from bisect import bisect_left\nprint(bisect_left(["3"],"4"))',
])
def test_decline_unproved_layout_or_effect(body):
    assert seq.lower(ast.parse(IMPORT + body)) is None


def test_import_origin_on_worker_reuse(engine, tmp_path):
    script = tmp_path / 'example.py'
    script.write_text(arrangements(3, 2))
    for expected in ('child', 'native', 'reused'):
        assert engine.run(script).route == expected
    (tmp_path / 'bisect.py').write_text("raise RuntimeError('changed provider')\n")
    r = engine.run(script)
    assert r.route == 'child' and r.returncode and b'changed provider' in r.stderr

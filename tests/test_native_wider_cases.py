"""Standalone coverage beyond the first 51 opcode witnesses."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _native_bindings, _native_extrema, _native_integer_math
from recompyler._native_bindings import normalize
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
DEFAULT = """\
def squares(n: int = 9) -> list[int]:
    return [i * i for i in range(n)]
print(len(squares()) + len(squares(n=2)))
"""
SETS = """\
def score(left, right, add=False):
    match left:
        case set() if isinstance(right, set):
            n = len(left.intersection(right))
            if add:
                d = len(left) + len(right)
            else:
                d = len(left.union(right))
            return n / d
        case _:
            return -1
if __name__ == '__main__':
    first = {'z', 'z', 'snow', 'x'}
    second = {'x', 'snow', 'rain'}
    print(score(first, second))
"""
SEARCH = """\
import math
def distance(a, b):
    return a + b
def choose():
    goal = 18
    end = math.isqrt(goal) + 1
    points = ((u, v) for u in range(end) for v in range(2, end))
    rank = lambda p: abs(distance(*p) - 5)
    pair = min(points, key=rank)
    return pair[0]*10 + pair[1]
print(choose())
"""
CASES = [
    DEFAULT, SETS, SEARCH,
    """def f(s):
    seen = {ch for ch in s.lower() if ch.isalpha()}
    return len(seen) + int('a' in seen)
print(f('Aa0!!XYza'))""",
    """def f(s):
    return sum(i * ord(ch) for i, ch in enumerate(s, 3))
print(f('azbaa'))""",
    """def f(n):
    if not isinstance(n, int) or n < 0:
        raise ValueError('negative')
    return n & ~(n - 1)
print(f(56))""",
    "from math import isqrt\ndef f(x): return isqrt(x)\nprint(f(80))",
    "import math\ndef f(n): return math.isqrt(n)\nprint(f(4503599627370495))",
    "def f(): return len({'a', 'x', 'x'}.union({'x','b','c'}))\nprint(f())",
    SEARCH.replace("min(", "max("),
    """def f():
    a = {'a', 'a', 'b'}
    a.add('q')
    b = {'b', 'q'}
    return len(a.union(b)) + len(a.intersection(b)) + int('a' in a)
print(f())""",
    """def f():
    a = {1, 3, 4}
    b = {2, 3, 5}
    return 10*len(a.intersection(b)) + len(a.union(b))
print(f())""",
    "import math\ndef f(): return math.lcm(*range(1, 9)) + math.comb(8, 4)\nprint(f())",
]


@pytest.mark.parametrize("source", CASES)
def test_wider_plans(source):
    assert plan(source)


@pytest.mark.parametrize("annotation", ["f()", "obj.type", "list[side()]", "dict[str, int]"])
def test_binding_rejects_unproven_annotations(annotation):
    assert normalize(ast.parse(DEFAULT.replace("list[int]", annotation))) is None


@pytest.mark.parametrize("source", CASES)
def test_wider_worker(tmp_path, source):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires a portable launcher")
    app = tmp_path / "app.py"
    app.write_text(source, encoding="utf8")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    ref = subprocess.run([sys.executable, "-I", "-B", app], env=env, capture_output=True, check=True)
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for route in ("child", "native", "reused"):
            result = engine.run(app, [], timeout=20)
            assert result.route == route
            assert (result.returncode, result.stdout, result.stderr) == (0, ref.stdout, ref.stderr)


@pytest.mark.parametrize("old,new", [
    ("range(end)", "range(0)"),
    ("range(2, end)", "range(u, end)"),
    ("range(end)", "range(0, end, 0)"),
    ("pair[1]", "pair[2]"),
    ("pair[1]", "len(points)"),
    ("pair[1]", "rank(pair)"),
    ("key=rank", "key=rank, default=(1, 2)"),
    ("def choose():", "def choose(math):"),
    ("import math", "import sys as math"),
    ("def choose():", "def choose(min):"),
])
def test_reject_unsafe_extrema(old, new):
    assert _native_extrema.normalize(ast.parse(SEARCH.replace(old, new))) is None


@pytest.mark.parametrize("old,new", [
    ("'rain'", "'snow', 1"),
    ("second = {'x', 'snow', 'rain'}", "second = [1, 2]"),
    ("set() if", "list() if"),
    ("isinstance(right, set)", "isinstance(right, list)"),
    ("print(score", "alias = score\n    print(score"),
    ("case _:", "case _:\n            yield 1"),
    ("case _:", "case _:\n            len = 1"),
])
def test_unproved_set_cases(old, new):
    assert not plan(SETS.replace(old, new))


@pytest.mark.parametrize("source", [
    "def f(math): return math.comb(5, 1)",
    "def f(): return math.comb(2048, 4)",
    "def f(): return math.comb(70, 35)",
    "def f(): return math.comb(-1, 2)",
    "def f(): return math.lcm(*range(0, 4, 0))",
    "def f(): return math.lcm(*range(0, 1000))",
    "def f(range): return math.lcm(*range(1, 5))",
    "def f(): return [math.comb(7, i) for i in range(8)]",
    "math.comb = other\ndef f(): return math.comb(6, 3)",
])
def test_unproven_math_calls_are_not_evaluated(source):
    assert _native_integer_math.normalize(ast.parse("import math\n" + source)) is None


@pytest.mark.parametrize("source,pass_module", [
    (SETS, _native_bindings), (SEARCH, _native_extrema),
    (SEARCH.replace("min(", "max("), _native_extrema),
    (SEARCH.replace("range(end)", "range(4, -1, -1)"), _native_extrema),
])
def test_closed_transforms_preserve_results(source, pass_module, capsys):
    tree = ast.parse(source)
    original = ast.dump(tree, include_attributes=True)
    candidate = pass_module.normalize(tree)
    assert candidate and ast.dump(tree, include_attributes=True) == original
    exec(compile(tree, "<reference>", "exec"), {"__name__": "__main__"})
    expected = capsys.readouterr()
    exec(compile(candidate, "<lowered>", "exec"), {"__name__": "__main__"})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("rhs", ["b, a + b", "b, 3 * b + a", "b, a"])
def test_ordinary_function_stencil_preserves_loaded_rhs(tmp_path, rhs):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires a portable launcher")
    script = tmp_path / "rotation.py"
    script.write_text(f"""def rotate(n=17):
    a, b = 2, 5
    while n:
        a, b = {rhs}
        n -= 1
    return a - b
print(rotate())
""")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    reference = subprocess.check_output([sys.executable, "-I", "-B", script], env=env)
    for _ in range(2):
        result = subprocess.run([launcher, "run", "--stats", script], capture_output=True,
                                check=True, env=env, timeout=20)
        assert result.stdout == reference
        assert b"rotate" in result.stderr


@pytest.mark.parametrize("body, value, args", [
    ("return math.isqrt(n)", "int(sys.argv[1])", ("81", "-1", "24")),
    ("return len({x for x in n if x.isalpha()})", "sys.argv[1]", ("a1aB", "\u00e9", "Foo.")),
    ("if not isinstance(n, int) or n < 0: raise ValueError('negative')\n    return ~n",
     "int(sys.argv[1])", ("15", "-2", "10")),
])
def test_worker_restarts_before_exposing_results(tmp_path, body, value, args):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires a portable launcher")
    script = tmp_path / "guard.py"
    script.write_text(f"import math\nimport sys\ndef f(n):\n    {body}\nprint(f({value}))\n")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for arg, route in zip((args[0], *args), ("child", "native", "child", "reused")):
            ref = subprocess.run([sys.executable, "-I", "-B", script, arg], capture_output=True, env=env)
            result = worker.run(script, [arg], timeout=20)
            assert result.route == route
            assert (result.returncode, result.stdout) == (ref.returncode, ref.stdout)
            if ref.returncode:
                assert result.stderr.count(b"ValueError:") == 1
            else:
                assert not result.stderr

import ast
from pathlib import Path
import runpy
import pytest

ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]

APP = """def pairs(numbers, size=None):
    k = len(numbers)
    if size is None:
        size = k
    order = list(range(size))[::-1]
    yield tuple(order)
    for i in range(size):
        order[i] += 1
        yield tuple(order)

def keep(n):
    keys = range(n)
    for row in pairs(keys):
        if n == len(set(row[j] + j for j in keys)):
            yield row

print(list(keep(5)))
"""


def test_delayed_yields_snapshot_each_row():
    assert plan(APP)
    from recompyler._native_sinks import normalize
    tree = ast.parse(APP)
    before = ast.dump(tree, include_attributes=True)
    candidate = normalize(tree)
    assert candidate and ast.dump(tree, include_attributes=True) == before
    for n in (0, 1, 4, 7):
        env = {}
        exec(compile(ast.Module(body=candidate.body[:-1], type_ignores=[]), "<test>", "exec"), env)
        scope = {}
        exec(APP.split("print(")[0], scope)
        assert env["keep"](n) == list(scope["keep"](n))


def test_multiple_scalar_suspensions_and_early_return():
    assert plan("""def produce(items):
    yield -1
    for i in items:
        if i == 6:
            return
        yield i * 3
        yield i + 2
def filtered(n):
    for x in produce(range(n)):
        if x % 2:
            yield x
print(list(filtered(15)))
""")


@pytest.mark.parametrize("old, new", [
    ("yield row", "yield row\n            yield row"),
    ("yield tuple(order)", "yield order"),
    ("yield tuple(order)", "answer = yield tuple(order)"),
    ("yield tuple(order)", "yield from order"),
    ("k = len(numbers)", "print(numbers)\n    k = len(numbers)"),
    ("size=None", "size=print(1)"),
    ("if size is None", "if size is not None"),
    ("size = k", "size = size + 1"),
    ("for row in", "for pairs in"),
    ("if size is None", "if size is numbers"),
    ("pairs(keys)", "pairs(keys, 2)"),
    ("yield row", "row[0] = 5\n            yield row"),
    ("print(list", "list = tuple\nprint(list"),
    ("print(list", "print(next"),
    ("def keep(n)", "def keep(n, len)"),
    ("    yield tuple(order)", "    try:\n        yield tuple(order)\n    finally:\n        print(1)"),
])
def test_unproven_protocol_keeps_original(old, new):
    from recompyler._native_sinks import normalize
    assert normalize(ast.parse(APP.replace(old, new, 1))) is None



@pytest.mark.parametrize("source", ["range(n)", "range(-5,n)", "range(11,n,-3)", "range(-5,n,3)"])
def test_checked_range_length(source):
    assert plan(f"def size(n): return len({source})\nprint(size(7))")

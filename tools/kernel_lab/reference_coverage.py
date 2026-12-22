"""Controlled object traversals and isolated library functions."""
from pathlib import Path


def reference_cases():
    setup = """
key = object()
other = []
data = [key, None, other, 0, False, key, {}, b'hi'] * 4096
values = [1, other, 2, 3, 4, 5, 6, 7] * 4096
mask = (None, key, other, 0, None, key, other, None) * 4096
lookup = {'a': key, 'b': other, 'c': None}
keys = ['a', 'c', 'b', 'a'] * 8192
"""
    for name, params, body, args, output, expected in (
        ("identity", "items, target", """
    n = 0
    for item in items:
        if item is target:
            n += 1
    return n
""", "data, key", "result", 48),
        ("zip", "items, markers", """
    n = 0
    for x, y in zip(items, markers):
        n += x is not y
    return n
""", "data, mask", "result", 48),
        ("select", "items, default", """
    found = default
    for item in items:
        if item is not None:
            found = item
    return found
""", "data, key", "result is data[-1]", 48),
        ("guarded_sum", "items, weights", """
    n = 0
    for item, weight in zip(items, weights):
        if item is not None:
            n += weight
    return n
""", "data, values", "result", 48),
        ("mapping", "table, order", """
    return [table[k] for k in order]
""", "lookup, keys", "(len(result), result[0] is key, result[2] is other)", 48),
        ("mask", "items, markers", """
    return [x for x, marker in zip(items, markers) if marker is not None]
""", "data, mask", "(len(result), result[1] is other)", 48),
        ("replace", "items, target, replacement", """
    out = []
    for item in items:
        if item is target:
            out.append(replacement)
        else:
            out.append(item)
    return out
""", "data, key, other", "(len(result), result[0] is other, result[2] is other)", 48),
        ("fallback", "items", """
    total = 0
    for x in items:
        if x is not None:
            total += x
    return total
""", "[1, 2, None, 2**90]", "result", 48),
    ):
        yield f"ref_{name}", setup + f"""
def kernel({params}):
{body}
outputs = []
for _ in range(48):
    result = kernel({args})
    outputs.append({output})
print(outputs)
""", expected

    yield from projection_cases()
    for name, expression in (
        ("any", "any(r.enabled and r.amount > 5 for r in rows if r)"),
        ("all", "all(not r.enabled or r.amount <= 5 for r in rows if r)"),
    ):
        yield "ref_" + name, f"""
class Record:
    def __init__(self, enabled, amount):
        self.enabled = enabled
        self.amount = amount

def kernel(rows):
    return {expression}

rows = [None, Record(False, object()), Record(True, 4), Record(True, 0.5)] * 8192
rows.append(Record(True, 2**100))
print([kernel(rows) for _ in range(48)])
""", 48


def projection_cases():
    setup = """
class Row:
    def __init__(self, payload):
        self.payload = payload

class Slot:
    __slots__ = ("payload",)
    def __init__(self, payload):
        self.payload = payload

marker = object()
values = (marker, None, [], b'data', {}, False, marker, 'str')
rows = [(Slot if i & 1 else Row)(values[i % 8]) for i in range(2048)] * 16
nested = [Row(row) for row in rows[:2048]] * 16
items = [[row.payload] if i & 1 else (row.payload,) for i, row in enumerate(rows[:2048])] * 16
ids = [0, -2, 2, 5] * 8192
table = dict.fromkeys(range(8192), marker)
types = [type('Record' + str(i), (Row,), {}) for i in range(8)]
many = [cls(values[i]) for i, cls in enumerate(types)] * 4096
"""
    for name, params, expr, args, expected in (
        ("fields", "rows", "r.payload for r in rows", "rows", 48),
        ("polymorphic", "rows", "r.payload for r in rows", "many", 48),
        ("nested", "rows", "r.payload.payload for r in rows", "nested", 48),
        ("indirect", "rows, ids", "rows[i].payload for i in ids", "rows, ids", 48),
        ("rows", "rows", "r[0] for r in rows", "items", 48),
        ("filtered", "rows", "r.payload for r in rows if r.payload is not None", "rows", 48),
        ("sparse", "table, ids", "table[i] for i in ids", "table, [0, 10]", 48),
    ):
        yield "ref_" + name, setup + f"""
def kernel({params}):
    return [{expr}]

outputs = []
for _ in range(48):
    result = kernel({args})
    outputs.append((len(result), result[0] is marker, result[1] is marker, result[-1] is False))
print(outputs)
""", expected


def library_cases():
    """Extract original functions from installed FontTools, with fixed inputs."""
    from importlib.util import find_spec
    if __package__:
        from .bench_numeric_inputs import definitions
    else:
        from bench_numeric_inputs import definitions
    root = Path(find_spec("fontTools").origin).parent / "varLib"
    setup = """
point = []
pool = [None, point, {}, b'abc', 100000, None, 0.5, point] * 4096
indices = [7, 1, -2, 0] * 8192
"""
    for file, fn, args in (("models.py", "nonNone", "pool"),
                           ("builder.py", "_reorderItem", "pool, indices")):
        yield "font_" + fn, definitions(root / file, [fn]) + setup + f"""
out = []
for _ in range(48):
    result = {fn}({args})
    out.append((len(result), result[0] is point, result[1] is point))
print(out)
"""

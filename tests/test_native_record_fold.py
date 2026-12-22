from pathlib import Path
import runpy
import pytest

plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]

APP = """class Pair:
    def __init__(self, t):
        self.lo = 8 - t
        self.hi = t * 2
    def shift(self):
        self.lo += 5
        self.hi -= 3
    def accumulate(self, row):
        self.lo = row.lo if self.lo > row.lo else self.lo
        self.hi += row.hi
        return self
    def __repr__(self):
        return f'[{self.hi!r},{self.lo!s}]'

def merge(data):
    best = data[0]
    for record in data[1:]:
        best = best.accumulate(record)
    return best

def run(size):
    data = [Pair(i) for i in range(size)]
    for obj in data:
        obj.shift()
    return merge(data)
print(run(12))
"""


@pytest.mark.parametrize("size", [1, 2, 17])
def test_fuse_fields_in_order(size, capsys):
    source = APP.replace("run(12)", f"run({size})")
    assert plan(source)
    from recompyler._native_record_fold import normalize
    import ast
    exec(compile(normalize(ast.parse(source)), "<new>", "exec"), {})
    assert capsys.readouterr().out == f"[{size*(size-1)-3*size},{14-size}]\n"


@pytest.mark.parametrize("old,new", [
    ("run(12)", "run(0)"), ("run(12)", "run(1 / 0)"),
    ("return self", "return row"), ("self.lo += 5", "self.lo += side_effect()"),
    ("self.hi -= 3", "self.hi = self"), ("self.lo = 8", "self.lo = prior"),
    ("data[1:]", "data[2:]"), ("data[0]", "data[-1]"),
    ("class Pair:", "class Pair:\n    def __del__(self): print(1)"),
    ("obj.shift()", "obj.shift()\n        print(obj)"),
    ("def shift(self)", "@custom\n    def shift(self)"),
    ("self.lo = 8", "row.lo = 8"), ("self.lo = row.lo", "row.lo = row.lo"),
])
def test_retained_or_effectful_objects_decline(old, new):
    import ast
    from recompyler._native_record_fold import normalize
    assert normalize(ast.parse(APP.replace(old, new, 1))) is None

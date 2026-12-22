from pathlib import Path
import ast
import runpy

import pytest

plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]

APP = """def fold(left, right):
    result = 0
    for x, y in zip(left, right):
        result += x - y
    return result

class Adjustment(int):
    def __sub__(self, other):
        return -17
source = list(range(8))
values = source.copy()
values[-2] = Adjustment(5)
print(fold(values, source))
"""


@pytest.mark.parametrize("pos", ["0", "4", "-2", "-8"])
def test_operator_dispatch_keeps_the_actual_position(pos, capsys):
    src = APP.replace("-2", pos)
    assert plan(src)
    from recompyler._native_sparse_operators import normalize
    exec(compile(normalize(ast.parse(src)), "<candidate>", "exec"), {})
    assert capsys.readouterr().out == "-17\n"


@pytest.mark.parametrize("old,new", [
    ("return -17", "return self"), ("return -17", "raise RuntimeError"),
    ("values[-2]", "values[i]"), ("x - y", "y - x"), ("x - y", "x - y - x"),
    ("values = source.copy()", "values = source"), ("class Adjustment(int)", "class Adjustment(float)"),
    ("print(fold", "values.reverse()\nprint(fold"), ("print(fold", "alias = values\nprint(fold"),
    ("print(fold", "print(fold(source, values))\nprint(fold"),
    ("print(fold", "values[1] = Adjustment(2)\nprint(fold"),
    ("for x, y", "left.append(1)\n    for x, y"), ("print(fold", "print(values)\nprint(fold"),
    ("values, source", "source, values"), ("result += x - y", "result += x - y\n        break"),
    ("class Adjustment", "@decorator\nclass Adjustment"),
])
def test_escape_mutation_or_effect_declines(old, new):
    from recompyler._native_sparse_operators import normalize
    assert normalize(ast.parse(APP.replace(old, new))) is None



def test_packed_inputs_preserve_field_provenance():
    grouped = APP.replace("print(fold(values, source))", """groups = [(values, source)]
out = []
for i in range(3):
    row = groups[i % len(groups)]
    out.append(fold(row[0], row[1]))
print(out)""")
    assert plan(grouped)
    assert not plan(grouped.replace("row[1]", "row[0]"))

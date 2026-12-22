"""The two output forms share the same proof for repeated numeric calls."""
import ast
from pathlib import Path
import runpy

import pytest

from recompyler import _native_cycles as cycles
from recompyler._native_methods import normalize


api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
SOURCE = """def combine(left, right):
    result = 0
    for a, b in zip(left, right):
        result += a * b
    return result
xs = [i - 4 for i in range(13)]
ys = [n if k % 3 else n * 0.5 for k, n in enumerate(xs)]
zs = ys.copy()
zs[-2] = -3
table = [(xs, ys), (zs, xs), (xs, xs)]
answers = []
for j in range(11):
    row = table[j % len(table)]
    answers.append(combine(row[0], row[-1]))
print(answers)
"""


def lower(tree):
    fn = tree.body[0]
    return cycles.lower(tree.body[1:], [fn], {fn.name}, False, api["_input"], api["_literal_number"])


@pytest.mark.parametrize("trips", [3, 4, 5, 6, 11, 37])
@pytest.mark.parametrize("unpack", [False, True])
def test_collect_period_preserves_partial_tail_and_call_order(trips, unpack):
    source = SOURCE.replace("range(11)", f"range({trips})")
    if unpack:
        source = source.replace("row =", "x, y =").replace("row[0], row[-1]", "x, y")
    tree = ast.parse(source)
    original = ast.dump(tree, include_attributes=True)
    program, cycle = lower(tree)
    assert cycle is None and original == ast.dump(tree, include_attributes=True)
    calls = [n for stmt in program for n in ast.walk(stmt)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "combine"]
    assert [[arg.id for arg in call.args] for call in calls] == [["xs", "ys"], ["zs", "xs"], ["xs", "xs"]]
    normalized = ast.Module(body=[tree.body[0], *program], type_ignores=[])
    outputs = []
    for candidate in tree, ast.fix_missing_locations(normalized):
        exec(compile(candidate, "<test>", "exec"), {"print": outputs.append})
    assert len(outputs[0]) == trips and repr(outputs[0]) == repr(outputs[1])
    assert api["plan"](source)


@pytest.mark.parametrize("before,after", [
    ("j % len(table)", "j % len(xs)"), ("j % len(table)", "j % 2"),
    ("row[-1]", "row[-3]"), ("row[-1]", "row[j]"), ("row[-1]", "ys"),
    ("row[-1]", "row[True]"), ("row =", "table ="),
    ("answers = []", "answers = [0]"), ("answers.append", "xs.append"),
    ("print(answers)", "print(row)"), ("range(11)", "range(2)"),
    ("range(11)", "range(65536)"), ("range(13)", "iter(xs)"),
    ("n * 0.5", "object()"), ("n * 0.5", "[n]"), ("-3\ntable", "Other(4)\ntable"),
    ("zs = ys.copy()", "zs = ys.copy(1)"),
    ("result += a * b", "left[0] = b"), ("result += a * b", "result += hidden(a)"),
    ("result += a * b", "result += j"), ("result += a * b", "result += a.pop()"),
    ("(zs, xs)", "(zs, unknown)"), ("(zs, xs)", "(zs, ys, side_effect())"),
])
def test_decline_unstable_periods(before, after):
    assert before in SOURCE
    assert lower(ast.parse(SOURCE.replace(before, after))) is None


def test_periodic_print_accepts_the_same_projected_rows():
    tree = ast.parse(SOURCE.replace("answers = []\n", "").replace(
        "answers.append", "print").replace("print(answers)", ""))
    program, cycle = lower(tree)
    assert cycle == (3, 2)
    assert sum(isinstance(n, ast.Expr) for n in program) == 3


def test_only_consistently_numeric_parameters_may_escape_as_scalars():
    source = SOURCE.replace("for a, b in zip(left, right):", "for b in right:").replace("a * b", "left * b")
    source = source.replace("(xs, ys), (zs, xs), (xs, xs)", "(2, ys), (0.5, xs), (8, xs)")
    assert lower(ast.parse(source))
    assert lower(ast.parse(source.replace("(8, xs)", "(xs, xs)"))) is None


@pytest.mark.parametrize("change", ["left[i] = 2", "right[i] += 1", "result += left[i:]", "alias = right"])
def test_indexed_calls_must_keep_columns_read_only(change):
    source = SOURCE.replace("for a, b in zip(left, right):", "for i in range(len(left)):")
    source = source.replace("a * b", "left[i] * right[i]")
    assert lower(ast.parse(source))
    assert lower(ast.parse(source.replace("result += left[i] * right[i]", change))) is None


def test_declined_unrolled_compilation_recovers_original_loop(monkeypatch):
    from recompyler import _stencil_compile as compiler
    compile_entry = compiler.compile_print_entry
    ordinary = api["_plan_tree"](ast.parse(SOURCE), collect=False)
    assert ordinary
    attempts = []

    def reject_first(fn, *args, **kwargs):
        attempts.append(fn.__code__.co_varnames)
        if len(attempts) > 1:
            return compile_entry(fn, *args, **kwargs)

    monkeypatch.setattr(compiler, "compile_print_entry", reject_first)
    assert api["plan"](SOURCE) == ordinary
    assert len(attempts) == 2 and ".samples" in attempts[0] and ".samples" not in attempts[1]


DECLARATION = """class Scale:
    def apply(self, x):
        return x * 2
scale = Scale().apply
print(scale(values[0]))
"""


def test_stateless_method_after_setup_preserves_initialization():
    setup = "data = [i * 3 for i in range(5)]\nvalues = data.copy()\nvalues[0] = 9\n"
    source = setup + DECLARATION
    tree = ast.parse(source)
    previous = ast.dump(tree, include_attributes=True)
    rewritten = normalize(tree)
    assert rewritten and ast.dump(tree, include_attributes=True) == previous
    assert ast.unparse(rewritten.body[1:4]) == setup.strip()
    assert api["plan"](source) == api["plan"](ast.unparse(rewritten))


@pytest.mark.parametrize("prefix", [
    "values = [scale(1)]", "values = [Scale().apply(2)]",
    "def earlier(): return scale(1)\nvalues = [earlier()]",
    "values = [1]\nscale = values", "Scale = 6\nvalues = [Scale]",
    "values = [1]\nimport sys", "values = [unknown]", "values = [globals()]",
    "values = [n for n in future()]", "values = [1]\nvalues.append(scale(3))",
])
def test_early_method_access_and_shadowing_stay_observable(prefix):
    assert normalize(ast.parse(prefix + "\n" + DECLARATION)) is None

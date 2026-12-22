"""Decimal prefix reuse in closed range reductions."""
import ast
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy

import pytest

from recompyler._native_reductions import normalize
from test_native_opcode_worker import worker


planner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
DIRECT = """def total():
    _fold0 = 1
    return sum(score(i) + _fold0 for i in range(START, STOP))
def score(n):
    return sum(int(d)**POWER for d in str(n))
print(total())
"""
TABLE = """from math import factorial
values = {str(i): factorial(i) for i in range(10)}
def score(n):
    return sum(values[d] for d in str(n))
def total():
    return sum(i + score(i) for i in range(START, STOP) if i % 3 if score(i) > 1)
print(total())
"""


def program(template, start, stop, power=3):
    return template.replace("START", str(start)).replace("STOP", str(stop)).replace("POWER", str(power))


def output(tree):
    with redirect_stdout(StringIO()) as stream:
        exec(compile(tree, "case", "exec"), {"__name__": "__main__"})
    return stream.getvalue()


@pytest.mark.parametrize("bounds", [(0, 0), (9, 5), (0, 1), (0, 11), (7, 24),
                                    (99, 102), (995, 1017), (9993, 10009)])
@pytest.mark.parametrize("template,power", [(DIRECT, 0), (DIRECT, 5), (DIRECT, 18), (TABLE, 0)])
def test_prefix_boundaries(template, power, bounds):
    source = program(template, *bounds, power)
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    variants = []
    scalar = normalize(tree, alternatives=variants)
    blocked, = variants
    assert output(tree) == output(scalar) == output(blocked)
    assert ast.dump(tree, include_attributes=True) == before
    assert not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'score'
                   for n in ast.walk(blocked))


@pytest.mark.parametrize("source", [
    program(DIRECT, -1, 12),
    program(DIRECT, 0, 12, 19),
    program(DIRECT, 0, 12).replace("score(i)", "score(i+1)"),
    program(DIRECT, 0, 12).replace("score(i)", "score(1.0)"),
    program(DIRECT, 0, 12).replace("0, 12", "12, -1, -1"),
    program(DIRECT, 0, 12).replace("0, 12", "0, 12, 2"),
    program(DIRECT, 0, 12).replace("_fold0 = 1", "range = sum"),
    program(TABLE, 7, 12).replace("range(10)", "range(9)"),
    program(TABLE, 7, 12).replace("return sum(i", "values['0'] = 7\n    return sum(i"),
    program(TABLE, 7, 12).replace("def total():", "def total(score=0):"),
])
def test_no_unproven_weights_or_strides(source):
    variants = []
    assert normalize(ast.parse(source), alternatives=variants) is None
    assert variants == []


@pytest.mark.parametrize("raises", [False, True])
def test_retry_keeps_original_recipe(monkeypatch, raises):
    source = program(DIRECT, 7, 201).replace("7, 201", "7, 201, 1")
    tree = ast.parse(source)
    retry = planner['_retry_reduction']
    visits = []
    def lower(candidate):
        visits.append(output(candidate))
        if len(visits) == 1:
            if raises:
                raise ValueError("slot limit")
            return None
        return b"scalar"
    monkeypatch.setitem(retry.__globals__, '_plan_tree', lower)
    assert retry(tree) == b"scalar"
    assert visits == [output(tree)] * 2


@pytest.mark.parametrize("source", [program(DIRECT, 9, 1031, 0), program(DIRECT, 7, 1007, 5),
                                    program(TABLE, 3, 411), program(DIRECT, 0, 2000, 18)])
def test_worker_digit_blocks(worker, tmp_path, source):
    engine, _ = worker
    script = tmp_path / "scan.py"
    script.write_text(source)
    expected = output(ast.parse(source))
    for _ in range(3):
        result = engine.run(script, [], timeout=30)
        assert not result.returncode and not result.stderr
        assert result.stdout.decode().replace("\r\n", "\n") == expected
    assert result.route == ("child" if "**18" in source else "reused")


@pytest.mark.parametrize("term,filters", [
    ("i if score(i) % 3 else i + 7", " if i % 3"),
    ("score(i) if i else 10", ""),
    ("100 // i if abs(i) else 5", ""),
    ("abs(20 // i) if 11 // i else i", " if i"),
    ("30 // (i-7) if abs(i-7) else score(i)", ""),
])
def test_outer_choice_respects_filters_and_lazy_arms(term, filters):
    source = program(DIRECT, 0, 207, 4).replace("score(i) + _fold0", term)
    source = source.replace("range(0, 207))", "range(0, 207)" + filters + ")")
    tree = ast.parse(source)
    variants = []
    scalar = normalize(tree, alternatives=variants)
    for lowered in (scalar, *variants):
        assert not any(isinstance(node, ast.IfExp) for node in ast.walk(lowered))
        assert output(lowered) == output(tree)
    assert planner["plan"](source)


def test_selected_error_survives_outer_choice():
    source = program(DIRECT, 0, 31).replace(
        "score(i) + _fold0", "score(i) if abs(i-7) else 30 // (i-7)")
    tree = ast.parse(source)
    variants = []
    scalar = normalize(tree, alternatives=variants)
    assert variants
    for candidate in (tree, scalar, *variants):
        with pytest.raises(ZeroDivisionError):
            output(candidate)


RUNTIME = """import sys
def score(n):
    return sum(int(d)**4 for d in str(n))
def total(stop):
    return sum(score(i) if abs(i-7) else 30 // (i-7) for i in range(stop))
print(total(int(sys.argv[1])))
"""


@pytest.mark.parametrize("args,error", [
    (["-5"], None), (["0"], None), (["7"], None), (["8"], ZeroDivisionError),
    ([], IndexError), (["bad"], ValueError), (["-9223372036854775809"], None),
])
def test_runtime_bounds_keep_python_errors(monkeypatch, args, error):
    monkeypatch.setattr(sys, "argv", ["run.py", *args])
    tree = ast.parse(RUNTIME)
    variants = []
    scalar = normalize(tree, alternatives=variants)
    blocked, = variants
    assert planner["plan"](RUNTIME)
    for candidate in (tree, scalar, blocked):
        if error:
            with pytest.raises(error):
                output(candidate)
        else:
            assert output(candidate) == output(tree)


@pytest.mark.parametrize("source", [
    RUNTIME.removeprefix("import sys\n"),
    RUNTIME.replace("import sys", "import sys as lib"),
    RUNTIME.replace("int(sys.argv[1])", "sys.argv[1]"),
    RUNTIME.replace("int(sys.argv[1])", "float(sys.argv[1])"),
    RUNTIME.replace("int(sys.argv[1])", "int(sys.argv[1], 10)"),
    RUNTIME.replace("argv[1]", "argv[0]"),
    RUNTIME.replace("argv[1]", "argv[17]"),
    RUNTIME.replace("argv[1]", "argv[True]"),
    RUNTIME.replace("argv[1]", "other[1]"),
    RUNTIME.replace("stop", "sys"),
    RUNTIME.replace("stop", "int"),
    RUNTIME.replace("score", "sys"),
    RUNTIME.replace("range(stop)", "range(int(sys.argv[1]))"),
    RUNTIME.replace("    return sum(score", "    sys = 0\n    return sum(score"),
])
def test_runtime_bound_requires_proven_driver_read(source):
    variants = []
    assert normalize(ast.parse(source), alternatives=variants) is None
    assert not variants


def test_worker_runtime_reduction_recovers_after_guards(worker, tmp_path):
    engine, _ = worker
    script = tmp_path / "vary.py"
    script.write_text(RUNTIME)
    for args, route, answer, error in [
        (["6"], "child", b"979", None), (["7"], "native", b"2275", None),
        (["8"], "child", None, b"ZeroDivisionError"), (["3"], "reused", b"17", None),
        ([], "child", None, b"IndexError"), (["bad"], "child", None, b"ValueError"),
        (["-1"], "reused", b"0", None), (["-9223372036854775809"], "child", b"0", None),
        (["5"], "reused", b"354", None),
    ]:
        result = engine.run(script, args, timeout=30)
        assert result.route == route
        if error:
            assert result.returncode == 1 and not result.stdout
            assert result.stderr.count(error + b":") == 1
        else:
            assert result.returncode == 0 and not result.stderr
            assert result.stdout.splitlines() == [answer]

"""Only one-to-one mapping construction and private value traversal may share a list."""
import ast
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import sys

import pytest

from recompyler._native_mapping_views import project_values
from test_native_opcode_worker import worker


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
BASE = """def scan(table):
    return sum(table[k] for k in table)
data = {i: i*i-5*i for i in range(12, -16, -3)}
print(scan(data))
"""
DYNAMIC = """import sys
def scan(table):
    return sum(table[k] for k in table)
data = {i: 10//(i-3) for i in range(int(sys.argv[1]))}
print(sum(scan(data) for _ in range(int(sys.argv[2]))))
"""


def output(tree):
    with redirect_stdout(StringIO()) as out:
        exec(compile(tree, "mapping", "exec"), {"__name__": "__main__"})
    return out.getvalue()


@pytest.mark.parametrize("term", [
    "sum(table.values())", "min(table.values())", "len(table.values())",
    "len(table)+sum(table.values())", "sum(table[k] for k in table)",
    "sum(table[k]*table[k] for k in table if table[k]%3)",
    "sum(v*3 for v in table.values() if v%7)",
])
@pytest.mark.parametrize("guard", ["", " if i%5"])
def test_mapping_values_keep_construction_and_order(term, guard):
    src = BASE.replace("sum(table[k] for k in table)", term).replace("-3)}", "-3)" + guard + "}")
    tree = ast.parse(src)
    original = ast.dump(tree, include_attributes=True)
    candidate = project_values(tree)
    assert candidate and output(tree) == output(candidate)
    assert ast.dump(tree, include_attributes=True) == original
    assert not any(isinstance(n, ast.DictComp) for n in ast.walk(candidate))
    ns = {}
    with redirect_stdout(StringIO()):
        exec(compile(candidate, "order", "exec"), ns)
    assert ns["data"] == [i*i-5*i for i in range(12, -16, -3) if not guard or i%5]
    assert plan(src)


@pytest.mark.parametrize("src", [
    BASE.replace("print(scan(data))", "def relay(a): return scan(table=a)\nprint(relay(data)+scan(data))"),
    BASE.replace("print(scan(data))", "b={k: k+9 for k in range(4)}\nprint(scan(b)+scan(data))"),
    BASE.replace("table", "data").replace("scan(data)", "scan()"),
    BASE.replace("table", "data"),
    BASE.replace("print(scan(data))", "print(sum(scan(data) for _ in range(3)))"),
    "def f(n):\n    d={i:i for i in range(n)}\n    return sum(d.values())\nprint(f(0))",
    "d={k:k-1 for k in range(-3, 12)}\nprint(sum(d.values()))",
])
def test_all_callers_and_local_owners(src):
    tree = ast.parse(src)
    candidate = project_values(tree)
    assert candidate and output(candidate) == output(tree)
    assert plan(src)


@pytest.mark.parametrize("src", [
    BASE.replace("i:", "i%3:"), BASE.replace("i:", "False:"),
    BASE.replace("range(12, -16, -3)", "[1, 2, 2]"),
    BASE.replace("range(12, -16, -3)", "range(2) for j in range(2)"),
    BASE.replace("table[k]", "table[k+1]"), BASE.replace("table[k]", "k"),
    BASE.replace("table[k]", "table[k]*k"), BASE.replace("in table)", "in table if k)"),
    BASE.replace("table[k]", "table[k] for k in range(2)"),
    BASE.replace("for k in table", "for k in table if sum(k for k in range(2))"),
    BASE.replace("return sum", "table[0] = 8\n    return sum"),
    BASE.replace("return sum", "del table[0]\n    return sum"),
    BASE.replace("return sum", "alias = table\n    return sum"),
    BASE.replace("return sum", "table = {}\n    return sum"),
    BASE.replace("return sum", "range = list\n    return sum"),
    BASE.replace("return sum", "sum = min\n    return sum"),
    BASE.replace("return sum(table[k] for k in table)", "return table.values()"),
    BASE.replace("return sum(table[k] for k in table)", "return sum(table.keys())"),
    BASE.replace("return sum(table[k] for k in table)", "return table"),
    BASE.replace("print(scan(data))", "other = scan\nprint(other(data))"),
    BASE.replace("print(scan(data))", "print(scan(data)+scan([1,2]))"),
    BASE.replace("print(scan(data))", "def g(x): return scan(x)\nprint(g(data)+g([1,2]))"),
    BASE.replace("print(scan(data))", "data[5]=3\nprint(scan(data))"),
    BASE.replace("print(scan(data))", "print(scan(data), data)"),
    BASE.replace("print(scan(data))", "print(scan(data), data[12])"),
    BASE.replace("print(scan(data))", "print(scan(data), sum(data))"),
    BASE.replace("print(scan(data))", "print(scan(data), len([data for data in range(2)]))"),
    BASE.replace("data =", "range = list\ndata ="),
    BASE.replace("data =", "data = [1]\ndata ="),
    BASE.replace("def scan(table)", "def scan(table=None)"),
    BASE.replace("def scan(table)", "def scan(table, /)").replace("print(scan(data))","print(scan(table=data))"),
])
def test_mapping_rejects_non_unique_or_observable_keys(src):
    assert project_values(ast.parse(src)) is None


def test_eager_error_survives_an_empty_consumer(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["script", "6", "0"])
    tree = ast.parse(DYNAMIC)
    candidate = project_values(tree)
    for version in (tree, candidate):
        with pytest.raises(ZeroDivisionError):
            output(version)
    assert plan(DYNAMIC)


def test_worker_recovers_after_eager_failure(worker, tmp_path):
    engine, _ = worker
    script = tmp_path / "mapping.py"
    script.write_text(DYNAMIC)
    for n, repeat, route in [(2, 3, "child"), (3, 2, "native"), (6, 0, "child"), (0, 4, "reused")]:
        r = engine.run(script, [str(n), str(repeat)], timeout=15)
        assert r.route == route
        if n > 3:
            assert r.returncode and not r.stdout and r.stderr.count(b"ZeroDivisionError:") == 1
        else:
            assert not r.returncode and not r.stderr
            assert int(r.stdout) == sum(10 // (i-3) for i in range(n))*repeat


@pytest.mark.parametrize("term", ["sum(table.values())", "sum(table[k] for k in table)"])
def test_private_sum_replaces_only_the_total(term):
    text = BASE.replace("sum(table[k] for k in table)", term).replace(
        "print(scan(data))", "print(sum(scan(data) for _ in range(6)))")
    tree = ast.parse(text)
    previous = ast.dump(tree, include_attributes=True)
    alternatives = []
    values = project_values(tree, alternatives=alternatives)
    total, = alternatives
    assert output(tree) == output(values) == output(total)
    assert not any(isinstance(n, (ast.ListComp, ast.DictComp)) for n in ast.walk(total))
    assert ast.dump(tree, include_attributes=True) == previous
    assert plan(text) == plan(ast.unparse(total))


@pytest.mark.parametrize("src", [
    BASE.replace("i*i-5*i", "i/10"),
    BASE.replace("i*i-5*i", "i*0.1"),
    BASE.replace("i*i-5*i", "i+offset").replace("data =", "offset = 1\ndata ="),
    BASE.replace("return sum", "return len(table)+sum"),
    BASE.replace("for k in table)", "for k in table if table[k])"),
    BASE.replace("table[k]", "table[k]+2"),
    BASE.replace("sum(table[k] for k in table)", "max(table.values())"),
    BASE.replace("print(scan(data))", "print(scan(data)+len(data))"),
])
def test_total_needs_all_exact_and_exclusive_reads(src):
    alternatives = []
    assert project_values(ast.parse(src), alternatives=alternatives)
    assert not alternatives


def test_precomputed_and_materialized_paths_both_fail_before_consumer(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["case.py", "5", "0"])
    tree = ast.parse(DYNAMIC)
    alternatives = []
    values = project_values(tree, alternatives=alternatives)
    total, = alternatives
    for candidate in (tree, values, total):
        with pytest.raises(ZeroDivisionError):
            output(candidate)


def test_total_decline_retries_values(monkeypatch):
    scope = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
    seen = []
    def lower(tree):
        seen.append(any(isinstance(n, ast.ListComp) for n in ast.walk(tree)))
        if not seen[-1]:
            raise ValueError("declined generator")
        return b"values"
    retry = scope["_retry_reduction"]
    monkeypatch.setitem(retry.__globals__, "_plan_tree", lower)
    assert retry(ast.parse(BASE), mapping=True) == b"values"
    assert seen == [False, True]

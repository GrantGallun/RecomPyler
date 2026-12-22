"""Nested owners, projections and reductions across Python application boundaries."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
from textwrap import indent

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
RAGGED = "pairs = [[i*7-j for j in range(i+1)] for i in range(n)]"
ALIASES = "a = [n, 2]\npairs = [a, [3, n], a]"
MIXED = "pairs = [[i, i*.25, i%2==0] for i in range(n)]"
CASES = [
    (RAGGED + "\npairs[-1].append(1)", "pairs"),
    (RAGGED + "\nr=pairs[-1]\npairs[0].insert(-100,n)\nr.append(r.pop(0))", "r"),
    (RAGGED + "\nr=pairs[-1]\npairs[0].clear()\nr.insert(99,n)", "pairs"),
    (RAGGED + "\nfor row in pairs:\n    row.append(len(row))\n    row.pop(0)", "pairs"),
    (RAGGED + "\nr=pairs[-1]\npairs[0].append(n)", "sum(r)"),
    (MIXED, "pairs[-1][n%3-3]"),
    (MIXED, "[r[n%3] for r in pairs]"),
    (MIXED, "sum(r[n%3] for r in pairs)"),
    (MIXED, "sum([r[n%3] for r in pairs])"),
    (MIXED, "pairs[0][n%3] == pairs[-1][n%3]"),
    (MIXED, "pairs[-1][n%3]*pairs[-1][(n+1)%3]"),
    (MIXED, "abs(-pairs[-1][n%3])"),
    (MIXED, "float(pairs[-1][n%3])"),
    (MIXED, "any(r[n%3] for r in pairs)"),
    (MIXED + "\nr=pairs[0]\nx=r[n%3]\nr[n%3]=pairs[-1][n%3]", "x"),
    (RAGGED + "\npairs[-1][-1] += n", "pairs"),
    (RAGGED + "\nr=pairs[-1]\ns=pairs[n-1]\ns[0]+=n", "r"),
    (RAGGED + "\na=pairs[-1]\npairs.append([n, n])\na[-1]+=1", "pairs"),
    (RAGGED + "\nfor r in pairs:\n    for j in range(len(r)): r[j] += n", "pairs"),
    (RAGGED + "\nr=pairs[0]\ns=r.copy()\nr[0]+=n", "s"),
    (RAGGED + "\nr=pairs[-1]\ns=list(r)\ns[-1]+=n", "r"),
    (RAGGED + "\ns=[tuple(r) for r in pairs]\npairs[0][0]=n", "s"),
    ("pairs = [[j for j in range(i%2)] for i in range(n)]", "pairs[0] is pairs[-1]"),
    (MIXED, "pairs"),
    (MIXED, "pairs[-1]"),
    (MIXED, "sum(a+b for a,b,c in pairs if c)"),
    (MIXED, "[r[-1] for r in pairs]"),
    (MIXED + "\nr=pairs[-1]\nr[1]+=0.5", "pairs"),
    (MIXED + "\nr=pairs[-1]\nr[2]=not r[2]", "r"),
    (MIXED + "\nt=[list(r) for r in pairs]\nt[0][0]=n", "pairs"),
    ("pairs = [(i, -0.0, i%2==1) for i in range(n)]", "pairs"),
    ("pairs=[]\nfor i in range(n): pairs.append([i, i*.5])", "pairs"),
    ("pairs = tuple((i, i*.125) for i in range(n))", "pairs"),
    (RAGGED, "pairs"),
    (RAGGED, "pairs[-1]"),
    (RAGGED, "pairs[n//2][-1]"),
    (RAGGED, "pairs[0][1] if n>4 else len(pairs)"),
    (RAGGED, "sum(len(row) for row in pairs)"),
    (RAGGED, "sum(sum(row) for row in pairs)"),
    (RAGGED, "sum(map(sum, pairs))"),
    (RAGGED, "sum(map(len, pairs))"),
    (RAGGED, "sum(map(lambda r: sum(r), pairs))"),
    (RAGGED, "[x for row in pairs for x in row if x%3]"),
    (RAGGED, "sum(x*x for row in pairs for x in row)"),
    (RAGGED, "tuple(pairs[-1])"),
    (RAGGED + "\nt=0\nfor row in pairs:\n    for v in row: t += v", "t"),
    ("pairs = [[j > 0 for j in range(i)] for i in range(n)]", "pairs"),
    ("pairs = [[j > 0 for j in range(i)] for i in range(n)]", "sum(sum(r) for r in pairs)"),
    ("pairs = [[i*.25, -0.0] for i in range(n)]", "pairs"),
    ("pairs = [[i*.25, -0.0] for i in range(n)]", "sum(map(sum, pairs))"),
    ("pairs = tuple([i, i-2] for i in range(n))", "pairs"),
    ("pairs = tuple([[i, i-2] for i in range(n)])", "pairs"),
    ("pairs = [(i,) for i in range(n)]", "pairs"),
    ("pairs = [tuple(range(i)) for i in range(n)]", "pairs"),
    ("pairs = [tuple(range(i)) for i in range(n)]", "list(pairs[-1])"),
    ("pairs = [(i,i+3) for i in range(n)]", "sum(a*b for a,b in pairs)"),
    ("pairs = [list(range(i)) for i in range(n)]", "sum(r[0] for r in pairs if r)"),
    ("pairs = []\nfor i in range(n): pairs.append([n, i])", "pairs"),
    ("pairs = []\nfor i in range(n): pairs.append(list(range(i)))", "pairs"),
    (ALIASES + "\nv = pairs[n%3]\nv.append(23)", "pairs"),
    (ALIASES + "\nfor r in pairs: r[0] += 1", "pairs"),
    (ALIASES + "\nsaved = [tuple(r) for r in pairs]\na.pop()", "saved"),
    (ALIASES, "sum(map(sum,pairs))"),
]


def program(setup, result, helper):
    prelude = "import sys\n"
    arg = "int(sys.argv[1])"
    if helper:
        return prelude + "def build(n):\n" + indent(setup + "\nreturn " + result, "    ") + f"\nprint(build({arg}))"
    return prelude + f"n = {arg}\n{setup}\nprint({result})"


@pytest.mark.parametrize("setup,result", CASES)
@pytest.mark.parametrize("helper", [False, True])
def test_nested_plans_preserve_context(setup, result, helper):
    assert plan(program(setup, result, helper))


@pytest.mark.parametrize("setup,expr", [
    ("a=[1,2]\nm=[a for i in range(n)]\na.append(n)", "m"),
    ("a=[1,2]\nm=[]\nfor i in range(n): m.append(a)\na.pop()", "m"),
    (RAGGED + "\npairs[-1].append(1.5)", "pairs"),
    (RAGGED + "\nr=pairs[-1]\nfor x in r: r.pop()", "pairs"),
    (RAGGED + "\npairs[1][0]=True", "pairs"),
    (MIXED + "\npairs[0][1]=n", "pairs"),
    (MIXED + "\npairs[0][1]=False", "pairs"),
    ("pairs=[(i, i*.5) for i in range(n)]\npairs[0][0]=n", "pairs"),
    ("a = [1, 2]\nm = [a, (3, 4)]\nm[n%2][0] = n", "m"),
    ("m = tuple([i] for i in range(n))\nm.append([1])", "m"),
    ("m = [[True, False] for i in range(n)]\nm.append([0,1])", "m"),
])
def test_unproven_alias_or_shape_is_not_flattened(setup, expr):
    assert plan(program(setup, expr, False)) is None


def test_native_rows_match_cpython_and_recover(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k:v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for i, (setup, expr) in enumerate(CASES):
            script = tmp_path / f"rows{i}.py"
            script.write_text(program(setup, expr, bool(i%2)))
            for arg in ("2", "1", "3", "0", "-1", "5", "bad", "4"):
                ref = subprocess.run([sys.executable, "-B", script, arg], env=env,
                                     capture_output=True, timeout=20)
                got = worker.run(script, [arg], timeout=20)
                details = setup, expr, arg, got
                assert (got.returncode, got.stdout) == (ref.returncode, ref.stdout), details
                assert got.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:], details
                if arg in ("1", "3", "4"):
                    assert got.route == ("native" if arg == "1" else "reused"), details
                if ref.returncode:
                    assert got.route == "child", details


def test_row_unpack_checks_logical_bounds():
    assert plan(program(RAGGED + "\na,b = pairs[-1]", "a+b", False))


def test_immediate_nested_materialization_uses_two_columns():
    # The wire header counts owned sequences. No temporary row is needed.
    payload = plan(program(RAGGED, "pairs", False))
    assert struct.unpack_from("<4I", payload)[2] == 2


@pytest.mark.parametrize("body", [
    "saved=pick(rows,0)\nrows[0][0]+=17\nprint(saved)",
    "saved=pick(rows,-1)\nsaved[1]+=0.25\nprint(rows)",
    "old=tuple(pick(rows,0))\nrows[0][0]=n\nprint(old)",
    "for i in range(n):\n    r=pick(rows,i)\n    r[-1]=not r[-1]\nprint(rows)",
    "rows[-1][0]+=bump(pick(rows,-1))\nprint(rows[-1])",
])
def test_heterogeneous_rows_through_calls(body, tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    # A float promotion loses the low bit of the first integer. The
    # augmented store must also keep its old value across the nested call.
    source = """import sys
def pick(m, k): return m[k]
def bump(r):
    r[0] += 1
    return 3
n = int(sys.argv[1])
rows = [[9007199254740993-i, -0.0*i, i%2==0] for i in range(n)]
""" + body
    assert plan(source)
    script = tmp_path / "fields.py"
    script.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for arg in ("2", "1", "3", "0", "500", "4"):
            ref = subprocess.run([sys.executable, "-B", script, arg], env=env,
                                 capture_output=True, timeout=20)
            got = worker.run(script, [arg], timeout=20)
            assert (got.returncode, got.stdout) == (ref.returncode, ref.stdout)
            assert got.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]
            if arg in ("3", "4"):
                assert got.route == "reused"


@pytest.mark.parametrize("result", ["pairs", "pairs[-1]", "pairs[-1][0]"])
def test_large_and_empty_nested_output_falls_back_without_partial_lines(result, tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "large.py"
    app.write_text(program(RAGGED, result, False))
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for n in ("3", "2", "150", "0", "4"):
            ref = subprocess.run([sys.executable, "-B", app, n], env=env, capture_output=True, timeout=20)
            got = worker.run(app, [n], timeout=20)
            assert (ref.returncode, ref.stdout) == (got.returncode, got.stdout)
            assert ref.stderr.splitlines()[-1:] == got.stderr.splitlines()[-1:]
            if n == "4":
                assert got.route == "reused"

@pytest.mark.parametrize("body,changes_type", [
    ("print(combine(rows[1][n],rows[0][n]))", False),
    ("column=[r[n] for r in rows]\nprint(sum(column))", False),
    ("print([r[n] for r in rows if r[n]])", False),
    ("rows[-1][n]=False\nprint(rows[-1])", True),
])
def test_runtime_field_types_and_recovery(tmp_path, body, changes_type):
    source = """import sys
def combine(a, b):
    return a+b
n = int(sys.argv[1])
rows = [[9007199254740993-i, -0.0, i==1] for i in range(4)]
""" + body
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    script = tmp_path / "selection.py"
    script.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for i, arg in enumerate(("2", "-1", "0", "1", "-4", "-3", "-2", "3", "-1")):
            ref = subprocess.run([sys.executable, "-B", script, arg], env=env,
                                 capture_output=True, timeout=20)
            got = worker.run(script, [arg], timeout=20)
            assert (got.returncode, got.stdout) == (ref.returncode, ref.stdout)
            assert got.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]
            if ref.returncode or (changes_type and arg not in ("2", "-1")):
                assert got.route == "child"
            else:
                assert got.route == ("child" if i == 0 else "native" if i == 1 else "reused")

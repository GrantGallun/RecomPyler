"""Sequence descriptors at a static site may be reused only after the last read."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler._stencil_liveness import dead_before_reuse
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = """\
import sys
n = int(sys.argv[1])
def make(k):
    return [j * j for j in range(k)]
def relay(k):
    return make(k)
def update(values):
    values.append(-3)
    return values
"""
MUTATE = """\
total = 0
for i in range(n):
    current = relay(i)
    alias = current
    edited = update(alias)
    edited[-1] += i
    total += sum(current) + len(alias)
print(total)
"""
NESTED = """\
total = 0
for i in range(n):
    outer = make(i)
    for j in range(i + 1):
        inner = relay(j)
        if j % 2:
            continue
        saved = inner
        if j > 4:
            break
        update(saved)
        total += sum(inner) + len(outer)
    total += sum(outer)
print(total)
"""
SNAPSHOTS = """\
total = 0
for i in range(n):
    current = backup = make(i)
    prior = tuple(backup)
    update(current)
    total += sum(prior) - sum(backup)
print(total)
"""
BORROW = """\
values = list(range(n))
total = 0
for i in range(n):
    view = update(values)
    view[-1] = i
    total += sum(values)
print(total)
"""
EAGER = """\
def quotient(k):
    return [10 // (j - 4) for j in range(k)]
total = 0
for i in range(n):
    current = quotient(i)
    if i % 2:
        continue
    total += len(current)
print(total)
"""
FLOATS = """\
def make_floats(k):
    return [j * 0.5 for j in range(k + 2)]
def collect(limit):
    total = 0.0
    for i in range(limit):
        seq = make_floats(i)
        tail = seq[1:]
        total += seq[0] + sum(tail)
    return total
print(collect(n))
"""
CASES = [MUTATE, NESTED, SNAPSHOTS, BORROW, EAGER, FLOATS]


@pytest.mark.parametrize("source", CASES)
def test_named_result_and_aliases(source):
    assert plan(PREFIX + source)


@pytest.mark.parametrize("expr", [
    "list(range(i))", "tuple(range(i))", "[i, i + 1]", "[i] * i", "make(i).copy()",
    "list(make(i))", "tuple(make(i))", "make(i) * 2", "update(relay(i))",
])
def test_repeated_constructor(expr):
    assert plan(PREFIX + f"""\
total = 0
for i in range(n):
    result = {expr}
    alias = result
    total += sum(alias)
print(total)
""")


@pytest.mark.parametrize("source", [
    "saved = make(3)\nfor i in range(n):\n    saved = make(i)\nprint(saved)",
    "for i in range(n):\n    current = make(i)\nprint(current)",
    "for i in range(n):\n    current = make(i)\n    if i: saved = current\nprint(saved)",
    """\
saved = make(n)
total = 0
for i in range(n):
    total += len(saved)
    current = relay(i)
    saved = current
print(total)
""",
    """\
total = 0
for i in range(n):
    current = make(i)
    if i == 0:
        saved = update(current)
    total += len(saved)
print(total)
""",
])
def test_retention_and_conditional_assignment(source):
    assert plan(PREFIX + source)


@pytest.mark.parametrize("source", [
    """\
total = 0
for i in range(n):
    for j in range(i):
        current = relay(j)
        if j == 0:
            saved = [None, current]
        total += len(saved[1])
print(total)
""",
    """\
total = 0
for i in range(n):
    current = make(i)
    copy = current[:]
    update(current)
    total += sum(copy)
print(total)
""",
])
def test_nested_retention_or_stale_snapshot_declines(source):
    assert plan(PREFIX + source) is None


@pytest.mark.parametrize("condition, safe", [
    ("if i: continue", True),
    ("if i: break", True),
    ("if i: saved = current", False),
    ("if i: continue\n        if n: saved = current", False),
])
def test_binding_proof_includes_all_control_flow(condition, safe):
    # Exercise liveness independently of the checked-load fallback. A read
    # beyond a break is only safe when that path does not reach the read.
    ns = {}
    set_alias = "" if "saved =" in condition else "saved = current"
    exec(f"""\
def run(n):
    total = 0
    for i in range(n):
        current = make(i)
        {condition}
        {set_alias}
        total += len(saved)
    return total
""", ns)
    ops, offsets, _ = st._expand_bytecode(ns["run"].__code__)
    stores = {name: i for i, (_, op, _, name) in enumerate(ops) if op == "STORE_FAST"}
    site = stores["current"] - 1
    assert ops[site][1] == "CALL"
    assert dead_before_reuse(ops, offsets, {42: site},
                             {stores["current"]: 42, stores["saved"]: 42}) is safe


@pytest.mark.parametrize("source", CASES)
def test_engine_repeated_owners_and_recovery(tmp_path, source):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "loop.py"
    path.write_text(PREFIX + source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, n in enumerate((3, 4, 0, 8, 1, 23, 5)):
            args = [str(n)]
            expected = subprocess.run([sys.executable, "-B", path, *args], env=env,
                                      capture_output=True, timeout=20)
            result = engine.run(path, args, timeout=20)
            route = "child" if i == 0 or expected.returncode else "native" if i == 1 else "reused"
            assert result.route == route, (args, result)
            assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
            if expected.returncode:
                assert result.stderr.splitlines()[-1] == expected.stderr.splitlines()[-1]
            else:
                assert not result.stderr

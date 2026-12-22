"""Native checked reads must preserve Python's first unbound access."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler._stencil_liveness import assignment_guards
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


def test_all_incoming_paths_define_outer_binding():
    def choose(n):
        if n:
            x = n + 1
        else:
            x = 10
        squares = [x * x for x in range(n)]
        return x + sum(squares)

    ops, offsets, _ = st._expand_bytecode(choose.__code__)
    assert any(op == "LOAD_FAST_CHECK" and name == "x" for _, op, _, name in ops)
    assert assignment_guards(ops, offsets, ("n",)) == {}
    _, _, rows, _ = st.compile_print_entry(choose, (st.ST_ARG_I64,), comprehensions=True)
    assert st.ST_DEOPT not in [row[0] for row in rows]


def test_first_read_proves_next_read_only_on_success():
    def choose(n):
        if n:
            x = n
        if n % 2:
            y = x
        return x + y

    ops, offsets, _ = st._expand_bytecode(choose.__code__)
    # Force explicit checks even where CPython already trusts a previous
    # read. Only a successful check that dominates the use is sufficient.
    ops = [(off, "LOAD_FAST_CHECK" if op == "LOAD_FAST" else op, arg, name)
           for off, op, arg, name in ops]
    guards = assignment_guards(ops, offsets, ("n",))
    assert sorted(guards.values()) == ["x", "x", "y"]
    ops.insert(-1, (None, "LOAD_FAST_CHECK", 0, "x"))
    assert assignment_guards(ops, offsets, ("n",)) == guards


def test_unknown_edge_declines_and_deleted_binding_needs_guard():
    ops = [(0, "JUMP_FORWARD", 0, 2), (2, "LOAD_FAST_CHECK", 0, "x"),
           (4, "RETURN_VALUE", 0, None)]
    assert assignment_guards(ops, {}, ("x",)) is None
    ops[0] = (0, "DELETE_FAST", 0, "x")
    assert assignment_guards(ops, {}, ("x",)) == {1: "x"}
    assert assignment_guards(ops, {}, ()) == {0: "x", 1: "x"}


def test_deferred_transform_cannot_read_a_possibly_unbound_capture():
    assert plan("""\
import sys
n = int(sys.argv[1])
if n > 0:
    x = n
a = list(range(n + 4))
values = [v + x for v in a]
for i in values:
    n += i
print(n)
""") is None


DRIVERS = {
    "shrinking_input": """\
def drain(seq):
    return seq.pop()
a = list(range(n))
b = a
if n > 4:
    b = list(range(n + 2))
values = [drain(b) for i in a]
print(values)
""",
    "eager_before_rebind": """\
a = list(range(n))
values = [i + 1 for i in a]
a = list(range(n + 5))
total = 0
for i in values:
    total += i
print(total)
""",
    "multiple_generations": """\
total = 0
for i in range(n):
    x = list(range(i + 1))
    if i > 1:
        older.append(n)
        total += sum(older) + len(prev) + sum(x)
    if i:
        older = prev
    prev = x
print(total)
""",
    "simultaneous_swap": """\
a = [n, 17]
b = [n, 23]
original = a
for i in range(n):
    a, b = b, a
    b.append(i)
print(a is original, len(a), sum(a), sum(b))
""",
    "captured": """\
a = [n, 17]
pair = (None, a)
for i in range(n):
    a = list(range(i))
pair[1].append(99)
print((pair, a))
""",
    "mutable_alias": """\
def edit(xs, i):
    xs.append(i)
    xs.reverse()
    return xs
for i in range(n):
    current = list(range(i + 1))
    if i == 0:
        first = edit(current, i)
    alias = first
    alias.append(i + 3)
    if i == 2:
        alias.clear()
    edit(first, i)
    alias.pop()
print(sum(first), current is first, sum(current))
""",
    "growth": """\
for i in range(n):
    current = list(range(i + 2))
    if i == 0:
        saved = current
    for j in range(1500):
        saved.append(i + j)
print(sum(current), len(saved), sum(saved))
""",
    "early_break": """\
def run(k):
    for i in range(k):
        if i == k % 4:
            break
        values = list(range(i))
    return values
print(run(n))
""",
    "scalar_previous": """\
total = 0
for i in range(n):
    if i:
        total += last
    last = i
print(total)
""",
    "unrelated_slice": """\
xs = list(range(n))
view = xs[:]
for i in range(n):
    current = [i, n]
    if i == 0:
        saved = current
    saved.append(i)
print(sum(view), sum(saved))
""",
    "induction": """\
for i in range(n):
    if i == 4:
        break
print(i)
""",
    "conditional": """\
for i in range(n):
    if i % 2 == 0:
        continue
    current = list(range(i))
    saved = current
    current.append(n)
print(saved)
""",
    "nested": """\
for i in range(n):
    for j in range(n - i - 1):
        if j == 2:
            break
        saved = i + j
print(saved)
""",
    "independent": """\
for i in range(n):
    if i % 2:
        x = i
    if i > 1:
        y = i + 1
print(x, y)
""",
    "while": """\
i = 0
while i < n:
    last = i * n
    i += 1
print(last)
""",
    "shadow": """\
if n > 1:
    x = n + 5
values = [x * x for x in range(n + 2)]
print(x + sum(values))
""",
    "deferred_shadow": """\
if n > 0:
    x = n
a = list(range(n + 4))
values = [x + 1 for x in a]
for i in values:
    n += i
print(n + x)
""",
    "exception_order": """\
for i in range(n):
    x = i * i
print(20 // (n + 1) + x)
""",
    "preinitialized": """\
x = 37
for i in range(n):
    if i % 3:
        x = i - 1
print(x)
""",
}
CASES = {key: "import sys\nn = int(sys.argv[1])\n" + body for key, body in DRIVERS.items()}
CASES["closed_callback"] = """\
import sys
def transform(x):
    return 41 // (x - 3)
def accept(x):
    return x % 3
n = int(sys.argv[1])
print(sum(map(transform, filter(accept, range(n, -n, -2)))))
"""
CASES["signed_range"] = """\
import sys
def shift(x):
    return x - 8
def run(n):
    return sum(shift(x) for x in range(-7, 15, n))
print(run(int(sys.argv[1])))
"""
CASES["callback_error"] = """\
import sys
def transform(x):
    return 11 // x
n = int(sys.argv[1])
print(sum(map(transform, range(n, -5, -2))))
"""
CASES["inline_reset"] = """\
import sys
def run(n):
    for i in range(n):
        x = list(range(i))
    return sum(x)
n = int(sys.argv[1])
total = 0
for k in range(3):
    total += run(n - k)
print(total)
"""


@pytest.mark.parametrize("case", CASES)
def test_loop_exit_plans(case):
    assert plan(CASES[case])


@pytest.mark.parametrize("case", CASES)
def test_loop_exit_and_guard_recovery(tmp_path, case):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "exit.py"
    app.write_text(CASES[case])
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for index, n in enumerate((3, 5, 0, 1, 2, -1, 7, 0, 4)):
            args = [str(n)]
            expected = subprocess.run([sys.executable, "-B", app, *args], env=env,
                                      capture_output=True, timeout=20)
            result = engine.run(app, args, timeout=20)
            route = "child" if not index or expected.returncode else "native" if index == 1 else "reused"
            assert result.route == route, (n, result)
            assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
            if expected.returncode:
                assert result.stderr.splitlines()[-1] == expected.stderr.splitlines()[-1]
            else:
                assert not result.stderr

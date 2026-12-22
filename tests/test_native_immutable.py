"""A standalone tuple owns storage but never exposes list operations."""
import builtins
import os
from pathlib import Path
import runpy
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]

SHARED = """\
import sys
def fold(seq):
    s = 0
    for item in seq[1:-1]:
        s += item
    return s
def run(start, stop, step):
    seq = tuple(range(start, stop, step))
    other = seq
    return fold(seq) + len(other) + fold(other)
print(run(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
"""


def test_shared_tuple_has_one_owner_and_no_writes():
    def run(n):
        seq = tuple(range(n))
        alias = seq
        return seq[1] + alias[-1] + len(seq)

    _, _, rows, owned = st.compile_print_entry(run, (st.ST_ARG_I64,))
    assert len(owned) == 1
    assert [a for op, a, _, _, imm, _ in rows
            if op == st.ST_CALL_HELPER and imm == st.ST_HELPER_LOCAL_RANGE] == [8 * owned[0]]
    assert all(op != st.ST_ARR_STORE for op, *_ in rows)
    assert st.compile_linkable_stencil(run, (st.ST_ARG_I64,), {}) is None
    assert plan(SHARED)


@pytest.mark.parametrize("scope,name", [
    ("globals", "range"), ("globals", "tuple"), ("builtins", "range"), ("builtins", "tuple"),
])
def test_constructor_identity(scope, name):
    namespace = {"__builtins__": vars(builtins).copy()}
    target = namespace if scope == "globals" else namespace["__builtins__"]
    target[name] = list
    exec("def make(n): return len(tuple(range(n)))", namespace)
    assert st.compile_print_entry(namespace["make"], (st.ST_ARG_I64,)) is None


@pytest.mark.parametrize("operation", [
    "x[0] = 7", "x[1:2] = [3]", "x[0] += 2", "x.append(9)", "x.clear()",
    "x.pop()", "x.reverse()", "x[:] = x[::-1]", "x[0:1][0] = 6",
])
@pytest.mark.parametrize("inline", [True, False])
def test_no_mutation_through_alias_or_helper(operation, inline):
    prefix = "seq = tuple(range(7))\n"
    if inline:
        source = f"def use(x):\n    {operation}\n    return len(x)\n{prefix}print(use(seq))"
    else:
        source = f"{prefix}x = seq\n{operation}\nprint(len(seq))"
    assert plan(source) is None


@pytest.mark.parametrize("result", ["x is x", "x == x", "x + x"])
def test_no_tuple_comparison_or_identity(result):
    assert plan(f"x = tuple(range(3))\nprint({result})") is None


def test_no_borrowing_from_a_mutable_input():
    def snapshot(n):
        items = list(range(n))
        saved = tuple(items)
        items[2] = 88
        return saved[2]

    _, _, rows, owned = st.compile_print_entry(snapshot, (st.ST_ARG_I64,))
    original, copy = owned
    assert copy != original
    assert all(a == 8 * original for op, a, *_ in rows if op == st.ST_ARR_STORE)
    assert any(op == st.ST_ARR_LOAD and a == 8 * copy for op, a, *_ in rows)


def test_repeated_construction_with_dead_or_retained_values():
    assert plan("""\
total = 0
for n in range(20):
    total += len(tuple(range(n)))
    for i in tuple(range(n, 0, -1)):
        total += i
print(total)
""")
    assert plan("""\
for n in range(2, 8):
    values = tuple(range(n))
    if n == 2:
        saved = values
print(saved[-1])
""")


@pytest.mark.parametrize("pattern", ["{}:", ":{}"])
@pytest.mark.parametrize("operation", ["len", "sum", "max"])
def test_slice_literals_clip_before_conversion(pattern, operation):
    def compile_bound(n):
        subscript = pattern.format(n)
        return plan(f"xs = tuple(range(8))\nprint({operation}(xs[{subscript}]))")

    limit = compile_bound(sys.maxsize)
    assert limit and compile_bound(1 << 64) == limit and compile_bound(1 << 63) == limit
    # CPython sometimes emits a separate integer load for negative
    # bounds. A wide integer outside a slice constant still declines.
    large_negative = compile_bound(-(1 << 64))
    assert large_negative is None or large_negative == compile_bound(-sys.maxsize - 1)


@pytest.mark.parametrize("write", ["alias[1] = 92", "alias.clear()", "alias.reverse()",
                                    "alias.append(item)", "alias.pop()"])
def test_mutable_slice_never_observes_a_write_through_an_alias(write):
    assert plan(f"""\
xs = list(range(4)) * 2
alias = xs
total = 0
for item in xs[:]:
    {write}
    total += item
print(total)
""") is None


def test_mutable_slice_proof_uses_inlined_descriptor_and_loop_extent():
    source = """\
def update(target):
    target[1] = 99
    return target[1]
xs = list(range(6))
ys = list(range(6))
total = update(xs)
for item in xs[1:-1]:
    total += update(ys) + item
print(total + update(xs))
"""
    assert plan(source)
    assert plan(source.replace("update(ys)", "update(xs)")) is None


def test_portable_range_values_and_guard_recovery(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    app = tmp_path / "series.py"
    app.write_text(SHARED)
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for args, route in [((1, 90, 3), "child"), ((9, -20, -2), "native"),
                            ((8, 8, 1), "reused"), ((1, 2, 0), "child"),
                            ((-10, 100, 7), "reused")]:
            result = engine.run(app, list(map(str, args)), timeout=20)
            assert result.route == route, result
            if not args[2]:
                assert result.returncode and not result.stdout and result.stderr.count(b"ValueError:") == 1
                continue
            values = tuple(range(*args))
            assert result.returncode == 0 and not result.stderr
            assert result.stdout.splitlines() == [str(2 * sum(values[1:-1]) + len(values)).encode()]

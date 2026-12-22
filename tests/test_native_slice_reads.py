"""Checked reads from nonescaping numeric slices, with or without a container call."""
import os
from pathlib import Path
import runpy
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("view", ["xs[lo:hi]", "list(xs[lo:hi])", "tuple(xs[lo:hi])"])
def test_index_checks_are_relative_to_slice_and_own_no_new_arrays(view):
    ns = {}
    exec(f"def read(lo, hi, k):\n    xs = list(range(12))\n    return {view}[k]", ns)
    _, _, rows, owners = st.compile_print_entry(ns["read"], (st.ST_ARG_I64,) * 3)
    assert len(owners) == 1
    assert [row[4] for row in rows if row[0] == st.ST_CALL_HELPER] == [st.ST_HELPER_LOCAL_RANGE]
    assert sum(row[0] == st.ST_DEOPT for row in rows) == 2
    assert [row[1] for row in rows if row[0] == st.ST_ARR_LOAD] == [8 * owners[0]]


@pytest.mark.parametrize("read", [
    "list(xs[:])[True]", "tuple(xs[-5:])[False]", "xs[1:][xs[:3][1] - 2]",
    "len(tuple(xs[2:6]))", "sum(list(xs[2:6]))", "min(tuple(xs[1:5]))",
    "max(list(tuple(xs[1:5])))", "all(list(xs[:]))", "any(tuple(xs[:1]))",
])
def test_scalar_observers_do_not_require_materialization(read):
    assert plan(f"xs = list(range(9))\nprint({read})")


@pytest.mark.parametrize("tail", [
    "print(tuple(xs[2:8])[xs.pop()])",
    "print(list(xs[:])[alias.pop()])",
    "print(xs[:][12345678901234567890123456789])",
    "print(list(xs[:])[0.5])",
    "print(tuple(xs[:]))",
    "list(xs[:])[2] = 99\nprint(xs[2])",
    "print(list(xs[1:]).pop())",
    "saved = list(xs[:])\nsaved[0] = 99\nprint(xs[0])",
    "total = 0\nfor i in tuple(xs[1:]):\n    alias.reverse()\n    total += i\nprint(total)",
])
def test_declines_invalid_indices_and_observable_copies(tail):
    assert plan(f"xs = list(range(10))\nalias = xs\n{tail}") is None


def test_index_effects_are_checked_against_the_correct_owner():
    source = """\
def choose(other):
    other[0] = 57
    return 0
xs = list(range(10))
alias = xs
ys = list(range(10))
print(list(xs[:])[choose(ys)])
"""
    assert plan(source)
    assert plan(source.replace("choose(ys)", "choose(alias)")) is None


@pytest.mark.parametrize("name", ["tuple", "list"])
def test_shadowed_slice_constructor_declines(name):
    ns = {name: lambda values: [42]}
    exec(f"def read():\n    xs = [i * 2 for i in range(12)]\n    return {name}(xs[:])[0]", ns)
    assert st.compile_print_entry(ns["read"], (), comprehensions=True) is None


@pytest.mark.parametrize("view", ["xs[lo:hi]", "tuple(xs[lo:hi])", "list(xs[lo:hi])"])
@pytest.mark.parametrize("step", [1, 0.25])
def test_signed_indices_and_clipping_match_python(view, step, tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    script = tmp_path / "segment.py"
    script.write_text(f"""\
import sys
def read(xs, lo, hi, k):
    return {view}[k]
xs = [i * {step} for i in range(12)]
print(read(xs, int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
""")
    assert plan(script.read_bytes())
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    edge = sys.maxsize
    cases = [(2, 7, 1), (4, 10, -1), (-edge-1, edge, -12), (-9, -4, -5),
             (2, 7, 5), (2, 7, -6), (8, 1, 0), (2, 2, -1), (1, 10, -edge-1),
             (0, 6, edge), (2, 10, 1 << 100), (3, 11, -2)]
    xs = [i * step for i in range(12)]
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, (lo, hi, k) in enumerate(cases):
            result = engine.run(script, list(map(str, (lo, hi, k))), timeout=15)
            try:
                expected = xs[lo:hi][k]
            except IndexError:
                assert result.route == "child" and result.returncode and not result.stdout
                assert result.stderr.count(b"IndexError:") == 1, result
            else:
                assert result.route == ("child" if i == 0 else "native" if i == 1 else "reused"), result
                assert not result.returncode and not result.stderr
                assert result.stdout.splitlines() == [str(expected).encode()]

"""Nonescaping named slices must retain Python's snapshot semantics."""
import os
from pathlib import Path
import runpy
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]

READ = """\
import sys
def edges(section):
    if len(section) == 0:
        return 0
    return section[0] * 3 - section[-1]
def fold(section):
    total = 0
    for value in section:
        total += value * value
    return total + sum(section)
data = {constructor}(range(-11, 24))
lo = int(sys.argv[1])
hi = int(sys.argv[2])
window = data[lo:hi]
print(edges(window) + fold(window) + len(window) + sum(window))
"""

ZIP = """\
import sys
def combine(left, right):
    total = 0
    for x, y in zip(left, right):
        total += x * 13 - y
    return total
def run(first, stop):
    a = list(range(23))
    b = tuple(range(-12, 31, 2))
    left = a[first:stop]
    right = b[2:-3]
    return combine(left, right) + len(left) - len(right)
print(run(int(sys.argv[1]), int(sys.argv[2])))
"""

BACKEDGE = """\
def read(xs, ys):
    part = xs[1:6]
    alias = {owner}
    total = 0
    for j in range(4):
        total += part[0]
        alias[1] = j + 80
    return total
print(read(list(range(10)), list(range(9))))
"""


@pytest.mark.parametrize("constructor", ["list", "tuple"])
def test_named_window_is_reused_in_driver_and_two_helpers(constructor):
    assert plan(READ.format(constructor=constructor))


def test_no_materialization_for_repeated_reads():
    def consume(n):
        data = list(range(n))
        part = data[1:-1]
        return sum(part) + len(part) + part[-1]

    _, _, rows, owners = st.compile_print_entry(consume, (st.ST_ARG_I64,))
    assert len(owners) == 1
    assert any(row[0] == st.ST_ARR_LOAD and row[1] == owners[0] * 8 for row in rows)


def test_zip_uses_independent_starts_and_shorter_length():
    assert plan(ZIP)


@pytest.mark.parametrize("write", [
    "alias[2] = 50", "alias.append(18)", "alias.clear()", "alias.reverse()", "alias.pop()",
])
def test_mutation_between_reads_invalidates_borrow(write):
    assert plan(f"""\
source = list(range(20))
alias = source
win = source[2:8]
before = sum(win)
{write}
print(before + win[0])
""") is None


def test_write_through_inlined_parameter_checks_storage_identity():
    source = """\
def change(target):
    target[2] = 99
    return target[2]
src = list(range(18))
other = list(range(13))
span = src[2:7]
value = change(other)
print(value + sum(span))
"""
    assert plan(source)
    assert plan(source.replace("change(other)", "change(src)")) is None


def test_write_after_read_can_reach_next_iteration():
    assert plan(BACKEDGE.format(owner="ys"))
    assert plan(BACKEDGE.format(owner="xs")) is None


def test_each_iteration_takes_a_fresh_snapshot_before_the_read():
    assert plan("""\
data = list(range(9))
total = 0
for k in range(4):
    win = data[1:6]
    total += win[0]
    data[1] = k + 80
print(total)
""")


def test_one_mutating_predecessor_invalidates_a_later_read():
    assert plan("""\
import sys
data = list(range(9))
win = data[1:6]
if int(sys.argv[1]) > 0:
    data[1] = 88
print(sum(win))
""") is None


def test_floating_window_read_keeps_element_type():
    def read(n):
        data = [j * 0.25 for j in range(n)]
        win = data[1:7]
        total = 0.0
        for x in win:
            total += x
        return total + win[0]

    _, _, rows, owners = st.compile_print_entry(read, (st.ST_ARG_I64,), comprehensions=True)
    assert len(owners) == 1
    assert rows[-1][0] == st.ST_RET_F64


def test_iteration_via_zip_cannot_observe_writes_to_either_original():
    source = """\
a = list(range(11))
b = list(range(14))
c = list(range(15))
left = a[1:6]
right = b[2:10]
total = 0
for x, y in zip(left, right):
    total += x - y
    c[4] = y
print(total)
"""
    assert plan(source)
    for owner in ("a", "b"):
        assert plan(source.replace("c[4]", f"{owner}[4]")) is None


@pytest.mark.parametrize("tail", [
    "win[0] = 7\nprint(src[2])", "win.reverse()\nprint(src[2])",
    "print(win)", "print(win is src)", "win = src[:3]\nprint(len(win))",
])
def test_no_writable_alias_escape_or_rebinding(tail):
    assert plan("src = list(range(8))\nwin = src[2:5]\n" + tail) is None


@pytest.fixture
def engine(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        yield worker


@pytest.mark.parametrize("source", [READ.format(constructor="list"), READ.format(constructor="tuple"), ZIP])
def test_portable_named_windows_match_python(engine, tmp_path, source):
    app = tmp_path / "summarize.py"
    app.write_text(source)
    bounds = [(1, 7), (-7, -1), (0, 100), (4, 4), (6, 2), (-sys.maxsize - 1, sys.maxsize), (-6, -5)]
    for i, (lo, hi) in enumerate(bounds):
        result = engine.run(app, [str(lo), str(hi)], timeout=20)
        if source == ZIP:
            left = list(range(23))[lo:hi]
            right = tuple(range(-12, 31, 2))[2:-3]
            expected = sum(x * 13 - y for x, y in zip(left, right)) + len(left) - len(right)
        else:
            part = list(range(-11, 24))[lo:hi]
            edges = part[0] * 3 - part[-1] if part else 0
            expected = edges + sum(x*x for x in part) + 2 * sum(part) + len(part)
        assert result.route == ("child" if i == 0 else "native" if i == 1 else "reused"), result
        assert not result.returncode and not result.stderr
        assert result.stdout.splitlines() == [str(expected).encode()]


def test_portable_loop_backedge_falls_back_with_original_snapshot(engine, tmp_path):
    app = tmp_path / "backedge.py"
    app.write_text(BACKEDGE.format(owner="xs"))
    for _ in range(2):
        result = engine.run(app, timeout=20)
        assert result.route == "child" and not result.returncode and not result.stderr, result
        assert result.stdout.splitlines() == [b"4"]

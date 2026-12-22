"""Shared standalone/host lowering for lists owned by a scalar entry."""
import ctypes
from pathlib import Path
import runpy

import pytest

from recompyler import _stencil_compile as st


@pytest.fixture
def adapter():
    if not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"):
        pytest.skip("requires fork native frames")
    from _recompyler_adapter import adapter
    return adapter


def sieve():
    source = Path(__file__).resolve().parents[1] / "examples" / "prime_sieve.py"
    return runpy.run_path(str(source))["main"]


def test_private_list_spec_is_relocatable():
    fn = sieve()
    spec = st.compile_stencil(fn, arg0=0)
    assert spec[3] & st.ST_GUARD_PRIVATE_LISTS
    assert spec[5][4][1]
    assert len(spec[5][3]) == 2
    assert {name for name, _ in spec[5][0]} == {"mark", "total"}
    helpers = {imm for op, _, _, _, imm, _ in spec[2] if op == st.ST_CALL_HELPER}
    assert helpers == {st.ST_HELPER_LOCAL_FILL, st.ST_HELPER_LOCAL_APPEND}


def test_owned_storage_restarts_cleanly_and_grows(adapter):
    fn = sieve()
    inputs = (-3, 0, 2, 3, 31, 1024, 123_456, 3, 100_000)
    expected = [fn(i) for i in inputs]
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn, arg0=0))
    try:
        assert [fn(i) for i in inputs] == expected
        assert handle.owner.hits == len(inputs)
    finally:
        handle.close()


def test_helper_code_changes_before_and_after_installation(adapter):
    fn = sieve()
    ns = fn.__globals__
    spec = st.compile_stencil(fn, arg0=0)
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert fn(10) == 17
        ns["total"].__code__ = (lambda xs: len(xs)).__code__
        assert fn(10) == 4
        ns["mark"] = lambda xs, p: None
        assert fn(10) == 8
        assert handle.owner.hits == 1
    finally:
        handle.close()
    with pytest.raises(ValueError, match="stale private list"):
        adapter.install_stencil(fn, *spec)


def test_first_append_in_helper_specializes_all_aliases(adapter):
    ns = {}
    exec("""
def put(xs, i):
    xs.append(i * 0.5)

def last(xs):
    return xs[-1] + 1.25

def run(n):
    data = []
    alias = data
    for i in range(n):
        put(alias, i)
    return last(data)
""", ns)
    fn = ns["run"]
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn, arg0=1))
    try:
        assert fn(4096) == 2048.75
        with pytest.raises(IndexError):
            fn(0)
        assert fn(2) == 1.75
        assert handle.owner.hits == 2
    finally:
        handle.close()


def test_conflicting_append_types_across_aliases_decline():
    ns = {}
    exec("""
def put(xs, i):
    xs.append(i * 0.5)

def run(n):
    data = []
    alias = data
    for i in range(n):
        put(alias, i)
        data.append(i)
    return len(data)
""", ns)
    spec = st.compile_stencil(ns["run"], arg0=1)
    assert spec is None or not spec[3] & st.ST_GUARD_PRIVATE_LISTS


def test_checked_failure_replays_only_private_writes(adapter):
    ns = {}
    exec("""
def square(xs):
    return xs[0] * xs[0]

def run(n):
    xs = []
    for i in range(1):
        xs.append(n)
    return square(xs)
""", ns)
    fn = ns["run"]
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn, arg0=10))
    try:
        assert fn(2**40) == 2**80
        assert handle.owner.hits == 0
        assert fn(5) == 25
        assert handle.owner.hits == 1
    finally:
        handle.close()


@pytest.mark.parametrize("expr", ["xs[0]", "abs(xs[0])", "xs.pop()", "xs"])
def test_no_escape_or_reboxing_of_forwarded_inputs(expr):
    ns = {}
    exec(f"""
def forward(xs):
    return {expr}

def run(n):
    xs = []
    for i in range(1):
        xs.append(n)
    return forward(xs)
""", ns)
    assert st.compile_stencil(ns["run"], arg0=1000) is None


def test_materialize_strided_range_for_guarded_helper(adapter):
    ns = {}
    exec("""
def read(values):
    return values[0] + values[-1]

def run(n, step):
    result = 0
    for i in range(2):
        values = list(range(n + i, 0, step))
        result += read(values)
    return result
""", ns)
    fn = ns["run"]
    expected = fn(100000, -7)
    spec = st.compile_stencil(fn, arg_kinds=(st.ST_ARG_I64,) * 2)
    assert spec[3] & st.ST_GUARD_PRIVATE_LISTS
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert fn(100000, -7) == expected
        with pytest.raises(ValueError):
            fn(5, 0)
        with pytest.raises(IndexError):
            fn(5, 1)
        assert handle.owner.hits == 1
    finally:
        handle.close()


def test_helper_cannot_publish_private_storage():
    ns = {}
    exec("""
saved = []
def publish(xs):
    saved.append(xs)

def run(n):
    xs = [0] * n
    for i in range(n):
        xs[i] = i
    publish(xs)
    return len(xs)
""", ns)
    assert st.compile_stencil(ns["run"], arg0=0) is None
    assert ns["saved"] == []


def test_private_list_pop_reverse_clear_in_helper(adapter):
    ns = {}
    exec("""
def consume(xs):
    xs.reverse()
    result = xs.pop(1) * 3 + xs.pop()
    xs.clear()
    return result

def run(n):
    data = []
    for i in range(n):
        data.append(i)
    result = consume(data)
    data.append(5)
    return result + len(data)
""", ns)
    fn = ns["run"]
    expected = [fn(3), fn(4096)]
    spec = st.compile_stencil(fn, arg0=3)
    assert spec[3] & st.ST_GUARD_PRIVATE_LISTS
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert [fn(3), fn(4096)] == expected
        with pytest.raises(IndexError):
            fn(1)
        assert handle.owner.hits == 2
    finally:
        handle.close()


def private_permutation(n, k):
    xs = list(range(1, n + 1))
    scratch = list(range(n))
    put = xs.insert
    take = xs.pop
    result = 0
    for i in range(3):
        scratch = xs[:]
        scratch[:k+1] = scratch[k::-1]
        put(i, take(0))
        result += scratch[0] * 7 + scratch[-1] + xs[0]
    return result


def insert_at(n, index):
    xs = list(range(1, n + 1))
    for i in range(2):
        xs.insert(index, i + 100)
    result = 0
    for j in range(len(xs)):
        result += (j + 1) * xs[j]
    return result


def reverse_prefix(n, start, stop):
    xs = list(range(1, n + 1))
    for i in range(1):
        xs[:stop] = xs[start::-1]
    result = 0
    for j in range(len(xs)):
        result += (j + 1) * xs[j]
    return result


def independent_copy(n):
    xs = list(range(1, n + 1))
    ys = xs[:]
    for i in range(n):
        ys[i] += 1
    return xs[0] + ys[0]


@pytest.mark.parametrize("fn,cases", [
    (private_permutation, [(n, k) for n in (1, 3, 16, 1025, 8193) for k in (0, 1, n-1, n+3)]),
    (insert_at, [(n, i) for n in (0, 1, 5, 1024, 2048)
                 for i in (-2**63, -n-1, -1, 0, 2, n, 2**63-1)]),
    (independent_copy, [(1,), (20,), (1025,), (10_000,)]),
])
def test_hosted_list_operations_without_helpers(adapter, fn, cases):
    expected = [fn(*args) for args in cases]
    spec = st.compile_stencil(fn, arg_kinds=[st.ST_ARG_I64] * len(cases[0]))
    assert spec and spec[3] & st.ST_GUARD_PRIVATE_LISTS
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert [fn(*args) for args in cases] == expected
        assert handle.owner.hits == len(cases)
    finally:
        handle.close()


def test_reverse_assignment_checks_normalized_lengths(adapter):
    cases = [(n, start, stop) for n in (0, 1, 2, 7)
             for start in (-2**63, -9, -2, -1, 0, 1, 6, 2**63-1)
             for stop in (-2**63, -9, -2, -1, 0, 1, 2, 7, 2**63-1)]
    # Exercise both transitions from scratch storage and growth of a
    # previously allocated buffer, with an overlapping tail in each case.
    cases.extend([(1024, -1, 0), (1024, 999, 1), (2048, 2046, 100), (2048, 2, 2047)])
    expected = [reverse_prefix(*args) for args in cases]
    spec = st.compile_stencil(reverse_prefix, arg0=7)
    handle = adapter.install_stencil(reverse_prefix, *spec)
    try:
        for args, want in zip(cases, expected):
            before = handle.owner.hits
            assert reverse_prefix(*args) == want
            assert handle.owner.hits - before == 1
    finally:
        handle.close()


def test_resize_preserves_saved_receiver_and_replays_empty_read(adapter):
    def edit(n, start, stop):
        xs = list(range(1, n + 1))
        alias = xs
        add = xs.append
        for i in range(1):
            xs[:stop] = xs[start::-1]
        first = alias[0]
        add(41)
        return first + 3 * len(alias) + 5 * xs[-2] + 7 * alias[-1]

    # Grow past scratch capacity, shrink, then remove the last element.
    # A failed read must restart in Python without retiring the entry.
    valid = [(1024, -1, 0), (2048, 2, 2047), (8, 1, 2), (1025, 1024, 1)]
    expected = [edit(*args) for args in valid]
    spec = st.compile_stencil(edit, arg_kinds=[st.ST_ARG_I64] * 3)
    assert spec and spec[3] & st.ST_GUARD_PRIVATE_LISTS
    handle = adapter.install_stencil(edit, *spec)
    try:
        for i, (args, want) in enumerate(zip(valid, expected)):
            if i == 2:
                with pytest.raises(IndexError, match="list index out of range"):
                    edit(8, -9, 8)
                assert handle.owner.hits == i
            assert edit(*args) == want
            assert handle.owner.hits == i + 1
    finally:
        handle.close()


def test_private_copy_preserves_observers_and_rejects_mutating_bounds():
    def observed(n):
        xs = list(range(1, n + 1))
        ys = list(range(n))
        old = ys
        for i in range(n):
            ys = xs[:]
            ys[0] += 1
        return old[0] + ys[0]

    def mutating(n):
        xs = list(range(1, n + 1))
        for i in range(1):
            xs[:xs.pop()] = xs[2::-1]
        return len(xs)

    assert st.compile_stencil(observed, arg0=5) is None
    assert st.compile_stencil(mutating, arg0=5) is None
    assert observed(5) == 2
    assert mutating(5) == 3


def test_private_float_copy_and_insertion(adapter):
    def update(n):
        xs = [1.25] * n
        ys = xs[:]
        for i in range(2):
            ys.insert(0, -2.5)
            ys[:3] = ys[2::-1]
        return ys[0] + xs[0] + ys[1]

    expected = update(1024)
    spec = st.compile_stencil(update, arg0=1024)
    assert spec is not None
    handle = adapter.install_stencil(update, *spec)
    try:
        assert update(1024) == expected
        assert handle.owner.hits == 1
    finally:
        handle.close()


def test_no_helper_list_guard_and_decline(adapter):
    ns = {}
    exec("""def total(n):
    values = list(range(1, n + 1))
    for i in range(1):
        values.insert(0, values.pop())
    return values[0] + 1
""", ns)
    fn = ns["total"]
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn, arg0=4))
    try:
        assert fn(4) == 5
        with pytest.raises(IndexError):
            fn(0)
        ns["list"] = lambda it: [99]
        assert fn(4) == 100
        assert handle.owner.hits == 1
    finally:
        handle.close()


def test_cannot_drop_live_storage_from_a_private_plan(adapter):
    fn = sieve()
    args, count, rows, flags, pc, extra = st.compile_stencil(fn, arg0=1)
    assert extra[3]
    without_storage = (*extra[:3], (), *extra[4:])
    with pytest.raises(ValueError, match="lacks storage"):
        adapter.install_stencil(fn, args, count, rows, flags, pc, without_storage)

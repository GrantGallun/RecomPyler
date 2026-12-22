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

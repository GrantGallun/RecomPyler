"""Repeated read-only traversals of numeric records and Python formatting tails."""
import ctypes
from contextlib import contextmanager
from pathlib import Path
import runpy
import struct

import pytest

from recompyler import _stencil_compile as st

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched interpreter")

REPEAT = """
class Body:
    def __init__(self, x, y):
        self.x = x
        self.square = y * y
        self.sum = x + y
        self.diff = x - y

def reduce_rows(rows):
    a = 0.0
    b = 0.0
    for row in rows:
        a += row.square + row.x
    for row in rows:
        b += row.sum - row.diff
    return a, b

def run(n):
    rows = [Body(i * 0.125, (i % 13 - 6) * 0.5) for i in range(n)]
    a, b = reduce_rows(rows)
    return f"{a:.8f}/{b:+.2f}"
"""

NESTED = """
class Sample:
    def __init__(self, x):
        self.x = x

class Scale:
    def __init__(self, y):
        self.twice = y + y
        self.square = y * y

def score(samples, scales):
    count = 0
    total = 0.0
    for item in samples:
        for scale in scales:
            amount = item.x * scale.twice - scale.square
            if amount > 0.0:
                count += 1
                total += amount
    return count, total

def run(m, n):
    samples = [Sample(i * 0.125) for i in range(m)]
    scales = [Scale(j * 0.025) for j in range(n)]
    return score(samples, scales)
"""


@pytest.fixture(autouse=True)
def adapter():
    from _recompyler_adapter import adapter
    return adapter


def namespace(source):
    ns = {}
    exec(source, ns)
    return ns


@contextmanager
def packed(adapter, fn, columns, *, formatted=False):
    spec = st.compile_stencil(fn, require_loop=True)
    assert spec and len(spec[5][3]) == columns
    assert bool(spec[3] & st.ST_RESUME_PAIR) == formatted
    assert all(row[0] != st.ST_CALL_HELPER or row[4] != st.ST_HELPER_VOBJ_NEW for row in spec[2])
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


def test_repeated_traversal_and_formatting(adapter):
    fn = namespace(REPEAT)["run"]
    sizes = (-10, 0, 1, 1023, 1024, 1025, 4097, 3, 0)
    expected = [fn(n) for n in sizes]
    with packed(adapter, fn, 4, formatted=True) as owner:
        assert [fn(n) for n in sizes] == expected
        assert owner.hits == len(sizes)


def test_outer_stream_and_nested_columns(adapter):
    fn = namespace(NESTED)["run"]
    sizes = [(-2, 5), (0, 0), (4, 0), (3, 10), (100, 71), (42, 2049), (3, 1)]
    expected = [fn(*args) for args in sizes]
    with packed(adapter, fn, 2) as owner:
        for args, (count, total) in zip(sizes, expected):
            got = fn(*args)
            assert type(got[0]) is int and got[0] == count
            assert type(got[1]) is float and struct.pack("d", got[1]) == struct.pack("d", total)
        assert owner.hits == len(sizes)


def test_empty_outer_does_not_suppress_second_producer_error(adapter):
    fn = namespace(NESTED.replace("j * 0.025", "1.0 / (j - 2)"))["run"]
    with packed(adapter, fn, 2) as owner:
        with pytest.raises(ZeroDivisionError):
            fn(0, 3)
        assert owner.hits == 0
        assert fn(0, 2) == (0, 0.0)
        assert owner.hits == 1


@pytest.mark.parametrize("formatted", [False, True])
def test_ray_wrapper_matches_python_and_rechecks_class(adapter, formatted):
    suite = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench_suite.py"))
    source = suite["WORKLOADS"]["10_ray_oop"]
    if not formatted:
        source = source.replace('return f"{h}:{t:.4f}"', 'return h, t')
    ns = namespace(source)
    fn = ns["run"]
    expected = fn()
    with packed(adapter, fn, 4, formatted=formatted) as owner:
        for _ in range(10):
            assert fn() == expected
        assert owner.hits == 10 and owner.field_packs == 0
        ns["Vec3"].norm2 = lambda self: 0.0
        with pytest.raises(ZeroDivisionError):
            fn()
        assert owner.hits == 10


def test_integer_derived_field_overflow_restarts_in_python(adapter):
    ns = namespace(REPEAT.replace("i * 0.125, (i % 13 - 6) * 0.5", "i, i * 1000000000")
                   .replace("0.0", "0").split("    a, b = reduce_rows")[0] + "    return reduce_rows(rows)\n")
    fn = ns["run"]
    small, big = fn(2), fn(12)
    with packed(adapter, fn, 4) as owner:
        assert fn(2) == small and owner.hits == 1
        assert fn(12) == big and owner.hits == 1


@pytest.mark.parametrize("replacement", [
    "self.square = abs(y)",
    "self.square = y / x",
    "self.square = x ** 2",
    "self.square = y * y\n        self.square = x",
    "self.square = x\n        log.append(y)",
])
def test_unsupported_initializers_decline(replacement):
    fn = namespace(REPEAT.replace("self.square = y * y", replacement))["run"]
    assert st.compile_stencil(fn) is None


def test_formatting_tail_never_reads_omitted_lists():
    fn = namespace(REPEAT.replace("{b:+.2f}", "{rows}"))["run"]
    assert st.compile_stencil(fn) is None


def test_invalid_resume_site_is_rejected(adapter):
    fn = namespace(REPEAT)["run"]
    spec = st.compile_stencil(fn)
    assert spec[3] & st.ST_RESUME_PAIR
    for pc in (-2, 0, 1, 2, len(fn.__code__.co_code), 1 << 34):
        with pytest.raises(ValueError, match="invalid pair continuation"):
            adapter.install_stencil(fn, *spec[:4], pc, spec[5])


def test_after_loop_value_cannot_escape_uninitialized():
    fn = namespace(REPEAT.replace("return a, b", "return a, row.x"))["run"]
    assert st.compile_stencil(fn) is None
    with pytest.raises(UnboundLocalError):
        fn(0)

"""Input packing must observe each call and reject non-exact numeric types."""
from contextlib import contextmanager
import ctypes
import sys

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@contextmanager
def installed(fn, **kwargs):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(fn, **kwargs)
    assert spec is not None
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


@pytest.mark.parametrize("nested", [False, True])
def test_integer_pack_mutation_and_exactness(nested):
    from recompyler import _stencil_compile as st

    def flat(values, i):
        return values[i]

    def row(values, i):
        last = values[-1]
        return last[i]

    class Int(int):
        pass

    fn = row if nested else flat
    data = [0]
    values = ([], (), data) if nested else data
    kind = st.ST_ARG_I64_ROWS if nested else st.ST_ARG_I64_SEQ_RO
    with installed(fn, arg_kinds=(kind, st.ST_ARG_I64)) as owner:
        for v in (-1, 0, 1, 2**30 - 1, 2**30, -2**30, 2**62, -2**63, 2**63 - 1):
            data[0] = v
            assert fn(values, 0) == v
        data.append(-51)
        assert fn(values, -1) == -51
        assert owner.hits == 10
        for v in (2**63, -2**63 - 1, Int(23), True, 4.125):
            data[0] = v
            assert fn(values, 0) is v
        assert owner.hits == 10


def test_tuple_pack_reuse_eviction_and_release():
    from recompyler import _stencil_compile as st

    def read(xs, i):
        return xs[i]

    a = tuple(range(128))
    b = tuple(range(200, 328))
    ra, rb = sys.getrefcount(a), sys.getrefcount(b)
    with installed(read, arg_kinds=(st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64)) as owner:
        assert read(a, 2) == 2 and read(a, -1) == 127
        assert owner.pack_hits == 1 and sys.getrefcount(a) == ra + 1
        assert read(b, 2) == 202
        assert owner.pack_hits == 1 and sys.getrefcount(a) == ra
        assert sys.getrefcount(b) == rb + 1
        # A decline after borrowing the pack must release the snapshot.
        with pytest.raises(IndexError):
            read(b, 1000)
        assert owner.pack_hits == 2 and sys.getrefcount(b) == rb
        assert read(a, 0) == 0 and owner.pack_hits == 2
    del owner
    assert sys.getrefcount(a) == ra


def test_tuple_packs_require_deep_immutability_and_bounded_size():
    def read(rows, i):
        row = rows[i]
        return row[-1] + len(row)

    frozen = (tuple(range(128)), (), (-2**63,))
    nested = (list(range(128)),)
    outer = [tuple(range(128))]
    with installed(read) as owner:
        for rows in (nested, outer, ((1,),), (tuple(range(16385)),)):
            expected = rows[0][-1] + len(rows[0])
            assert read(rows, 0) == read(rows, 0) == expected
        nested[0][-1] = 200
        outer[0] = (-37, -91)
        assert read(nested, 0) == 328 and read(outer, 0) == -89
        assert owner.hits == 10 and owner.pack_hits == 0
        assert read(frozen, 0) == 255
        assert read(frozen, -1) == -2**63 + 1
        assert owner.pack_hits == 1
        invalid = (tuple(range(128)), (2**70,))
        assert read(invalid, 1) == 2**70 + 1
        assert owner.hits == 12 and owner.pack_hits == 1


def test_tuple_pack_limits_and_overlapping_calls():
    from concurrent.futures import ThreadPoolExecutor
    from recompyler import _stencil_compile as st

    def scan(a, b, c):
        total = 0
        for i in range(len(a)):
            total += a[i] + b[i] + c[i]
        return total

    values = [tuple(range(start, start + 4096)) for start in range(4)]
    jobs = [(values[i % 4], values[1], values[2]) for i in range(64)]
    expected = [scan(*args) for args in jobs]
    with installed(scan, arg_kinds=(st.ST_ARG_I64_SEQ_RO,) * 3) as owner:
        assert scan(*jobs[0]) == scan(*jobs[0]) == expected[0]
        assert owner.pack_hits == 2
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(lambda args: scan(*args), jobs)) == expected

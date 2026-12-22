"""Guarded register-to-array stores in Windows x64 Tier-0 groups."""
import array
from contextlib import contextmanager
import ctypes
import struct

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@contextmanager
def installed(fn, kinds):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(fn, arg_kinds=kinds)
    assert spec is not None
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


@pytest.mark.parametrize("flag", ["0", "1"])
@pytest.mark.parametrize("floating", [False, True])
def test_indexed_store_and_live_value(monkeypatch, flag, floating):
    from recompyler import _stencil_compile as st

    def update(data, i):
        value = data[i] * 3
        data[i] = value
        return value

    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", flag)
    kind = st.ST_ARG_F64_SEQ_RW if floating else st.ST_ARG_I64_SEQ_RW
    values = [1.25, -0.0, -3.5] if floating else [-4, 0, 7]
    data = array.array("d" if floating else "q", values)
    indices = (0, 1, -1, -3, 2)
    expected = [update(values, i) for i in indices]
    with installed(update, (kind, st.ST_ARG_I64)) as owner:
        if flag == "1":
            assert owner.fusion[1] >= 4
        else:
            assert owner.fusion == (0,) * 5
        assert [update(data, i) for i in indices] == expected
        assert data.tobytes() == array.array(data.typecode, values).tobytes()
        assert owner.hits == len(indices)


def test_store_preserves_raw_bits_and_negative_indices(monkeypatch):
    from recompyler import _stencil_compile as st

    def copy_one(src, dst, i):
        dst[i] = src[0]

    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    kinds = st.ST_ARG_F64_SEQ_RO, st.ST_ARG_F64_SEQ_RW, st.ST_ARG_I64
    with installed(copy_one, kinds) as owner:
        assert owner.fusion[:3] == (1, 2, 1)
        out = [1.0, 2.0]
        for bits, i in [(0x8000000000000000, -1), (0x7ff8000000000123, -2)]:
            value = struct.unpack("d", struct.pack("Q", bits))[0]
            copy_one([value], out, i)
            assert struct.pack("d", out[i]) == struct.pack("Q", bits)
        for i in (-3, 2, -(2**63), 2**63 - 1):
            with pytest.raises(IndexError):
                copy_one([0.0], out, i)
        with pytest.raises(IndexError):
            copy_one([0.0], [], 0)
        assert owner.hits == 2


@pytest.mark.parametrize("writable_first", [False, True])
def test_alias_and_late_bounds_failure(monkeypatch, writable_first):
    from recompyler import _stencil_compile as st

    def prefix(src, dst, n):
        for i in range(n):
            dst[i + 1] = src[i] + 3

    def reverse_args(dst, src, n):
        for i in range(n):
            dst[i + 1] = src[i] + 3

    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    kinds = st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64_SEQ_RW, st.ST_ARG_I64
    if writable_first:
        prefix = reverse_args
        kinds = kinds[1], kinds[0], kinds[2]
    with installed(prefix, kinds) as owner:
        assert owner.fusion[1] >= 4
        for container in (list, lambda xs: array.array("q", xs)):
            data = container([1, 0, 0, 0])
            prefix(data, data, 3)
            assert list(data) == [1, 4, 7, 10]
            data = container([7, 0, 0, 0])
            with pytest.raises(IndexError):
                prefix(data, data, 4)
            assert list(data) == [7, 10, 13, 16]
        # A writable first argument owns the shared shadow. An existing
        # read-only argument cannot be upgraded and declines immediately.
        assert owner.hits == (2 if writable_first else 0)


def test_late_decline_does_not_apply_prior_stores_twice(monkeypatch):
    from recompyler import _stencil_compile as st

    def update(data):
        for i in range(len(data)):
            data[i] = data[i] + 1

    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    with installed(update, (st.ST_ARG_I64_SEQ_RW,)) as owner:
        assert owner.fusion[1] >= 3
        values = [11, 19, 2**63 - 1]
        update(values)
        assert values == [12, 20, 2**63]
        assert owner.hits == 0


def test_ordered_stores_keep_source_live(monkeypatch):
    """Read a forwarded value after an aliasing write to its original array."""
    from recompyler import _stencil_compile as st

    def scatter(dst, i):
        index = i + 1
        dst[index] = index
        dst[0] = dst[index] + index
        return index

    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    with installed(scatter, (st.ST_ARG_I64_SEQ_RW, st.ST_ARG_I64)) as owner:
        assert owner.fusion[0] >= 2
        for i in (-4, -3, -2, -1, 0, 1):
            dst = [91, 89, 83]
            ref = dst.copy()
            ref[i + 1] = i + 1
            ref[0] = 2 * (i + 1)
            assert scatter(dst, i) == i + 1
            assert dst == ref
        assert owner.hits == 6

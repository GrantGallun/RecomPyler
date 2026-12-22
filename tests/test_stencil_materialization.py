"""Partial resumes must preserve untouched objects and committed writes."""
import ctypes

import pytest

from recompyler import _stencil_compile as st


pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


def unchanged(out, n, key):
    total = 1
    for i in range(n):
        out.append(i)
        total *= 100000000
    return key


def test_conditional_local_needs_an_initialization_check():
    def conditional(n):
        if n:
            value = 3
        return value

    def empty_range(n):
        for i in range(n):
            pass
        return i

    for fn in (conditional, empty_range):
        with pytest.raises(UnboundLocalError):
            fn(0)
        assert st.compile_stencil(fn, arg_kinds=(st.ST_ARG_I64,)) is None


def recursive(n, key):
    if n < 1:
        return key
    return recursive(n - 1, key) + 1


def test_recursive_base_case_preserves_identity_at_python_boundary():
    from _recompyler_adapter import adapter
    key = int("987654321123")
    spec = st.compile_stencil(recursive, arg_kinds=(st.ST_ARG_I64, st.ST_ARG_I64))
    assert spec and len(spec[0]) == 2
    handle = adapter.install_stencil(recursive, *spec)
    try:
        assert recursive(0, key) is key
        assert recursive(12, key) == key + 12
        assert handle.owner.hits == 2
    finally:
        handle.close()


def rebound(out, n, key):
    total = 1
    for i in range(n):
        key = key + 1
        out.append(i)
        total *= 100000000
    return key


def compile_mutating(fn, kind):
    spec = st.compile_stencil(fn, arg_kinds=(st.ST_ARG_PY_LIST, st.ST_ARG_I64, kind))
    assert spec and spec[5][7]
    return spec


@pytest.mark.parametrize("kind,key", [
    (st.ST_ARG_I64, int("987654321123")),
    (st.ST_ARG_F64, float("1.2345")),
    (st.ST_ARG_F64, float("-0.0")),
])
def test_scalar_identity_on_native_return_and_partial_resume(kind, key):
    from _recompyler_adapter import adapter
    spec = compile_mutating(unchanged, kind)
    assert all(py not in (1, 2) for _, locs, _ in spec[5][7] for py, _, _ in locs)
    handle = adapter.install_stencil(unchanged, *spec)
    try:
        for n in (0, 2, 6):
            out = []
            assert unchanged(out, n, key) is key
            assert out == list(range(n))
        assert handle.owner.hits == 2  # third call overflows after visible appends
    finally:
        handle.close()


def test_reassigned_argument_materializes_current_value():
    from _recompyler_adapter import adapter
    spec = compile_mutating(rebound, st.ST_ARG_I64)
    assert any(py == 2 for _, locs, _ in spec[5][7] for py, _, _ in locs)
    handle = adapter.install_stencil(rebound, *spec)
    try:
        for n in (1, 7):
            out = []
            assert rebound(out, n, 12345678) == 12345678 + n
            assert out == list(range(n))
        assert handle.owner.hits == 1
    finally:
        handle.close()


@pytest.mark.parametrize("change", [
    lambda pc, locs, stack: (-2, locs, stack),
    lambda pc, locs, stack: (pc + 1, locs, stack),
    lambda pc, locs, stack: (100000, locs, stack),
    lambda pc, locs, stack: (pc, ((1, 0, 256),), stack),
    lambda pc, locs, stack: (pc, locs, ((300, 0, 0, 0),)),
    lambda pc, locs, stack: (pc, locs, ((st.ST_OSR_I64, 256, 0, 0),)),
    lambda pc, locs, stack: (pc, locs, ((st.ST_OSR_RANGE_ITER, 1, 300, 255),)),
    lambda pc, locs, stack: (pc, locs, ((st.ST_OSR_RANGE_ITER, 1, 1, -1),)),
    lambda pc, locs, stack: (pc, locs, ((st.ST_OSR_LIST_ITER, 255, 1, 0),)),
    lambda pc, locs, stack: (pc, locs, ((st.ST_OSR_LIST_ITER, 0, 1, 100),)),
])
def test_invalid_resume_maps_are_rejected_at_install(change):
    from _recompyler_adapter import adapter
    spec = compile_mutating(unchanged, st.ST_ARG_I64)
    extra = list(spec[5])
    first, *rest = extra[7]
    extra[7] = (change(*first), *rest)
    with pytest.raises(ValueError, match="osr"):
        adapter.install_stencil(unchanged, *spec[:5], tuple(extra))

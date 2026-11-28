import ctypes
import random

import pytest
from recompyler import _stencil_compile as st


def test_mask_fusion_respects_dataflow_and_jump_targets():
    multiply = [st.ST_IMUL, 0, 8, 16, 0, -1]
    add = [st.ST_IADD, 16, 24, 16, 0, -1]
    mask = [st.ST_IAND, 16, 32, 16, 0, -1]
    ret = [st.ST_RET_I64, 16, 0, 0, 0, -1]
    constants = {32: 255}
    joined = [[st.ST_JMP, 0, 0, 0, 0, 3], multiply, add, mask, ret]
    assert st._fuse_masked_arithmetic(joined, constants) == joined
    body = [[st.ST_JMP, 0, 0, 0, 0, 4], multiply, add, mask, ret]
    assert st._fuse_masked_arithmetic(body, constants) == [
        [st.ST_JMP, 0, 0, 0, 0, 2], [st.ST_IMUL_ADD_MASK, 0, 8, 16, (32 << 32) | 24, -1], ret,
    ]
    # Independent entry at add can still use the shorter add-and-mask rule.
    body = [[st.ST_JMP, 0, 0, 0, 0, 2], multiply, add, mask, ret]
    assert [inst[0] for inst in st._fuse_masked_arithmetic(body, constants)] == [
        st.ST_JMP, st.ST_IMUL, st.ST_IADD_MASK, st.ST_RET_I64,
    ]
    for consumer in ([st.ST_IADD, 16, 16, 16, 0, -1], [st.ST_IADD, 16, 24, 48, 0, -1],
                     [st.ST_ISUB, 24, 16, 16, 0, -1]):
        result = st._fuse_masked_arithmetic([multiply, consumer, mask], constants)
        assert result[0] == multiply


def test_only_proven_masks_and_shift_counts_are_selected():
    functions = [
        lambda x, y: (x * y) & -2, lambda x, y: (x + 2) & y,
        lambda x, y: (x << y) & 255, lambda x: (x << 64) & 255,
        lambda x, y: x * y + 1,
    ]
    for function in functions:
        spec = st.compile_stencil(function, arg_kinds=(st.ST_ARG_I64,) * function.__code__.co_argcount)
        assert spec is not None
        assert all(inst[0] < st.ST_IMUL_ADD_MASK for inst in spec[2])


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                    reason="requires fork native frames")
@pytest.mark.parametrize("function,stencil", [
    (lambda x, y, z: (x * y + z) & 65535, st.ST_IMUL_ADD_MASK),
    (lambda x, y, z: (x * y - z) & 0x5555555555555555, st.ST_IMUL_SUB_MASK),
    (lambda x, y, z: (x + y) & 255, st.ST_IADD_MASK),
    (lambda x, y, z: (x - y) & 0, st.ST_ISUB_MASK),
    (lambda x, y, z: (x * y) & 0x7fffffffffffffff, st.ST_IMUL_MASK),
    (lambda x, y, z: (x << 63) & 123, st.ST_ILSHIFT_MASK),
])
def test_mask_fusion_matches_python_through_overflow(function, stencil):
    from _recompyler_adapter import adapter
    spec = st.compile_stencil(function, arg_kinds=(st.ST_ARG_I64,) * 3)
    assert stencil in [inst[0] for inst in spec[2]]
    rng = random.Random(9061)
    low, high = -(1 << 63), (1 << 63) - 1
    cases = [(high, high, high), (low, -1, low), (high, 1, 2), (low, 1, 2)]
    cases.extend(tuple(rng.randint(low, high) for _ in range(3)) for _ in range(80))
    expected = [function(*args) for args in cases]
    big_args = (1 << 100, high, -4)
    big_result = function(*big_args)
    handle = adapter.install_stencil(function, *spec)
    try:
        before = adapter.runtime_stats()["completions"]
        assert [function(*args) for args in cases] == expected
        assert adapter.runtime_stats()["completions"] - before == len(cases)
        assert function(*big_args) == big_result
    finally:
        handle.close()

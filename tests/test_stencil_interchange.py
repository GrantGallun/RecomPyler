"""Reordering proofs for dense floating-point recurrences."""
from array import array
import ctypes

import pytest

from recompyler import _stencil_compile as st
from recompyler._stencil_interchange import interchange_ranges


def copied(n, alpha, x, y):
    extent = len(x)
    for _ in range(n):
        factor = alpha
        for i in range(extent):
            j = i
            old = y[j]
            weighted = factor * x[j]
            changed = old - weighted
            y[j] = changed + old * 0.5


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                    reason="requires patched CPython")
def test_copied_bounds_and_values_match_python():
    from _recompyler_adapter import adapter

    def evaluate(n, size):
        x = array("d", [-0.0, 0.125, -1.25, 1e-310] * 16)[:size]
        y = array("d", [-0.0, 1.2, -2.5, 1e-310] * 16)
        copied(n, 0.35, x, y)
        return y.tobytes()

    cases = [(0, 32), (15, 32), (16, 16), (22, 21), (31, 64)]
    expected = [evaluate(*case) for case in cases]
    spec = st.compile_stencil(copied, require_loop=True)
    assert spec is not None and spec[3] & st.ST_GUARD_DISJOINT
    handle = adapter.install_stencil(copied, *spec)
    try:
        assert [evaluate(*case) for case in cases] == expected
        assert handle.owner.hits == len(cases)
        with pytest.raises(IndexError):
            y = array("d", [1.] * 16)
            copied(20, 0.5, array("d", [2.] * 32), y)
        assert y == array("d", [0.5] * 16)
    finally:
        handle.close()


ARGS = [(0, st.ST_ARG_I64, 0), (1, st.ST_ARG_F64, 1), (2, st.ST_ARG_F64_SEQ_RW, 2)]


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                    reason="requires patched CPython")
def test_unary_interchange_keeps_recurrence_and_declines_alias():
    from _recompyler_adapter import adapter

    def update(n, x, y):
        for j in range(n):
            for i in range(len(x)):
                y[i] = -abs(y[i]) + abs(x[i])

    def evaluate(alias):
        x = array("d", [-0.0, 0.0, -0.2, 1e-310] * 10)
        y = x if alias else array("d", [0.0, -0.0, 0.3, -1e-310] * 10)
        update(23, x, y)
        return x.tobytes(), y.tobytes()

    expected = [evaluate(alias) for alias in (False, True)]
    spec = st.compile_stencil(update, require_loop=True)
    assert spec and spec[3] & st.ST_GUARD_DISJOINT
    handle = adapter.install_stencil(update, *spec)
    try:
        assert [evaluate(alias) for alias in (False, True)] == expected
        assert handle.owner.hits == 1
    finally:
        handle.close()


CONSTS = [(st.ST_CONST_I64, 4, 0)]


def nest():
    # for step in range(n):
    #     for i in range(len(y)):
    #         old = y[i]
    #         y[i] = old - alpha
    def row(op, a=0, b=0, d=0, end=-1):
        return [op, a * 8, b * 8, d * 8, 0, end]

    return [
        row(st.ST_MOV, 4, d=5), row(st.ST_MOV, 0, d=6),
        row(st.ST_RANGE_NEXT, 5, 6, 7, end=17),
        row(st.ST_MOV, 7, d=8), row(st.ST_MOV, 3, d=9),
        row(st.ST_MOV, 4, d=10), row(st.ST_MOV, 9, d=11),
        row(st.ST_RANGE_NEXT, 10, 11, 12, end=15),
        row(st.ST_MOV, 12, d=13),
        row(st.ST_ARR_LOAD, 2, 13, 14),
        row(st.ST_MOV, 14, d=15),
        row(st.ST_FSUB, 15, 1, 14),
        row(st.ST_ARR_STORE, 2, 13, 14),
        row(st.ST_POLL_BREAKER), row(st.ST_JMP, end=7),
        row(st.ST_POLL_BREAKER), row(st.ST_JMP, end=2),
        row(st.ST_RET_NONE),
    ]


@pytest.mark.parametrize("pc,field,value", [
    (2, 5, 15),             # wrong outer exit
    (14, 5, 6),             # inner jump enters initialization
    (5, 1, 5 * 8),          # inner cursor copied from advancing outer counter
    (4, 1, 8 * 8),          # inner bound depends on outer iteration
    (8, 1, 7 * 8),          # store indexed by outer iteration
    (9, 2, 8 * 8),          # load and store indices disagree
    (10, 3, 1 * 8),         # clobber scalar argument
    (10, 1, 15 * 8),        # read a previous iteration's local
    (11, 0, st.ST_FDIV),    # potentially trapping arithmetic
    (11, 1, 1 * 8),         # output independent of target
    (12, 3, 1 * 8),         # dependent arithmetic discarded
])
def test_unproven_nest_unchanged(pc, field, value):
    body = nest()
    body[pc][field] = value
    original = [row.copy() for row in body]
    assert interchange_ranges(body, ARGS, CONSTS, 100, 16) == 0
    assert body == original


def test_budget_and_slot_limits_are_transactional():
    body = nest()
    last = st.STENCIL_MAX_SLOTS - 2
    assert interchange_ranges(body, ARGS, CONSTS, 100, last) == 2
    assert body[0][0] == st.ST_CONST_I64
    for budget, slot in [(len(body) - 1, last), (len(body), last + 1)]:
        original = nest()
        assert interchange_ranges(original, ARGS, CONSTS, budget, slot) == 0
        assert original == nest()

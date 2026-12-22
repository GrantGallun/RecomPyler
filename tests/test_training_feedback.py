"""Separate speculative first-tier types from the reason to train a function."""
import ctypes
from types import SimpleNamespace

import pytest

from recompyler._run_training import _completed_feedback, _hot_misses


@pytest.mark.parametrize("hits,misses,expected", [
    (0, 0, False), (1, 15, False), (1, 16, True), (16, 16, False),
    (16, 17, True), (80, 16, False),
])
def test_misses_must_be_hot_and_dominate(hits, misses, expected):
    owner = SimpleNamespace(hits=hits, dispatches=hits + misses)
    assert _hot_misses(owner, 16) is expected


def test_monitoring_can_bypass_dispatch_or_see_the_same_miss():
    owner = SimpleNamespace(hits=1, dispatches=1)
    assert _hot_misses(owner, 16, python_starts=16)
    owner.dispatches = 12
    assert not _hot_misses(owner, 16, python_starts=11)


def test_primary_completion_controls_direct_inline_and_subscript_hints():
    owner = SimpleNamespace(hits=30, dispatches=30)
    obs = bytearray(8)
    hints = ((10, 'COMPARE_OP_FLOAT'),)
    inner = ((20, 'BINARY_OP_ADD_FLOAT'),)
    record = (1, owner, obs, hints, {2: inner}, ((30, 0, False), (40, 1, True)))
    # An alternate succeeded. The primary observation is still empty.
    assert _completed_feedback([record], set()) == {}
    obs[0] = 1
    obs[4] = 2
    assert _completed_feedback([record], set()) == {
        1: hints + ((40, 'STORE_SUBSCR_LIST_INT'),), 2: inner,
    }
    assert _completed_feedback([record], {2}) == {1: hints + ((40, 'STORE_SUBSCR_LIST_INT'),)}
    assert _completed_feedback([record], {1}) == {}


def test_nested_hint_cannot_displace_a_completed_direct_entry():
    owner = SimpleNamespace(hits=1)
    direct = ((10, 'BINARY_OP_ADD_INT'),)
    inline = ((10, 'BINARY_OP_ADD_FLOAT'),)
    child = (2, owner, None, direct, {}, ())
    parent = (1, owner, bytearray([1]), (), {2: inline}, ())
    assert _completed_feedback([child, parent], set()) == {2: direct}
    assert _completed_feedback([parent, child], set()) == {2: direct}


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                    reason="requires the native frame fork")
def test_fixed_kernel_reports_success_after_a_miss():
    from _recompyler_adapter import adapter
    from recompyler._tier0_match import match_tier0_with_feedback

    def total(a):
        s = 0
        for i in range(len(a)):
            s += a[i]
        return s

    spec, hints, _ = match_tier0_with_feedback(total)
    handle = adapter.install_tier0(total, *spec)
    try:
        record = (1, handle.owner, None, hints, {}, ())
        assert total([1 << 90]) == 1 << 90
        assert handle.owner.hits == 0
        assert _completed_feedback([record], set()) == {}
        assert total([1, 4, -7]) == -2
        assert handle.owner.hits == 1
        assert _completed_feedback([record], set()) == {1: hints}
        assert total([0.25]) == 0.25
        assert handle.owner.hits == 1
    finally:
        handle.close()

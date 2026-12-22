"""A cached loop entry should have a way to perform a native iteration."""
from types import SimpleNamespace as NS

import pytest

from recompyler.ir import typed


def _nested():
    graph = NS(blocks={}, entry=0)
    def block(pc, names, edges):
        ops = [NS(name=n, offset=pc+i, instruction=NS(opname='JUMP_BACKWARD' if n=='jump' else n))
               for i, n in enumerate(names.split())]
        graph.blocks[pc] = NS(operations=ops, edges=[NS(kind=k, target=t) for k,t in edges])
    block(0, 'resume get_iter', [('jump', 10)])
    block(10, 'for_iter', [('next', 20), ('exhausted', 70)])
    block(20, 'get_iter', [('jump', 30)])
    block(30, 'for_iter', [('next', 40), ('exhausted', 60)])
    block(40, 'compare branch', [('jump', 50)])
    block(50, 'jump', [('jump', 30)])
    block(60, 'jump', [('jump', 10)])
    block(70, 'return', [])
    plan = NS(graph=graph, generic={40}, unsupported=set(), bad_blocks=set(), values={})
    plan.region = typed.Plan.region.__get__(plan)
    return plan


def test_exhaustion_is_only_discounted_for_observed_headers():
    p = _nested()
    for entry in (0, 10):
        assert typed._short_loop_prefix(p, entry, {10: 60, 30: 50}, 1)
        assert not typed._short_loop_prefix(p, entry, {10: 60}, 1)
        assert not typed._short_loop_prefix(p, entry, {99: 109}, 1)
    assert p.region(0) == set(p.graph.blocks)
    p.graph.blocks[30].edges.append(NS(kind='jump', target=50))
    assert not typed._short_loop_prefix(p, 0, {10: 60, 30: 50}, 1)


def test_independent_later_loop_does_not_change_single_loop_policy():
    p = _nested()
    assert typed._short_loop_prefix(p, 10, {10: 60, 30: 50}, 4)
    # The later header is reachable after exhaustion, outside the first
    # loop. Its presence cannot turn the first into a nested loop.
    p.graph.blocks[10].edges[1].target = 30
    p.graph.blocks[20].edges[0].target = 10
    p.graph.blocks[30].edges[1].target = 70
    p.generic.add(20)
    assert not typed._short_loop_prefix(p, 10, {10: 25, 30: 50}, 4)


@pytest.mark.parametrize('kind', [typed.I64, typed.F64])
def test_arithmetic_after_a_python_operation_stays_eligible(kind):
    p = _nested()
    p.graph.blocks[50].operations.insert(0, NS(name='binary', offset=49,
        attributes={'oparg': 0}, results=[NS(id=8)]))
    p.values[8] = kind
    assert not typed._short_loop_prefix(p, 0, {10: 60, 30: 50}, 1)
    p.generic.add(49)
    assert typed._short_loop_prefix(p, 0, {10: 60, 30: 50}, 1)


def test_long_prefix_and_boundary_at_latch():
    p = _nested()
    p.generic = {50}
    ops = p.graph.blocks[0].operations
    assert typed._short_loop_prefix(p, 0, {10: 60, 30: 50}, 1)
    ops.extend([NS(name='load', offset=-1)] * (typed.GENERIC_ENTRY_MIN_OPS - 7))
    assert typed._short_loop_prefix(p, 0, {10: 60, 30: 50}, 1)
    ops.append(NS(name='load', offset=-2))
    assert not typed._short_loop_prefix(p, 0, {10: 60, 30: 50}, 1)


@pytest.mark.parametrize('automatic', [True, False])
def test_retry_rechecks_loop_after_forced_exit(monkeypatch, automatic):
    p = _nested()
    p.generic.clear()
    calls = []
    result = NS(module=NS(globals={'typed_leaf_entry': object()}))
    def emit(root):
        calls.append(root.entry)
        if len(calls) == 1:
            exc = typed.UnsupportedBytecode('typed tier: forced exit')
            exc.pc = 40
            raise exc
        return result
    monkeypatch.setattr(typed._Root, 'emit', emit)
    def screen(plan, entry, event):
        return typed._short_loop_prefix(plan, entry, {10: 60, 30: 50}, event)
    actual = typed._emit_with_feedback(p, 10, 4, trained=automatic,
                                       short_prefix=screen if automatic else None)
    assert p.unsupported == {40}
    if automatic:
        assert actual is None and calls == [10]
    else:
        assert actual is result and calls == [10, 10]

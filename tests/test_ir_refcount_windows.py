"""Count windows require all-alias safety and retain every observer boundary."""
from dataclasses import replace
from itertools import product
import pytest
from recompyler.ir.refcount_windows import (
    CountSummary, RefcountEffect, plan_refcount_windows, prove_count_window,
)
from recompyler.ir.proof_checks import graph_digest
from recompyler.ir.types import PYOBJECT
from test_ir_memory_proofs import linear


def window_graph(sequence):
    names = ['seed', 'seed'] + ['count' if item is not None else 'observer' for item in sequence]
    graph, _, operations = linear(names, {})
    # Each event is an existing borrowed object word, not an inferred SSA alias.
    first, second = operations[0].results[0], operations[1].results[0]
    first, second = replace(first, type=PYOBJECT), replace(second, type=PYOBJECT)
    mapping = {first.id: first, second.id: second}
    operations[:] = [replace(op, arguments=tuple(mapping.get(v.id, v) for v in op.arguments)) for op in operations]
    operations[0] = replace(operations[0], results=(first,))
    operations[1] = replace(operations[1], results=(second,))
    effects = {(0, 0): RefcountEffect('inert'), (0, 1): RefcountEffect('inert')}
    for index, item in enumerate(sequence, 2):
        if item is None:continue
        number, delta = item
        value = (first, second)[number]
        operations[index] = replace(operations[index], arguments=(value,), results=())
        effects[0, index] = RefcountEffect('counted', ((value.id, delta),))
    # linear() returns references to the original operations list, replace them.
    operations[-1] = replace(operations[-1], arguments=(first,))
    graph.blocks[0].operations[:] = operations
    return graph, effects


def test_summary_composition_matches_independent_source_prefixes():
    for events in product((-1, 1), repeat=7):
        summary = CountSummary()
        prefixes = [0]
        for delta in events:
            summary = summary.then(CountSummary.step(delta))
            prefixes.append(prefixes[-1] + delta)
        assert (summary.net, summary.low, summary.high) == (
            prefixes[-1], min(prefixes), max(prefixes))


def test_alias_envelope_covers_original_and_any_grouped_flush_order():
    graph, effects = window_graph([(0, -1), (1, -1), (0, 1), (1, 1)])
    window, = plan_refcount_windows(graph, effects)
    assert (window.low, window.high) == (-2, 0)
    proof = prove_count_window(window, immortal_at=16)
    assert proof is not None and proof.count_low == 3 and proof.count_high == 15
    # If SSA values alias, count 2 would free at the second decref, although
    # each SSA's separate -1/+1 summary would appear safe. Never admit it.
    assert not proof.count_low <= 2 <= proof.count_high
    assert window.graph_digest == graph_digest(graph)


def test_no_immortalization_or_zero_is_permitted_inside_window():
    graph, effects = window_graph([(0, 1), (0, -1), (1, -1), (1, 1)])
    window, = plan_refcount_windows(graph, effects)
    proof = prove_count_window(window, immortal_at=8)
    assert proof.count_low == 2 and proof.count_high == 6
    for aliases in (False, True):
        for count in range(proof.count_low, proof.count_high + 1):
            actual = [count, count]
            for value, delta in [(0, 1), (0, -1), (1, -1), (1, 1)]:
                key = 0 if aliases else value
                actual[key] += delta
                assert 0 < actual[key] < 8


def test_unknown_operation_flushes_before_its_original_pc():
    graph, effects = window_graph([(0, 1), None, (0, -1)])
    windows = plan_refcount_windows(graph, effects)
    assert len(windows) == 2
    assert windows[0].end_before == (0, 3)
    assert windows[1].end_before == (0, 5)
    assert windows[0].summaries[0][1].net == 1
    assert windows[1].summaries[0][1].net == -1


def test_no_feasible_safe_count_refuses_certificate():
    graph, effects = window_graph([(0, -1)] * 8)
    window, = plan_refcount_windows(graph, effects)
    assert prove_count_window(window, immortal_at=8) is None


def test_invalid_effects_cannot_hide_counted_word_or_throwing_operation():
    graph, effects = window_graph([(0, 1)])
    for bad in (RefcountEffect('counted', ((9999, 1),)),
                RefcountEffect('counted', ((0, 2),)),
                RefcountEffect('inert', ((0, 1),)), RefcountEffect('invented')):
        with pytest.raises(ValueError):plan_refcount_windows(graph, effects | {(0, 2): bad})


def test_stale_graph_or_window_cannot_be_used_as_a_bound_certificate():
    graph, effects = window_graph([(0, 1), (0, -1)])
    window, = plan_refcount_windows(graph, effects)
    proof = prove_count_window(window, immortal_at=16)
    assert proof.window_digest == window.digest and len(proof.digest) == 64
    changed = replace(window, low=1)
    assert prove_count_window(changed, immortal_at=16) is None


def test_new_object_word_cuts_window_before_its_definition():
    graph, effects = window_graph([(0, 1), None, (0, -1)])
    operations = graph.blocks[0].operations
    made = replace(operations[3].results[0], type=PYOBJECT)
    operations[3] = replace(operations[3], results=(made,))
    operations[4] = replace(operations[4], arguments=(made,))
    effects[0, 3] = RefcountEffect('inert')
    effects[0, 4] = RefcountEffect('counted', ((made.id, -1),))
    windows = plan_refcount_windows(graph, effects)
    assert len(windows) == 2
    assert windows[0].end_before == (0, 3)
    assert windows[1].events[0][2] == made.id


def test_even_inert_terminator_flushes_before_control_leaves_block():
    graph, effects = window_graph([(0, 1)])
    effects[0, 3] = RefcountEffect('inert')
    window, = plan_refcount_windows(graph, effects)
    assert window.end_before == (0, 3)


def test_exhaustion_retains_all_canonical_actions():
    graph, effects = window_graph([(0, 1), (0, -1)])
    plan = plan_refcount_windows(graph, effects, work_limit=1)
    assert plan.limited and not plan.windows and plan.work <= 1


def test_capacity_flush_and_budget_never_publish_partial_windows():
    graph, effects = window_graph([(0, 1), (1, 1), (0, -1)])
    plan = plan_refcount_windows(graph, effects, max_words=1)
    assert len(plan) == 3
    assert all(len(window.summaries) == 1 for window in plan)
    for limit in range(1, plan.work):
        limited = plan_refcount_windows(graph, effects, max_words=1, work_limit=limit)
        assert limited.limited and not limited.windows


def test_unknown_solver_result_declines_the_window(monkeypatch):
    import z3
    import recompyler.ir.refcount_windows as windows
    class Unknown:
        def set(self, **kwargs):pass
        def add(self, *args):pass
        def check(self):return z3.unknown
    graph, effects = window_graph([(0, 1), (0, -1)])
    window, = plan_refcount_windows(graph, effects)
    monkeypatch.setattr(z3, 'Solver', Unknown)
    windows._prove_envelope.cache_clear()
    assert prove_count_window(window, immortal_at=31, timeout_ms=2) is None
    windows._prove_envelope.cache_clear()


@pytest.mark.parametrize('name,delta', [('min', -1), ('max', 1)])
def test_rebound_builtin_cannot_shrink_count_guard_envelope(name, delta):
    import builtins
    graph, effects = window_graph([(0, delta)])
    original = getattr(builtins, name)
    try:
        setattr(builtins, name, lambda *args, **kwargs: 0)
        summary = CountSummary.step(delta)
        window, = plan_refcount_windows(graph, effects)
        proof = prove_count_window(window, immortal_at=16)
    finally:
        setattr(builtins, name, original)
    assert proof is not None
    assert (proof.count_low, proof.count_high) == ((2, 15) if delta == -1 else (1, 14))
    assert (summary.low, summary.high) == ((-1, 0) if delta == -1 else (0, 1))

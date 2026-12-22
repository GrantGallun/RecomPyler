"""A local assignment before a Python call may have to be published."""
import random

import pytest

from recompyler.ir import typed
from test_ir_entry_paths import _plan, _short


@pytest.mark.parametrize('op', ['frame.store', 'frame.store_store'])
def test_prefix_writes_are_not_saved_work(op, monkeypatch):
    pad = 'binary ' * (typed.GENERIC_ENTRY_MIN_OPS - 3)
    plan = _plan([(pad + op + ' call return', [])])
    assert _short(plan)
    assert not _short(_plan([(pad + 'call ' + op + ' return', [])]))
    assert not _short(_plan([(pad + 'frame.store_load call return', [])]))
    assert not _short(_plan([(pad + op + ' binary call return', [])]))

    marker = object()
    monkeypatch.setattr(typed, '_emit_with_feedback', lambda *a, **kw: marker)
    selected = {(1, None)}
    compile_entries = typed._compile_ordinary_entries
    assert compile_entries(plan, marker, selected, False) == []
    assert compile_entries(plan, None, selected, False) == [(1, None, marker)]
    assert compile_entries(plan, marker, None, False) == [(1, None, marker)]


def test_join_keeps_both_costs_until_first_call():
    # The shorter arm already called Python. Stores in the shared tail
    # count for that arm, but not for the longer, still call-free arm.
    def graph(n, tail='call_kw return'):
        return _plan([
            ('branch', [1, 2]),
            ('binary ' * (typed.GENERIC_ENTRY_MIN_OPS - 4), [3]),
            ('call_ex', [3]),
            ('frame.store ' * n + tail, []),
        ])
    assert _short(graph(typed.GENERIC_ENTRY_MIN_OPS - 5))
    assert not _short(graph(typed.GENERIC_ENTRY_MIN_OPS - 4))
    assert not _short(graph(1, 'return'))


def test_prefix_cost_matches_exhaustive_paths():
    rng = random.Random(81)
    limit = typed.GENERIC_ENTRY_MIN_OPS
    seen = set()
    for _ in range(300):
        rows = []
        n = rng.randrange(1, 10)
        for pc in range(n):
            targets = [pc + 1] if pc + 1 < n else []
            if pc + 2 < n and rng.randrange(2):
                targets.append(rng.randrange(pc + 2, n))
            ops = rng.choices(['frame.store', 'frame.store_store', 'frame.store_load',
                               'binary', 'nop', 'load'], k=rng.randrange(19))
            if rng.randrange(3) == 0:
                ops.insert(rng.randrange(len(ops) + 1), 'call')
            ops.append('branch' if targets else 'return')
            rows.append((' '.join(ops), targets))

        def paths(pc):
            names, targets = rows[pc]
            here = [op for op in names.split() if op != 'nop']
            if not targets:
                yield here
            for target in targets:
                for tail in paths(target):
                    yield here + tail

        def short(path):
            if 'call' not in path:
                return False
            prefix = path[:path.index('call')]
            return len(path) - prefix.count('frame.store') - prefix.count('frame.store_store') < limit

        expected = all(short(path) for path in paths(0))
        seen.add(expected)
        assert _short(_plan(rows)) == expected
    assert seen == {False, True}

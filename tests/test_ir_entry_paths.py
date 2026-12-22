"""Path costs for trained function entries with Python calls."""
import random
from types import SimpleNamespace as NS

import pytest

from recompyler.ir import typed


def _plan(rows):
    blocks = {}
    generic = set()
    for pc, (names, targets) in enumerate(rows):
        ops = [NS(name=name, offset=(pc, i)) for i, name in enumerate(names.split())]
        generic.update(op.offset for op in ops if op.name.startswith('call'))
        blocks[pc] = NS(operations=ops, edges=[NS(kind='jump', target=t) for t in targets])
    plan = NS(graph=NS(entry=0, blocks=blocks, exceptions=()), unsupported=set(),
              generic=generic, region=lambda pc: set(blocks), code=NS(co_name='example'))
    plan._generic_call = lambda op: typed.Plan._generic_call(plan, op)
    return plan


def _short(plan):
    return typed._short_call_paths(plan, plan.region(0))


def _arms(extra='', other='call_ex'):
    # The longer arm, including the common tail, is one below the floor.
    return _plan([
        ('resume nop branch', [1, 2]),
        ('load ' * (typed.GENERIC_ENTRY_MIN_OPS - 5) + 'call_kw ' + extra, [3]),
        ('load load ' + other, [3]),
        ('nop store return', []),
    ])


def test_shared_tail_and_mandatory_call_are_independent():
    assert _short(_arms())
    assert not _short(_arms(extra='load'))
    assert not _short(_arms(other='load'))
    plan = _arms()
    plan.generic.remove((2, 2))
    assert not _short(plan)
    assert _short(_plan([('branch', [1, 2]), ('load', [3]), ('store', [3]),
                         ('call return', [])]))


@pytest.mark.parametrize('reason', ['backedge', 'resume', 'exception', 'handler',
                                    'outside', 'unsupported', 'exit', 'empty'])
def test_uncertain_paths_keep_existing_decision(reason):
    plan = _arms()
    blocks = plan.graph.blocks
    edge = blocks[1].edges[0]
    if reason == 'backedge':
        edge.target = 0
    elif reason in ('resume', 'exception'):
        edge.kind = reason
    elif reason == 'handler':
        plan.graph.exceptions = (object(),)
    elif reason == 'outside':
        edge.target = 4
    elif reason == 'unsupported':
        plan.unsupported.add((2, 0))
    elif reason == 'exit':
        blocks[3].operations[-1].name = 'raise'
    else:
        blocks[3].operations.clear()
    assert not _short(plan)


def test_only_automatic_cached_starts_are_filtered(monkeypatch):
    marker = object()
    monkeypatch.setattr(typed, '_emit_with_feedback', lambda *a, **kw: marker)
    selected = {(1, None)}
    def compile_start(plan, cache=marker, wanted=selected):
        return typed._compile_ordinary_entries(plan, cache, wanted, False)
    assert compile_start(_arms()) == []
    for entries in (compile_start(_arms(), wanted=None), compile_start(_arms(), cache=None),
                    compile_start(_arms(extra='load')), compile_start(_arms(other='load'))):
        assert entries == [(1, None, marker)]


def test_forward_graphs_match_exhaustive_paths():
    rng = random.Random(43)
    results = set()
    for _ in range(250):
        rows = []
        n = rng.randrange(2, 10)
        for i in range(n):
            targets = [i + 1] if i + 1 < n else []
            if i + 2 < n and rng.randrange(2):
                targets.append(rng.randrange(i + 2, n))
            ops = 'load ' * rng.randrange(12) + rng.choice(['call ', 'nop ', ''])
            rows.append((ops + ('branch' if targets else 'return'), targets))
        def paths(pc):
            names, targets = rows[pc]
            here = [op for op in names.split() if op != 'nop']
            if not targets:
                yield here
            for target in targets:
                for suffix in paths(target):
                    yield here + suffix
        expected = all('call' in path and len(path) < typed.GENERIC_ENTRY_MIN_OPS
                       for path in paths(0))
        results.add(expected)
        assert _short(_plan(rows)) == expected
    assert results == {False, True}

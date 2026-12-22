"""Verified IR has a shorter lifetime than any persistent object cache."""
from collections import Counter
import sys
from types import FunctionType, ModuleType

import pytest

from recompyler.ir import typed, typed_cache


def identity(value):
    return value


def test_graph_reuse_keeps_solve_state_and_feedback_private():
    graphs = {}
    key = id(identity.__code__)
    old = typed.Plan(identity, _graphs=graphs, feedback={key: {}})
    before = repr(old.graph.blocks)
    old.unsupported.add(1000)
    old.generic.add(1001)
    old.feedback[1002] = 'WIDE_INT'
    new = typed.Plan(identity, _graphs=graphs, feedback={key: {}})
    assert new.graph is old.graph
    assert repr(new.graph.blocks) == before
    assert 1000 not in new.unsupported and 1001 not in new.generic
    assert 1002 not in new.feedback
    assert new.values is not old.values
    assert typed.Plan(identity).graph is not new.graph


def test_function_and_code_identity_both_matter():
    graphs = {}
    code = identity.__code__
    first = FunctionType(code, {})
    second = FunctionType(code, {})
    a = typed.Plan(first, _graphs=graphs)
    b = typed.Plan(second, _graphs=graphs)
    assert a.graph.function is first and b.graph.function is second
    first.__code__ = code.replace()
    assert first.__code__ == code and first.__code__ is not code
    changed = typed.Plan(first, _graphs=graphs)
    assert changed.graph is not a.graph
    assert changed.graph.code is first.__code__
    assert typed.Plan(second, _graphs=graphs).graph is b.graph


def test_explicit_nested_graph_cannot_replace_the_owner():
    graphs = {}
    nested = typed.build_code(identity.__code__)
    plan = typed.Plan(identity, nested, _graphs=graphs)
    assert plan.graph is nested and nested.function is None
    owner = typed.Plan(identity, _graphs=graphs)
    assert owner.graph.function is identity
    assert typed.Plan(identity, nested, _graphs=graphs).graph is nested
    assert typed.Plan(identity, _graphs=graphs).graph is owner.graph


def test_build_failure_does_not_publish_partial_graph(monkeypatch):
    graphs = {}
    real = typed.build
    with monkeypatch.context() as patch:
        def fail(fn):
            raise typed.UnsupportedBytecode('no graph')
        patch.setattr(typed, 'build', fail)
        with pytest.raises(typed.UnsupportedBytecode, match='no graph'):
            typed.Plan(identity, _graphs=graphs)
        assert not graphs
    assert typed.build is real
    assert typed.Plan(identity, _graphs=graphs).graph is graphs[identity]


@pytest.mark.skipif(not typed._on_fork(), reason='requires fork object publication')
def test_shared_callee_built_once_per_publication(tmp_path, monkeypatch):
    module = ModuleType('reuse_arithmetic')
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec("""
def adjust(x):
    return (x + 1) * 2
def pair(x):
    return adjust(x) + adjust(x + 1)
def triple(x):
    return adjust(x) * 3
""", vars(module))
    with typed_cache.TrainingRun() as training:
        for i in range(100):
            module.pair(i)
            module.triple(i)
    real_build = typed.build
    real_solve = typed.Plan.solve
    built = Counter()
    solved = Counter()

    def build(fn):
        built[fn] += 1
        return real_build(fn)

    def solve(plan):
        solved[plan.function] += 1
        return real_solve(plan)

    monkeypatch.setattr(typed, 'build', build)
    monkeypatch.setattr(typed.Plan, 'solve', solve)
    for i in (1, 2):
        folder = tmp_path / str(i)
        folder.mkdir()
        assert training.publish([module.__name__], folder)['published']
        assert built == Counter({module.adjust: i, module.pair: i, module.triple: i})
        assert solved[module.adjust] > built[module.adjust]

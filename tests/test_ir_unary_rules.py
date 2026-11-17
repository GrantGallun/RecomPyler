"""Ruleopt unary expressions and raw CSE preserve checked-word semantics."""
from dataclasses import replace
import operator

import pytest

from recompyler.ir.memory_proofs import MemoryEffect, plan_memory
from recompyler.ir.raw_passes import optimize_raw_memory
from recompyler.ir.ruleparse import parse_proved_rules
from recompyler.ir.ruleproof import Rule, ProofFailure, prove
from test_ir_memory_proofs import linear
from test_ir_raw_passes import OPS, execute


@pytest.mark.parametrize('width', [2, 4, 8, 64])
def test_unary_rules_include_every_intermediate_overflow(width):
    assert prove(Rule('invert_twice', '~(~x)', 'x'), width=width)
    assert prove(Rule('negative_sub', '-x', '0 - x'), width=width)
    assert prove(Rule('invert_xor', '~x', 'x ^ -1'), width=width)
    with pytest.raises(ProofFailure, match='counterexample'):
        prove(Rule('negative_twice', '-(-x)', 'x'), width=width)
    minimum = -(1 << (width-1))
    assert prove(Rule('guarded_negative_twice', '-(-x)', 'x',
                      'x != '+str(minimum)), width=width)


def test_ruleopt_unary_spelling_and_arity_are_checked():
    rules = parse_proved_rules('invert: int_invert(int_invert(x))\n => x\n'
                               'neg: int_neg(x)\n => int_sub(0, x)')
    assert len(rules) == 2 and all(rule.digest for rule in rules)
    for expression in ('int_neg()', 'int_neg(x, x)', 'int_invert(x, y)',
                       'int_neg(value=x)', 'int_abs(x)'):
        with pytest.raises(ProofFailure):parse_proved_rules('bad: '+expression+'\n => x')


def unary_case(name):
    graph, _, ops = linear(['seed', 'unary', 'unary'], {})
    effect = MemoryEffect('pure', operator=name, inert=True, may_raise=False)
    effects = {op.offset: MemoryEffect('neutral', inert=True, may_raise=False) for op in ops}
    effects.update({op.offset: effect for op in ops[1:3]})
    return graph, effects, ops


@pytest.mark.parametrize('name', ['neg', 'invert'])
def test_unary_cse_has_solver_proof_and_substitutes_result(name, monkeypatch):
    monkeypatch.setitem(OPS, name, getattr(operator, name))
    graph, effects, ops = unary_case(name)
    plan = plan_memory(graph, effects)
    assert plan.replacements[ops[2].offset] == ops[1].results[0]
    assert len(plan.rule_digests) == 1
    transformed = optimize_raw_memory(graph, effects)
    assert transformed.blocks[0].operations[2].name == 'nop'
    assert transformed.blocks[0].operations[-1].arguments == ops[1].results
    for value in (-(1 << 63)+1, -7, -1, 0, 1, 7, (1 << 63)-1):
        assert execute(transformed, effects, {0: value}) == execute(graph, effects, {0: value})
    assert graph.blocks[0].operations[2].name == 'unary'


@pytest.mark.parametrize('name', ['neg', 'invert'])
def test_unary_cse_keeps_observing_raising_and_unknown_operations(name):
    graph, effects, ops = unary_case(name)
    for change in (dict(inert=False), dict(may_raise=True), dict(operator='abs')):
        altered = dict(effects)
        altered[ops[2].offset] = replace(effects[ops[2].offset], **change)
        assert optimize_raw_memory(graph, altered) is graph


def test_unary_cse_rejects_boxed_operands_and_wrong_arity():
    from recompyler.ir.types import PYOBJECT
    for arity in (0, 2, 3):
        graph, effects, ops = unary_case('invert')
        graph.blocks[0].operations[2] = replace(ops[2], arguments=ops[2].arguments*arity)
        assert optimize_raw_memory(graph, effects) is graph
    graph, effects, ops = unary_case('neg')
    values = {v.id: replace(v, type=PYOBJECT) for op in ops for v in (*op.arguments, *op.results)}
    graph.blocks[0].operations = [replace(op, arguments=tuple(values[v.id] for v in op.arguments),
        results=tuple(values[v.id] for v in op.results)) for op in ops]
    assert optimize_raw_memory(graph, effects) is graph


def test_unary_cse_refuses_missing_solver_without_mutating_graph(monkeypatch):
    import recompyler.ir.memory_proofs as memory
    graph, effects, _ = unary_case('neg')
    def unavailable(*args, **kwargs):raise ProofFailure('solver unavailable')
    monkeypatch.setattr(memory, 'prove', unavailable)
    with pytest.raises(ProofFailure, match='solver unavailable'):
        optimize_raw_memory(graph, effects)
    assert graph.blocks[0].operations[2].name == 'unary'


@pytest.mark.parametrize('width', [2, 4, 8, 64])
def test_unary_solver_translation_matches_python_values_and_definedness(width):
    import z3
    from recompyler.ir.ruleproof import _Translator
    minimum, maximum = -(1 << (width-1)), (1 << (width-1))-1
    inputs = range(minimum, maximum+1) if width <= 8 else (
        minimum, minimum+1, -257, -1, 0, 1, 256, maximum)
    for text, operation in [('-x', operator.neg), ('~x', operator.invert),
                            ('-(-x)', lambda x: -(-x)), ('~(~x)', lambda x: ~(~x))]:
        translator = _Translator(z3, width)
        result, defined = translator.integer(translator.parse(text))
        for value in inputs:
            assignments = [(translator.variables['x'], z3.BitVecVal(value, width))]
            actual_defined = z3.is_true(z3.simplify(z3.substitute(defined, *assignments)))
            expected_defined = text not in ('-x', '-(-x)') or value != minimum
            assert actual_defined == expected_defined, (text, width, value)
            if actual_defined:
                actual = z3.simplify(z3.substitute(result, *assignments)).as_signed_long()
                assert actual == operation(value)

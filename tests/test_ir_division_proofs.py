"""Python floor/remainder differ from signed machine truncating division."""
from dataclasses import replace
from itertools import product
import operator
import pytest
from recompyler.ir.intbounds import IntBound, KnownBits
from recompyler.ir.ruleproof import Rule, ProofFailure, prove
from recompyler.ir.builder import build
from recompyler.ir.int_analysis import analyze_intbounds
from recompyler.ir.memory_proofs import MemoryEffect
from recompyler.ir.raw_passes import optimize_raw_words
from test_ir_raw_passes import word_case, execute


def members(bound):
    return [n for n in range(-4, 4) if bound.contains(n)]


def test_small_word_floor_and_remainder_ranges_match_python_exhaustively():
    bounds = [IntBound(a, b, width=3) for a in range(-4, 4) for b in range(a, 4)]
    for left, right in product(bounds, repeat=2):
        for name, operation in [('floordiv', operator.floordiv), ('mod', operator.mod)]:
            outputs = [operation(a, b) for a, b in product(members(left), members(right)) if b]
            safe = bool(outputs) and not right.contains(0) and all(-4 <= n <= 3 for n in outputs)
            assert left.cannot_overflow(name, right) == safe
            result = left.transfer(name, right)
            assert all(result.contains(n) for n in outputs if -4 <= n <= 3)


def test_minimum_divided_by_minus_one_is_not_a_word_but_remainder_is_zero():
    left, right = IntBound.constant(-(1 << 63)), IntBound.constant(-1)
    assert not left.cannot_overflow('floordiv', right)
    assert left.cannot_overflow('mod', right)
    assert left.transfer('mod', right) == IntBound.constant(0)
    assert not left.cannot_overflow('floordiv', IntBound.constant(0))
    assert not left.cannot_overflow('mod', IntBound.constant(0))


@pytest.mark.parametrize('left,right', [(-7, 3), (7, -3), (-7, -3), (7, 3)])
def test_rule_solver_uses_python_floor_semantics(left, right):
    assert prove(Rule('constant_floor', f'({left}) // ({right})', str(left // right)), width=8)
    assert prove(Rule('constant_mod', f'({left}) % ({right})', str(left % right)), width=8)


def test_rule_definedness_includes_zero_division_and_word_overflow():
    with pytest.raises(ProofFailure):
        prove(Rule('bad_zero', 'x // 0', '0'), width=8)
    with pytest.raises(ProofFailure):
        prove(Rule('bad_overflow', '(-128) // (-1)', '(-128)'), width=8)
    assert prove(Rule('minimum_remainder', '(-128) % (-1)', '0'), width=8)


def test_cfg_floor_and_remainder_keep_word_result_facts():
    def target(flag):
        return ((-7 if flag is None else 7) // 3,
                (-7 if flag is None else 7) % -3)
    graph = build(target)
    facts = analyze_intbounds(graph)
    for block in graph.blocks.values():
        for op in block.operations:
            if op.name == 'binary' and op.attributes.get('oparg') in (2, 6):
                assert facts.at[op.offset].no_overflow
                assert facts.at[op.offset].results[0] is not None


@pytest.mark.parametrize('name', ['floordiv', 'mod'])
def test_raw_rules_are_proved_before_rewriting(name, monkeypatch):
    from test_ir_raw_passes import OPS
    monkeypatch.setitem(OPS, name, getattr(operator, name))
    graph, effects, operations = word_case('mul', 1, False)
    effect = effects[operations[2].offset]
    effects[operations[2].offset] = replace(effect, operator=name)
    transformed = optimize_raw_words(graph, effects)
    assert transformed.blocks[0].operations[2].name == ('nop' if name == 'floordiv' else 'constant')
    for value in (-(1 << 63), -7, 0, 7, (1 << 63)-1):
        assert execute(graph, effects, {0: value}) == execute(transformed, effects, {0: value})


def test_known_bits_excluding_zero_do_not_hide_near_zero_divisors():
    divisor=IntBound(-3,3,KnownBits(1,6,3),3)
    left=IntBound.constant(3,3)
    assert not divisor.contains(0) and left.cannot_overflow('floordiv',divisor)
    result=left.transfer('floordiv',divisor)
    assert result.contains(-3) and result.contains(3)


def test_rules_with_no_defined_source_execution_are_refused():
    with pytest.raises(ProofFailure,match='vacuous'):
        prove(Rule('never_defined','x // 0','x % 0'),width=8)


@pytest.mark.parametrize('name', ['floordiv', 'mod'])
def test_raw_division_cse_requires_the_same_verified_effect_contract(name, monkeypatch):
    from test_ir_raw_passes import OPS
    from test_ir_memory_proofs import linear
    from recompyler.ir.raw_passes import optimize_raw_memory
    monkeypatch.setitem(OPS, name, getattr(operator, name))
    graph, _, operations = linear(['seed', 'constant', 'binary', 'binary'], {})
    operations[1] = replace(operations[1], arguments=(), attributes={'argval': 3})
    args = (operations[0].results[0], operations[1].results[0])
    operations[2] = replace(operations[2], arguments=args)
    operations[3] = replace(operations[3], arguments=args)
    effects = {op.offset: MemoryEffect('neutral', inert=True, may_raise=False) for op in operations}
    for op in operations[2:4]:effects[op.offset] = MemoryEffect('pure', operator=name, inert=True, may_raise=False)
    transformed = optimize_raw_memory(graph, effects)
    assert transformed.blocks[0].operations[3].name == 'nop'
    for value in (-(1 << 63), -7, 0, 7, (1 << 63)-1):
        assert execute(graph, effects, {0: value}) == execute(transformed, effects, {0: value})

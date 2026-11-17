"""Checked raw shifts preserve signed values, counts and overflow exits."""
from dataclasses import replace
import operator
import pytest
from recompyler.ir.ruleproof import Rule, ProofFailure, prove
from recompyler.ir.ruleparse import parse_proved_rules
from recompyler.ir.raw_passes import optimize_raw_memory, optimize_raw_words
from recompyler.ir.memory_proofs import MemoryEffect
from test_ir_memory_proofs import linear
from test_ir_raw_passes import OPS, execute, word_case


@pytest.mark.parametrize('width', [4, 8, 64])
@pytest.mark.parametrize('symbol', ['<<', '>>'])
def test_shift_zero_rule_proves_value_and_definedness(width, symbol):
    assert prove(Rule('shift_zero', 'x ' + symbol + ' 0', 'x'), width=width)


def test_ruleopt_shift_spelling_uses_checked_signed_semantics():
    rules = parse_proved_rules('left: int_lshift(x, 0)\n => x\n'
                              'right: int_rshift(x, 0)\n => x')
    assert len(rules) == 2 and all(rule.digest for rule in rules)


def test_shifts_cannot_erase_count_errors_overflow_or_negative_rounding():
    for left, right in [('x << -1', 'x'), ('x >> -1', 'x'),
                        ('x << 8', 'x'), ('x >> 8', 'x'),
                        ('(x << 1) >> 1', 'x'), ('-3 >> 1', '-1')]:
        with pytest.raises(ProofFailure):
            prove(Rule('bad_shift', left, right), width=8)
    assert prove(Rule('negative_floor', '-3 >> 1', '-2'), width=8)


@pytest.mark.parametrize('name', ['lshift', 'rshift'])
def test_raw_zero_shift_is_proved_and_rewritten(name, monkeypatch):
    monkeypatch.setitem(OPS, name, getattr(operator, name))
    graph, effects, ops = word_case(name, 0)
    transformed = optimize_raw_words(graph, effects)
    changed = transformed.blocks[0].operations[2]
    assert changed.name == 'nop'
    assert len(changed.attributes['rule_proof']) == 64
    for value in (-(1 << 63), -7, -1, 0, 1, 7, (1 << 63)-1):
        assert execute(transformed, effects, {0: value}) == execute(graph, effects, {0: value})
    assert graph.blocks[0].operations[2].name == 'binary'


@pytest.mark.parametrize('name', ['lshift', 'rshift'])
@pytest.mark.parametrize('count', [-1, 1, 63, 64])
def test_nonzero_shift_keeps_original_operation_and_guard(name, count):
    graph, effects, _ = word_case(name, count)
    assert optimize_raw_words(graph, effects) is graph


@pytest.mark.parametrize('name', ['lshift', 'rshift'])
def test_shift_cse_requires_verified_inert_nonraising_effects(name, monkeypatch):
    monkeypatch.setitem(OPS, name, getattr(operator, name))
    graph, _, ops = linear(['seed', 'constant', 'binary', 'binary'], {})
    ops[1] = replace(ops[1], arguments=(), attributes={'argval': 1})
    args = (ops[0].results[0], ops[1].results[0])
    ops[2] = replace(ops[2], arguments=args)
    ops[3] = replace(ops[3], arguments=args)
    effects = {op.offset: MemoryEffect('neutral', inert=True, may_raise=False) for op in ops}
    for op in ops[2:4]:
        effects[op.offset] = MemoryEffect('pure', operator=name, inert=True, may_raise=False)
    transformed = optimize_raw_memory(graph, effects)
    assert transformed.blocks[0].operations[3].name == 'nop'
    for value in (-17, -1, 0, 1, 17):
        assert execute(transformed, effects, {0: value}) == execute(graph, effects, {0: value})
    effects[ops[3].offset] = replace(effects[ops[3].offset], may_raise=True)
    assert optimize_raw_memory(graph, effects) is graph


@pytest.mark.parametrize('width', [2, 4, 8, 64])
def test_solver_shift_model_matches_mathematical_python_at_word_boundaries(width):
    import z3
    from recompyler.ir.ruleproof import _Translator
    minimum, maximum = -(1 << (width-1)), (1 << (width-1))-1
    inputs = range(minimum, maximum+1) if width <= 8 else (
        minimum, minimum+1, -(1 << 62), -7, -1, 0, 1, 7, (1 << 62), maximum)
    counts = sorted({minimum, -1, 0, 1, width-1, width, width+1, maximum})
    counts = [n for n in counts if minimum <= n <= maximum]
    for symbol, operation in [('<<', operator.lshift), ('>>', operator.rshift)]:
        translator = _Translator(z3, width)
        result, defined = translator.integer(translator.parse('x ' + symbol + ' n'))
        for value in inputs:
            for count in counts:
                assignments = [(translator.variables['x'], z3.BitVecVal(value, width)),
                               (translator.variables['n'], z3.BitVecVal(count, width))]
                actual_defined = z3.is_true(z3.simplify(z3.substitute(defined, *assignments)))
                expected_defined = 0 <= count < width
                expected = operation(value, count) if expected_defined else None
                expected_defined &= expected is not None and minimum <= expected <= maximum
                assert actual_defined == expected_defined, (symbol, width, value, count)
                if actual_defined:
                    actual = z3.simplify(z3.substitute(result, *assignments)).as_signed_long()
                    assert actual == expected


@pytest.mark.parametrize('name', ['lshift', 'rshift'])
def test_shift_rules_keep_boxed_and_observing_operations(name):
    from recompyler.ir.types import PYOBJECT
    graph, effects, ops = word_case(name, 0)
    effects[ops[2].offset] = replace(effects[ops[2].offset], inert=False)
    assert optimize_raw_words(graph, effects) is graph
    effects[ops[2].offset] = replace(effects[ops[2].offset], inert=True, may_raise=True)
    assert optimize_raw_words(graph, effects) is graph
    effects[ops[2].offset] = replace(effects[ops[2].offset], may_raise=False)
    boxed = {v.id: replace(v, type=PYOBJECT) for op in ops for v in (*op.arguments, *op.results)}
    graph.blocks[0].operations = [replace(op, arguments=tuple(boxed[v.id] for v in op.arguments),
        results=tuple(boxed[v.id] for v in op.results)) for op in ops]
    assert optimize_raw_words(graph, effects) is graph


def test_shift_zero_never_rewrites_zero_operand_with_unknown_count():
    graph, effects, ops = word_case('lshift', 0)
    graph.blocks[0].operations[2] = replace(ops[2], arguments=tuple(reversed(ops[2].arguments)))
    assert optimize_raw_words(graph, effects) is graph

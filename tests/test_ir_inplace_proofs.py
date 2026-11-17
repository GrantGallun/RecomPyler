"""Augmented exact-int facts share the existing checked mathematical domains."""
from dataclasses import replace
import operator

import pytest

from recompyler.ir.builder import build
from recompyler.ir.int_analysis import analyze_intbounds
from recompyler.ir.proof_checks import CheckCandidate, graph_digest, prove_checks
from recompyler.ir.verifier import verify

MINIMUM, MAXIMUM = -(1 << 63), (1 << 63)-1
# Pinned CPython 3.14.4 BINARY_OP arguments, independent of public dis tables.
CASES = [('+', 13, operator.iadd), ('&', 14, operator.iand),
         ('//', 15, operator.ifloordiv), ('<<', 16, operator.ilshift),
         ('*', 18, operator.imul), ('%', 19, operator.imod),
         ('|', 20, operator.ior), ('>>', 22, operator.irshift),
         ('-', 23, operator.isub), ('^', 25, operator.ixor)]


def region(symbol, low=17, high=23, right=3, *, prefix='', suffix=''):
    namespace = {}
    exec(f'def target(flag):\n x = {low!r} if flag is None else {high!r}\n'
         + prefix + f' x {symbol}= {right!r}\n' + suffix + ' return x\n', namespace)
    function = namespace['target']
    graph = build(function)
    # A backend may supply a callback-free region after RESUME. Raw source
    # keeps its RESUME and cannot assume its locals were untouched by callbacks.
    block = graph.blocks[graph.entry]
    block.operations[0] = replace(block.operations[0], name='nop')
    verify(graph)
    return function, graph


def binary(graph):
    return next(o for b in graph.blocks.values() for o in b.operations if o.name == 'binary')


@pytest.mark.parametrize('symbol,code,operation', CASES)
def test_augmented_exact_ints_feed_existing_certificates(symbol, code, operation):
    function, graph = region(symbol)
    op = binary(graph)
    assert op.attributes['oparg'] == code
    facts = analyze_intbounds(graph)
    fact = facts.at[op.offset]
    assert fact.no_overflow
    assert fact.results[0] is not None
    for flag, value in [(None, 17), (True, 23)]:
        expected = operation(value, 3)
        assert type(expected) is int and function(flag) == expected
        assert fact.results[0].contains(expected)
    row = CheckCandidate(graph_digest(graph), op.offset, 'int64_overflow', 0)
    assert prove_checks(graph, [row])[0].action == 'remove'
    returns = [facts.at[o.offset] for b in graph.blocks.values()
               for o in b.operations if o.name == 'return']
    assert all(f.arguments[0] == fact.results[0] for f in returns)


@pytest.mark.parametrize('symbol,left,right', [('+', MAXIMUM, 1), ('-', MINIMUM, 1),
    ('*', MAXIMUM, 2), ('//', MINIMUM, -1), ('//', 3, 0), ('%', 3, 0),
    ('<<', 1, -1), ('>>', 1, -1), ('<<', 1, 64), ('>>', -1, 64),
    ('<<', MAXIMUM, 1)])
def test_augmented_errors_overflows_and_wide_counts_withhold_facts(symbol, left, right):
    _, graph = region(symbol, left, left, right)
    fact = analyze_intbounds(graph).at[binary(graph).offset]
    assert not fact.no_overflow and fact.results == (None,)


def test_minimum_augmented_remainder_is_zero_but_not_a_machine_division_witness():
    function, graph = region('%', MINIMUM, MINIMUM, -1)
    fact = analyze_intbounds(graph).at[binary(graph).offset]
    assert fact.no_overflow and fact.results[0].contains(0)
    assert function(None) == 0


@pytest.mark.parametrize('value', [True, 1.0, 1 << 64])
def test_augmented_nonword_values_are_not_integer_premises(value):
    _, graph = region('+', value, value)
    fact = analyze_intbounds(graph).at[binary(graph).offset]
    assert not fact.no_overflow and fact.results == (None,)


def test_dynamic_iadd_remains_an_observer_and_unknown_result():
    def target(value):
        other = 17
        value += 1
        return other + 2
    graph = build(target)
    block = graph.blocks[graph.entry]
    block.operations[0] = replace(block.operations[0], name='nop')
    facts = analyze_intbounds(graph)
    binaries = [o for b in graph.blocks.values() for o in b.operations if o.name == 'binary']
    assert len(binaries) == 2
    assert all(not facts.at[o.offset].no_overflow for o in binaries)
    class Mutable:
        def __iadd__(self, other):
            self.seen = other
            return self
    item = Mutable()
    assert target(item) == 19 and item.seen == 1


@pytest.mark.parametrize('symbol', ['/', '**', '@'])
def test_unhandled_augmented_operators_stay_unknown(symbol):
    _, graph = region(symbol)
    fact = analyze_intbounds(graph).at[binary(graph).offset]
    assert not fact.no_overflow and fact.results == (None,)


def test_augmented_source_resume_and_callback_barriers_are_preserved():
    function, _ = region('+')
    graph = build(function)
    assert not analyze_intbounds(graph).at[binary(graph).offset].no_overflow
    def target(callback):
        x = 17
        callback()
        x += 3
        return x
    graph = build(target)
    block = graph.blocks[graph.entry]
    block.operations[0] = replace(block.operations[0], name='nop')
    assert not analyze_intbounds(graph).at[binary(graph).offset].no_overflow


def test_augmented_facts_keep_duplicate_pc_and_budget_fail_closed():
    from recompyler.ir.ops import Value
    _, graph = region('+')
    limited = analyze_intbounds(graph, work_limit=1)
    assert limited.limited and not limited.at
    op = binary(graph)
    block = graph.blocks[op.block]
    index = block.operations.index(op)
    fresh = 1 + max(v.id for b in graph.blocks.values() for o in b.operations
                    for v in (*o.arguments, *o.results))
    block.operations.insert(index+1, replace(op, results=(Value(fresh),)))
    verify(graph)
    assert not analyze_intbounds(graph).at[op.offset].no_overflow
    row = CheckCandidate(graph_digest(graph), op.offset, 'int64_overflow', 0)
    assert prove_checks(graph, [row])[0].action != 'remove'

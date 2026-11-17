"""Unary CFG facts preserve exact-int overflow and observer boundaries."""
from dataclasses import replace
import operator

import pytest

from recompyler.ir.builder import build
from recompyler.ir.int_analysis import analyze_intbounds
from recompyler.ir.proof_checks import CheckCandidate, graph_digest, prove_checks

MINIMUM, MAXIMUM = -(1 << 63), (1 << 63)-1


def unary_graph(name, low, high):
    def target(flag):
        return -((17 if flag is None else 23) + 0)
    graph = build(target)
    for block in graph.blocks.values():
        for index, op in enumerate(block.operations):
            if op.name in ('constant', 'small_int'):
                value = op.attributes.get('argval')
                if type(value) is int:
                    block.operations[index] = replace(op, attributes=dict(
                        op.attributes, argval={17: low, 23: high}.get(value, value)))
            elif op.name == 'unary':
                block.operations[index] = replace(op, instruction=op.instruction._replace(
                    opname={'neg': 'UNARY_NEGATIVE', 'invert': 'UNARY_INVERT'}[name]))
    return graph


@pytest.mark.parametrize('name', ['neg', 'invert'])
@pytest.mark.parametrize('low,high', [(-7, 9), (MINIMUM+1, MAXIMUM),
                                    (MINIMUM, MINIMUM), (MINIMUM, 0), (0, 0)])
def test_cfg_unary_certificates_match_actual_operands(name, low, high):
    graph = unary_graph(name, low, high)
    facts = analyze_intbounds(graph)
    operation = getattr(operator, name)
    unary = [o for b in graph.blocks.values() for o in b.operations if o.name == 'unary']
    assert unary
    for op in unary:
        fact = facts.at[op.offset]
        bound, = fact.arguments
        assert bound is not None
        outputs = [operation(x) for x in (low, high) if bound.contains(x)]
        safe = name == 'invert' or not bound.contains(MINIMUM)
        assert fact.no_overflow == safe
        row = CheckCandidate(graph_digest(graph), op.offset, 'int64_overflow', 0)
        assert (prove_checks(graph, [row])[0].action == 'remove') == safe
        if safe:
            result, = fact.results
            assert result is not None
            assert all(result.contains(x) for x in outputs)
        else:
            assert fact.results == (None,)


def test_unary_results_feed_existing_binary_proofs():
    def target(flag):
        return (~(-(17 if flag is None else 23))) + 2
    graph = build(target)
    facts = analyze_intbounds(graph)
    for op in (o for b in graph.blocks.values() for o in b.operations
               if o.name in ('unary', 'binary')):
        assert facts.at[op.offset].no_overflow
        assert all(v is not None for v in facts.at[op.offset].results)


def test_unknown_bool_and_out_of_word_unary_inputs_are_not_word_premises():
    def unknown(x):return -x
    def boolean(flag):
        value = True if flag is None else False
        return -value
    def wide(flag):
        value = 1 << 64 if flag is None else 1 << 65
        return -value
    def truth(flag):return not (17 if flag is None else 23)
    for fn in (unknown, boolean, wide, truth):
        graph = build(fn)
        facts = analyze_intbounds(graph)
        unary = [o for b in graph.blocks.values() for o in b.operations if o.name == 'unary']
        assert unary
        for op in unary:
            assert not facts.at[op.offset].no_overflow
            assert facts.at[op.offset].results == (None,)


def test_safe_unary_preserves_other_local_facts_without_observers():
    def target(flag):
        x = 17 if flag is None else 23
        -x
        return x + 2
    graph = build(target)
    # Isolate the callback-free region after RESUME, which may run callbacks.
    block = graph.blocks[graph.entry]
    block.operations[0] = replace(block.operations[0], name='nop')
    facts = analyze_intbounds(graph)
    binary = next(o for b in graph.blocks.values() for o in b.operations if o.name == 'binary')
    assert facts.at[binary.offset].no_overflow


def test_unknown_unary_stays_a_local_lifetime_barrier():
    def target(value):
        x = 17
        -value
        return x + 2
    graph = build(target)
    block = graph.blocks[graph.entry]
    block.operations[0] = replace(block.operations[0], name='nop')
    facts = analyze_intbounds(graph)
    binary = next(o for b in graph.blocks.values() for o in b.operations if o.name == 'binary')
    assert not facts.at[binary.offset].no_overflow


@pytest.mark.parametrize('name', ['neg', 'invert'])
def test_unary_word_domains_and_overflow_against_z3(name):
    import z3
    from recompyler.ir.intbounds import IntBound, KnownBits
    for width in (4, 8, 64):
        minimum, maximum = -(1 << (width-1)), (1 << (width-1))-1
        domains = [IntBound(width=width), IntBound(minimum+1, maximum, width=width),
                   IntBound(-3, 5 if width > 4 else 3, width=width),
                   IntBound.constant(minimum, width),
                   IntBound.from_knownbits(KnownBits(1, (1 << width)-2, width))]
        x = z3.BitVec('unary_x', width)
        def member(value, bound):
            return z3.And(value >= bound.lower, value <= bound.upper,
                          value & z3.BitVecVal(~bound.bits.mask, width) == bound.bits.value)
        for bound in domains:
            result = bound.neg_bound() if name == 'neg' else bound.invert_bound()
            solver = z3.Solver()
            solver.set(timeout=3000)
            solver.add(member(x, bound))
            solver.push()
            solver.add(z3.Not(member(-x if name == 'neg' else ~x, result)))
            assert solver.check() == z3.unsat
            solver.pop()
            wide = -z3.SignExt(width, x) if name == 'neg' else ~z3.SignExt(width, x)
            solver.add(z3.Or(wide < minimum, wide > maximum))
            safe = name == 'invert' or not bound.contains(minimum)
            assert solver.check() == (z3.unsat if safe else z3.sat)


def test_overflowing_negation_cannot_feed_a_word_result():
    namespace = {}
    exec('def target(flag):\n return -((-9223372036854775808 if flag is None else -1) + 0) + 2\n', namespace)
    graph = build(namespace['target'])
    facts = analyze_intbounds(graph)
    returned = [facts.at[o.offset].arguments[0] for b in graph.blocks.values()
                for o in b.operations if o.name == 'return']
    assert any(bound is None for bound in returned)
    assert namespace['target'](None) == (1 << 63) + 2


def test_unary_ambiguity_and_work_exhaustion_withhold_certificates():
    from recompyler.ir.ops import Value
    from recompyler.ir.verifier import verify
    graph = unary_graph('invert', -7, 9)
    limited = analyze_intbounds(graph, work_limit=1)
    assert limited.limited and not limited.at
    block = next(b for b in graph.blocks.values() if any(o.name == 'unary' for o in b.operations))
    index = next(i for i, o in enumerate(block.operations) if o.name == 'unary')
    op = block.operations[index]
    fresh = 1 + max(v.id for b in graph.blocks.values() for o in b.operations
                    for v in (*o.arguments, *o.results))
    block.operations.insert(index+1, replace(op, results=(Value(fresh),)))
    verify(graph)
    assert not analyze_intbounds(graph).at[op.offset].no_overflow
    row = CheckCandidate(graph_digest(graph), op.offset, 'int64_overflow', 0)
    assert prove_checks(graph, [row])[0].action != 'remove'

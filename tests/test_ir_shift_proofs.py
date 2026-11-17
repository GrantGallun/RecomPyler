"""CFG shifts keep Python count errors and signed overflow boundaries."""
from dataclasses import replace
import operator
import pytest
from recompyler.ir.builder import build
from recompyler.ir.int_analysis import analyze_intbounds
from recompyler.ir.intbounds import IntBound
from recompyler.ir.proof_checks import CheckCandidate, graph_digest, prove_checks


def shift_graph(name, low, high, count_low, count_high):
    # Keep both joins alive: compiling literal shifts would fold them away.
    def target(flag, counts):
        return (1 if flag is None else 2) << (3 if counts is None else 4)
    graph = build(target)
    constants = {1: low, 2: high, 3: count_low, 4: count_high}
    for block in graph.blocks.values():
        for index, op in enumerate(block.operations):
            if op.name in ('constant', 'small_int') and type(op.attributes.get('argval')) is int:
                block.operations[index] = replace(op, attributes=dict(op.attributes,
                    argval=constants[op.attributes['argval']]))
            elif op.name == 'binary':
                block.operations[index] = replace(op, attributes=dict(op.attributes,
                    oparg={'lshift': 3, 'rshift': 9}[name]))
    return graph


@pytest.mark.parametrize('name,low,high,cl,ch', [
    ('lshift', -3, 5, 0, 3), ('lshift', -(1 << 63), -1, 0, 0),
    ('rshift', -(1 << 63), (1 << 63)-1, 0, 63),
    ('rshift', -7, -1, 1, 3), ('rshift', 0, 31, 2, 4),
    ('lshift', 1, 2, -1, 1), ('rshift', -7, 7, -1, 1),
    ('lshift', 0, 0, 64, 64), ('rshift', -7, 7, 63, 64),
    ('lshift', 1 << 62, 1 << 62, 1, 1),
    ('lshift', -(1 << 63), -1, 0, 1),
])
def test_cfg_shift_certificates_match_each_actual_site(name, low, high, cl, ch):
    graph = shift_graph(name, low, high, cl, ch)
    facts = analyze_intbounds(graph)
    operation = getattr(operator, name)
    # CPython may duplicate the tail binary into both count arms. Check every
    # actual site against its own operand facts, including the negative arm.
    binaries = [o for b in graph.blocks.values() for o in b.operations if o.name == 'binary']
    assert binaries
    for op in binaries:
        fact = facts.at[op.offset]
        assert all(a is not None for a in fact.arguments)
        counts = [n for n in (cl, ch) if fact.arguments[1].contains(n)]
        assert counts
        outputs = [operation(x, n) for x in (low, high) for n in counts if n >= 0]
        safe = all(0 <= n < 64 for n in counts) and all(-(1 << 63) <= x < (1 << 63) for x in outputs)
        assert fact.no_overflow == safe
        candidate = CheckCandidate(graph_digest(graph), op.offset, 'int64_overflow', 0)
        assert (prove_checks(graph, [candidate])[0].action == 'remove') == safe
        if safe:
            assert fact.results[0] is not None
            assert all(fact.results[0].contains(x) for x in outputs)
        else:
            assert fact.results == (None,)


def test_right_shift_domain_checks_count_range_before_approving():
    bound = IntBound()
    for counts in (IntBound.constant(-1), IntBound(-1, 1), IntBound(63, 64)):
        assert not bound.cannot_overflow('rshift', counts)
    assert bound.cannot_overflow('rshift', IntBound(0, 63))

@pytest.mark.parametrize('width', [8, 64])
@pytest.mark.parametrize('name', ['lshift', 'rshift'])
def test_shift_transfer_and_approval_match_all_concrete_words_in_z3(width, name):
    import z3
    from recompyler.ir.intbounds import KnownBits
    minimum, maximum = -(1 << (width-1)), (1 << (width-1))-1
    domains = [IntBound(minimum, maximum, width=width),
               IntBound(minimum, -1, width=width),
               IntBound(0, maximum, width=width),
               IntBound(-3, 5, width=width),
               IntBound.from_knownbits(KnownBits(1, (1 << width)-2, width))]
    a, b = z3.BitVecs('shift_a shift_b', width)
    def member(value, bound):
        return z3.And(value >= bound.lower, value <= bound.upper,
                      value & z3.BitVecVal(~bound.bits.mask, width) == bound.bits.value)
    for left in domains:
        for lower, upper in [(0, 0), (1, 1), (0, width-1), (width-1, width-1)]:
            right = IntBound(lower, upper, width=width)
            solver = z3.Solver()
            solver.set(timeout=3000)
            solver.add(member(a, left), member(b, right))
            expression = a << b if name == 'lshift' else a >> b
            result = left.transfer(name, right)
            solver.push()
            solver.add(z3.Not(member(expression, result)))
            assert solver.check() == z3.unsat
            solver.pop()
            wide = z3.SignExt(width, a) << z3.ZeroExt(width, b) if name == 'lshift' else z3.SignExt(width, a >> b)
            solver.add(z3.Or(wide < minimum, wide > maximum))
            verdict = solver.check()
            assert verdict in (z3.sat, z3.unsat)
            assert left.cannot_overflow(name, right) == (verdict == z3.unsat)


def test_small_word_shift_approval_matches_python_exhaustively():
    for low in range(-8, 8):
        for high in range(low, 8):
            left = IntBound(low, high, width=4)
            for cl in range(-1, 5):
                for ch in range(cl, 5):
                    right = IntBound(cl, ch, width=4)
                    for name in ('lshift', 'rshift'):
                        safe = 0 <= cl <= ch < 4
                        if safe and name == 'lshift':
                            safe = all(-8 <= x << n <= 7
                                       for x in range(low, high+1) for n in range(cl, ch+1))
                        assert left.cannot_overflow(name, right) == safe

@pytest.mark.parametrize('operation', [operator.lshift, operator.rshift])
def test_unknown_boxed_shift_operands_do_not_gain_word_certificates(operation):
    def target(x, n):
        return x << n
    graph = build(target)
    for block in graph.blocks.values():
        for index, op in enumerate(block.operations):
            if op.name == 'binary':
                block.operations[index] = replace(op, attributes=dict(op.attributes,
                    oparg=3 if operation is operator.lshift else 9))
    facts = analyze_intbounds(graph)
    for op in (o for b in graph.blocks.values() for o in b.operations if o.name == 'binary'):
        assert not facts.at[op.offset].no_overflow
        assert facts.at[op.offset].results == (None,)

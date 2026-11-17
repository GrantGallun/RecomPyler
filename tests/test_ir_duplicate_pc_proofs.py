"""A source PC cannot select a fact from multiple transformed operations."""
from dataclasses import replace
import pytest
from recompyler.ir.builder import build
from recompyler.ir.int_analysis import analyze_intbounds
from recompyler.ir.ops import Value
from recompyler.ir.proof_checks import (
    CheckCandidate, CheckObservation, annotate_integer_proofs, decide_checks,
    graph_digest, prove_checks,
)
from recompyler.ir.verifier import verify


def duplicate_binary(*, known_last=True):
    def target(x):
        return x + 1
    graph = build(target)
    block = next(b for b in graph.blocks.values() if any(o.name == 'binary' for o in b.operations))
    index = next(i for i, o in enumerate(block.operations) if o.name == 'binary')
    binary = block.operations[index]
    fresh = 1 + max(v.id for b in graph.blocks.values()
                    for o in b.operations for v in (*o.arguments, *o.results))
    # The second arithmetic operation has a different SSA result but the same
    # original PC. Its 1+1 fact must never certify the source x+1 operation.
    known = replace(binary, arguments=(binary.arguments[1],) * 2,
                    results=(Value(fresh),))
    block.operations.insert(index + int(known_last), known)
    verify(graph)
    return graph, binary.offset


@pytest.mark.parametrize('known_last', [True, False])
def test_duplicate_pc_does_not_select_an_integer_fact(known_last):
    graph, offset = duplicate_binary(known_last=known_last)
    fact = analyze_intbounds(graph).at[offset]
    assert not fact.no_overflow
    assert not any(b is not None for b in (*fact.arguments, *fact.results))


@pytest.mark.parametrize('kind', ['int64_overflow', 'exact_int', 'nonzero', 'nonnegative'])
def test_known_duplicate_cannot_authorize_unknown_check_removal(kind):
    graph, offset = duplicate_binary()
    digest = graph_digest(graph)
    candidate = CheckCandidate(digest, offset, kind, 0)
    observation = CheckObservation(digest, offset, kind, 0, 100, 0)
    assert prove_checks(graph, [candidate])[0].action != 'remove'
    assert decide_checks(graph, [observation])[0].action != 'remove'


def test_duplicate_pc_annotations_do_not_share_the_last_operation_fact():
    graph, offset = duplicate_binary()
    transformed = annotate_integer_proofs(graph)
    operations = [o for b in transformed.blocks.values() for o in b.operations
                  if o.offset == offset]
    assert len(operations) == 2
    assert all('integer_proof' not in o.attributes for o in operations)


def test_duplicate_pc_in_different_blocks_does_not_select_one_branch_fact():
    def target(flag):
        return (12 if flag is None else 30) + 1
    graph = build(target)
    binary = next(o for b in graph.blocks.values() for o in b.operations
                  if o.name == 'binary')
    entry = graph.blocks[graph.entry]
    branch = entry.operations[-1]
    fresh = 1 + max(v.id for b in graph.blocks.values()
                    for o in b.operations for v in (*o.arguments, *o.results))
    entry.operations.insert(-1, replace(binary, block=entry.offset,
        arguments=(branch.arguments[0],) * 2, results=(Value(fresh),)))
    verify(graph)
    candidate = CheckCandidate(graph_digest(graph), binary.offset, 'int64_overflow', 0)
    assert not analyze_intbounds(graph).at[binary.offset].no_overflow
    assert prove_checks(graph, [candidate])[0].action != 'remove'


def test_unique_operations_keep_their_facts_after_an_ambiguous_pc():
    graph, offset = duplicate_binary()
    # Ambiguous PC facts are withheld, but each actual operation still updates
    # SSA state. A later unique return sees the original unknown x+1 result.
    facts = analyze_intbounds(graph)
    returned = next(o for b in graph.blocks.values() for o in b.operations
                    if o.name == 'return')
    assert returned.offset != offset
    assert facts.at[returned.offset].arguments == (None,)

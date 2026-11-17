"""PC-keyed raw plans cannot identify two operations at the same source PC."""
from dataclasses import replace
import pytest
from test_ir_memory_proofs import linear, read
from test_ir_virtual_proofs import virtual_case
from recompyler.ir.memory_proofs import MemoryEffect, plan_memory
from recompyler.ir.ops import Block, Edge, Value
from recompyler.ir.verifier import verify
from recompyler.ir.virtual_proofs import VirtualEffect, plan_virtuals


@pytest.mark.parametrize('split', [False, True])
@pytest.mark.parametrize('callable_effects', [False, True])
def test_heap_plan_rejects_a_replacement_that_also_names_an_earlier_load(callable_effects, split):
    graph, effects, ops = linear(['seed', 'load', 'load'], {1: read(), 2: read()})
    # The second read is replaceable; the first read defines the replacement.
    # A PC-only plan cannot distinguish them after this valid CFG transform.
    ops[2] = replace(ops[2], offset=ops[1].offset, instruction=ops[1].instruction)
    if split:
        target = ops[3].offset
        graph.blocks[0].operations = [ops[0], replace(ops[1], name='jump')]
        graph.blocks[0].edges = [Edge(target, ())]
        graph.blocks[target] = Block(target, (), [replace(op, block=target) for op in ops[2:]])
    verify(graph)
    seen = []
    def lookup(op):
        seen.append(op)
        return effects.get(op.offset, MemoryEffect())
    plan = plan_memory(graph, lookup if callable_effects else effects)
    assert not plan.replacements and not plan.incoming and not plan.rule_digests
    assert not plan.limited
    assert not seen


@pytest.mark.parametrize('duplicate', ['read', 'alloc'])
@pytest.mark.parametrize('callable_effects', [False, True])
def test_virtual_plan_rejects_ambiguous_read_or_allocation_identity(duplicate, callable_effects):
    graph, effects, ops, get = virtual_case()
    original = ops[get if duplicate == 'read' else 1]
    fresh = 1 + max(v.id for op in ops for v in (*op.arguments, *op.results))
    copied = replace(original, results=(Value(fresh, original.results[0].type),))
    # For an allocation duplicate, read the new handle and release it. The old
    # handle stays live, so sharing its origin PC can falsely erase both allocs.
    if duplicate == 'alloc':
        ops[get] = replace(ops[get], arguments=copied.results)
        ops[get + 1] = replace(ops[get + 1], arguments=copied.results)
    ops.insert(ops.index(original) + 1, copied)
    graph.blocks[0].operations = ops
    verify(graph)
    seen = []
    def lookup(op):
        seen.append(op)
        return effects.get(op.offset, VirtualEffect())
    plan = plan_virtuals(graph, lookup if callable_effects else effects)
    assert not plan.removable and not plan.replacements
    assert not plan.limited
    assert not seen

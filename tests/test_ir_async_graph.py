"""Async scopes retain original bytecode and real suspension-edge values."""
import dis
import pytest
from recompyler import heap
from recompyler.ir import build, verify

async def await_one(value):
    return await value

async def collect(values):
    return [value async for value in values]

async def immediate(value):
    return value

@pytest.mark.parametrize('function', [immediate, heap._replay])
def test_async_original_scope_builds_without_executing_body(function):
    graph=build(function)
    verify(graph)
    assert graph.function is function and graph.code is function.__code__
    assert any(op.name=='generator.start' for block in graph.blocks.values() for op in block.operations)
    expected={i.offset for i in dis.get_instructions(function) if i.opname=='RESUME'}
    assert expected <= graph.blocks.keys()

def test_async_graph_build_does_not_invoke_or_create_coroutine():
    effects=[]
    async def source():
        effects.append('body')
        return effects
    graph=build(source)
    assert graph.function is source and effects==[]

@pytest.mark.parametrize('function, opcode, family, consumed, produced', [
    (await_one,'GET_AWAITABLE','get_awaitable',1,1),
    (collect,'GET_AITER','get_aiter',1,1),
    (collect,'GET_ANEXT','get_anext',0,1),
    (collect,'END_ASYNC_FOR','end_async_for',2,0),
])
def test_async_stack_contract_preserves_retained_iterator(function,opcode,family,consumed,produced):
    from recompyler.ir.semantics import contract
    instruction=next(i for i in dis.get_instructions(function) if i.opname==opcode)
    count,results,name,attrs=contract(instruction)
    assert (count,len(results),name)==(consumed,produced,family)

"""Structural and SSA verification, shared by every builder and pass."""
import dis
from .semantics import UnsupportedBytecode

class VerificationError(ValueError):
    pass


def verify(graph):
    def require(condition,message):
        if not condition: raise VerificationError(message)
    blocks=graph.blocks
    require(graph.entry in blocks,'missing entry block')
    require(not blocks[graph.entry].parameters,'entry operand stack must be empty')
    offsets={i.offset for i in dis.get_instructions(graph.code,adaptive=False)}
    definitions={}
    exceptional_definitions={}
    resumed_definitions={}
    instructions=tuple(dis.get_instructions(graph.code,adaptive=False))
    following={op.offset:instructions[n+1].offset for n,op in enumerate(instructions[:-1])}
    for key,block in blocks.items():
        require(key==block.offset and key in offsets,'invalid block offset')
        require(bool(block.operations),'empty block')
        for position,values in [(-1,block.parameters)]+[(n,op.results) for n,op in enumerate(block.operations)]:
            for value in values:
                require(value.id not in definitions,f'duplicate SSA definition {value.id}')
                definitions[value.id]=(key,position,value)
        for op in block.operations:
            if op.name in ('generator.start','yield'):
                for value in op.results:resumed_definitions[value.id]=op.offset
            if op.name=='exception_state':
                for value in op.results: exceptional_definitions[value.id]=op.offset
            require(op.block==key and op.offset in offsets,'operation source offset/block mismatch')
            require(op.instruction.offset==op.offset,'instruction source offset mismatch')
        for edge in block.edges:
            require(edge.target in blocks,f'edge targets missing block {edge.target}')
            require(len(edge.arguments)==len(blocks[edge.target].parameters),
                    f'edge stack argument depth differs at {key}->{edge.target}')
        normal=[e for e in block.edges if e.kind!='exception']
        semantic=[op for op in block.operations if op.name!='exception_state'][-1]
        expected=0 if semantic.name in ('return','raise','reraise') else 2 if semantic.name in ('branch','for_iter','send') else 1
        require(len(normal)==expected,f'block {key} terminator requires {expected} normal edges')
        if semantic.name=='send':
            require({edge.kind for edge in normal}=={'send_return','send_yield'},'SEND requires return/yield edges')
            require(all(edge.target==(semantic.instruction.jump_target if edge.kind=='send_return' else following[semantic.offset])
                        for edge in normal),'SEND must retain its original successors')
        if semantic.name in ('generator.start','yield'):
            require(len(normal)==1 and normal[0].kind=='resume', 'suspension requires one resume edge')
            require(normal[0].source_offset==semantic.offset and normal[0].target==following.get(semantic.offset),
                    'resume edge must reach the original continuation')
        else:
            require(all(edge.kind!='resume' for edge in normal),'resume edge requires a suspension operation')
    reachable={graph.entry}
    changed=True
    while changed:
        old=len(reachable)
        reachable.update(e.target for key in tuple(reachable) for e in blocks[key].edges)
        changed=len(reachable)!=old
    require(reachable==set(blocks),'unreachable blocks in IR')
    dominators={key:({key} if key==graph.entry else set(blocks)) for key in blocks}
    changed=True
    while changed:
        changed=False
        for key in blocks:
            if key==graph.entry: continue
            predecessors=[b.offset for b,e in graph.predecessors(key)]
            require(bool(predecessors),'nonentry block has no predecessor')
            common=set.intersection(*(dominators[p] for p in predecessors))
            new={key}|common
            if new!=dominators[key]: dominators[key]=new;changed=True
    def use(value,key,position):
        require(value.id in definitions,f'undefined SSA value {value.id}')
        owner,number,original=definitions[value.id]
        require(original==value,f'inconsistent SSA value {value.id}')
        require(owner in dominators[key],f'SSA value {value.id} definition does not dominate use')
        require(owner!=key or number<position,f'SSA value {value.id} used before definition')
    for key,block in blocks.items():
        for number,op in enumerate(block.operations):
            for value in op.arguments:
                require(value.id not in exceptional_definitions,'exception-only value used on normal path')
                require(value.id not in resumed_definitions,'resume-only value used before suspension continuation')
                use(value,key,number)
        for edge in block.edges:
            for value,param in zip(edge.arguments,blocks[edge.target].parameters):
                if value.id in resumed_definitions:
                    require(edge.kind=='resume' and edge.source_offset==resumed_definitions[value.id],
                            'resume-only value used on a different suspension edge')
                if value.id in exceptional_definitions:
                    require(edge.kind=='exception' and edge.source_offset==exceptional_definitions[value.id],
                            'exception-only value used on a different edge')
                position=len(block.operations)
                if edge.kind=='exception' and value.id not in exceptional_definitions:
                    position=next((n for n,op in enumerate(block.operations)
                                   if op.offset==edge.source_offset and op.name!='exception_state'),position)
                use(value,key,position)
                from .types import join_types
                require(join_types(value.type,param.type)==param.type,
                        f'incompatible stack parameter type at {key}->{edge.target}')
            if edge.kind=='exception':
                matches=[op for op in block.operations if op.offset==edge.source_offset and op.handler is not None]
                require(bool(matches),'exception edge lacks handler operation')
                handler=matches[0].handler
                require(edge.target==handler.target and len(edge.arguments)==handler.depth+1+handler.lasti,
                        'exception handler stack depth/lasti mismatch')
    return None

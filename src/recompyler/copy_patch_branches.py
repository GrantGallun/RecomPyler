"""Complete forward CFG classification for the borrowed, read-only T1 ABI."""
import sys
import weakref
from types import FunctionType,MappingProxyType

# Exact CPython 3.14.4 metadata; application-mutable opcode tables are not proof.
_CACHES=MappingProxyType({39:3,44:5,56:1,80:9,92:4,100:1,101:1,102:1,103:1})
_BRANCHES=MappingProxyType({100:'jump_false',103:'jump_true',101:'jump_none',102:'jump_not_none'})
_LOADS=MappingProxyType({84:'arg',86:'arg',82:'const',94:'small_int'})
_ARITHMETIC=MappingProxyType({0:'cached_add',10:'cached_sub',5:'cached_mul',26:'index'})


def classify(function):
    from .copy_patch_tier import Plan,Step,Unsupported
    if type(function) is not FunctionType:raise Unsupported('exact Python function required')
    code=function.__code__
    if (sys.version_info[:3]!=(3,14,4) or code.co_flags&3!=3 or
        code.co_flags&(0x04|0x08|0x20|0x80|0x200) or code.co_kwonlyargcount or
        code.co_nlocals!=code.co_argcount or code.co_cellvars or code.co_freevars or code.co_exceptiontable):
        raise Unsupported('unproved forward call/local shape')
    body=code.co_code
    if body[:2]!=b'\x80\0':raise Unsupported('initial RESUME 0 required')
    instructions=[];position=2;logical=1
    while position<len(body):
        start=position;argument=0;extended=0
        while True:
            if position+2>len(body):raise Unsupported('incomplete instruction')
            opcode,low=body[position:position+2];position+=2;logical+=1
            argument=(argument<<8)|low
            if opcode!=69:break
            extended+=1
            if extended>3:raise Unsupported('oversized operand')
        cache_bytes=_CACHES.get(opcode,0)*2
        end=position+cache_bytes
        if body[position:end]!=b'\0'*cache_bytes:raise Unsupported('noncanonical inline cache')
        position=end
        instructions.append((start,end,opcode,argument))
    if not any(opcode in _BRANCHES or opcode in (39,42,56,74) for _,_,opcode,_ in instructions):
        raise Unsupported('forward conditional or comparison required')
    starts={start for start,_,_,_ in instructions}
    incoming={2:0};operations=[Step('entry',code.co_argcount)];returns=0
    for start,end,opcode,argument in instructions:
        depth=incoming.get(start)
        if depth is None:raise Unsupported('unreachable source instruction')
        target=None;successors=[end];name=None;operand=argument
        if opcode in (27,28) and argument==0:
            name='pass'
        elif opcode in _LOADS and depth<2:
            name=_LOADS[opcode]
            bound=code.co_argcount if name=='arg' else 256 if name=='small_int' else len(code.co_consts)
            if not 0<=argument<bound:raise Unsupported('load outside source')
            depth+=1
        elif opcode==87 and depth==0:
            first,second=argument>>4,argument&15
            if argument>255 or first>=code.co_argcount or second>=code.co_argcount:
                raise Unsupported('paired argument outside source')
            operations.append(Step('arg',first,start))
            name='arg';operand=second;start=None;depth=2
        elif opcode==92 and depth==0:
            index=argument>>1
            if argument&1 or index>=len(code.co_names) or type(code.co_names[index]) is not str:
                raise Unsupported('unproved global name or call marker')
            name='global';operand=index;depth=1
        elif opcode==80 and depth==1:
            index=argument>>1
            if argument&1 or index>=len(code.co_names) or type(code.co_names[index]) is not str:
                raise Unsupported('unproved attribute name or method')
            name='attr';operand=index
        elif opcode==44 and depth==2 and argument in _ARITHMETIC:
            name=_ARITHMETIC[argument];operand=0;depth=1
        elif opcode==56 and depth==2 and argument>>5<=5:
            name='compare';operand=argument>>5;depth=1
        elif opcode==74 and depth==2 and argument in (0,1):
            name='is';depth=1
        elif opcode==59 and argument==1 and depth==1:
            name='copy';depth=2
        elif opcode==31 and argument==0 and depth in (1,2):
            name='pop' if depth==1 else 'pop_keep';depth-=1
        elif opcode in (39,42) and depth in (1,2) and argument==0:
            name='truth' if opcode==39 else 'unary_not'
        elif opcode in _BRANCHES and (depth==1 or depth==2 and opcode in (100,103)):
            name=_BRANCHES[opcode]+('_keep' if depth==2 else '');target=end+argument*2;depth-=1
            successors.append(target)
        elif opcode==77:
            name='jump';target=end+argument*2;successors=[target]
        elif opcode==35 and argument==0 and depth==1:
            name='return';successors=[];returns+=1
        else:raise Unsupported('unproved forward opcode or stack state')
        if target is not None and (target<end or target not in starts):
            raise Unsupported('invalid forward target')
        for destination in successors:
            if destination not in starts:raise Unsupported('source falls outside body')
            if destination in incoming and incoming[destination]!=depth:
                raise Unsupported('incompatible stack join')
            incoming[destination]=depth
        operations.append(Step(name,operand,start,target))
    if not returns:raise Unsupported('complete forward return required')
    return Plan(weakref.ref(code),tuple(operations),logical)

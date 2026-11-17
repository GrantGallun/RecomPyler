"""Prepared original-code child bodies; actual functions/cells bind at CALL."""
from dataclasses import dataclass
import dis,inspect,types

@dataclass(frozen=True,init=False)
class NativeCandidate:
    _source:object
    body_address:int
    entry_offset:int
    owner:object
    abi:str='frame'
    counter:object=None

    def __init__(self,code=None,body_address=0,entry_offset=0,owner=None,abi='frame',counter=None,*,_source=None):
        from weakref import ref,ReferenceType
        if code is not None:
            if type(code) is not types.CodeType:raise TypeError('original child code required')
            _source=ref(code)
        if type(_source) is not ReferenceType:raise TypeError('weak child code witness required')
        for name,value in (('_source',_source),('body_address',body_address),('entry_offset',entry_offset),
                           ('owner',owner),('abi',abi),('counter',counter)):
            object.__setattr__(self,name,value)

    @property
    def code(self):return self._source()

    @property
    def native_calls(self):return None if self.counter is None else self.counter.value


def prepare_native_child(code, *, frameless=False, counted=False):
    if type(code) is not types.CodeType:raise TypeError('a code object is required')
    if type(frameless) is not bool or type(counted) is not bool:raise TypeError('boolean child options required')
    if counted and not frameless:raise ValueError('counting requires the frameless child body')
    if (code.co_exceptiontable or code.co_cellvars or
        code.co_flags&(inspect.CO_GENERATOR|inspect.CO_COROUTINE|inspect.CO_ASYNC_GENERATOR) or
        code.co_flags&(inspect.CO_OPTIMIZED|inspect.CO_NEWLOCALS)!=(inspect.CO_OPTIMIZED|inspect.CO_NEWLOCALS)):
        return None
    from .builder import build_code,UnsupportedBytecode
    from .lower_llvm import lower
    if frameless:
        if code.co_argcount>8:return None
        from .frameless import _prepare_frameless_graph
        try:result=_prepare_frameless_graph(build_code(code),counted=counted,owned_call=True)
        except UnsupportedBytecode:return None
        if result is None:return None
        owner,counter=result
        return NativeCandidate(code,owner.body_address,owner.entry_offset,owner,owner.abi,counter)
    try:body=lower(build_code(code),frame_entry=True)
    except (UnsupportedBytecode,NotImplementedError):return None
    return NativeCandidate(code,body.body_address,body.entry_offset,body.execution_owner)

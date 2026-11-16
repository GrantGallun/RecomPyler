"""Exercise legal first async slices through native fork suspension."""
import dis
import weakref
from recompyler.ir.builder import build
from recompyler.ir.lower_llvm import lower
from recompyler.ir.fork_entry import ForkCompilation,stats

def install_prefix(function):
    graph=build(function)
    offset=next(i.offset for i in dis.get_instructions(function) if i.opname=='RESUME')
    owner=lower(graph,frame_entry=True,entry_offset=offset).execution_owner
    return ForkCompilation(weakref.ref(function),weakref.ref(function.__code__),
        ((offset,owner.body_address,owner,1),),True).install()

def test_first_async_yield_is_native_and_aclose_keeps_finally():
    events=[]
    async def source():
        try:
            sent=yield 7
            yield sent
        finally:events.append('closed')
    handle=install_prefix(source);generator=source()
    try:
        try:generator.__anext__().send(None)
        except StopIteration as stop:assert stop.value==7
        else:raise AssertionError('missing async yield')
        assert stats(handle)['start']==1 and stats(handle)['yield']==1
        assert generator.ag_frame is not None
        try:generator.aclose().send(None)
        except StopIteration:pass
        else:raise AssertionError('missing aclose completion')
        assert events==['closed'] and generator.ag_frame is None
    finally:handle.close()

def test_first_coroutine_slice_hands_SEND_to_original_interpreter():
    events=[]
    class Await:
        def __await__(self):
            answer=yield 'pending'
            return answer
    async def source():
        events.append('prefix')
        answer=await Await()
        events.append(answer)
        return answer+1
    handle=install_prefix(source);coroutine=source();iterator=coroutine.__await__()
    try:
        assert next(iterator)=='pending'
        try:iterator.send(8)
        except StopIteration as stop:assert stop.value==9
        else:raise AssertionError('missing coroutine return')
        assert events==['prefix',8] and stats(handle)['start']==1
        assert stats(handle)['resume']==0
    finally:coroutine.close();handle.close()

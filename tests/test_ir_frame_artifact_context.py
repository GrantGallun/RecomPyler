"""DLL frame contexts borrow the canonical dispatcher's existing owner pin."""
import ctypes,types,weakref,sys
import pytest
pytestmark=pytest.mark.skipif(not sys._jit.is_enabled(),reason="requires process-enabled CPython JIT")
from llvmlite import binding,ir
from recompyler.ir import build,_entry_native
from recompyler.ir.lower_llvm import lower
from tools.ir_self_host import install_candidate


def walk(value):
    while value.parent is not None:value=value.parent
    return value


def test_frame_owner_remains_borrowable_after_callback_retires_the_handle():
    function=types.FunctionType(walk.__code__.replace(),{})
    native=lower(build(function),frame_entry=True)
    api=_entry_native._artifact_entry_addresses()
    lookup=ctypes.PYFUNCTYPE(ctypes.c_void_p,ctypes.c_void_p)(api['frame_owner'])
    frame_slot=ctypes.c_void_p();seen=ctypes.c_void_p()
    p=ir.IntType(8).as_pointer();word=ir.IntType(64)
    module=ir.Module();module.triple=binding.get_process_triple()
    body=ir.Function(module,ir.FunctionType(p,[p,word.as_pointer(),p]),'body')
    b=ir.IRBuilder(body.append_basic_block('entry'))
    def address(value,kind):return b.inttoptr(ir.Constant(word,value),kind)
    getter=address(api['frame_owner'],ir.FunctionType(p,[p]).as_pointer())
    b.store(body.args[0],address(ctypes.addressof(frame_slot),p.as_pointer()))
    b.store(b.call(getter,[body.args[0]]),address(ctypes.addressof(seen),p.as_pointer()))
    target=address(native.body_address,body.function_type.as_pointer())
    b.ret(b.call(target,list(body.args)))
    parsed=binding.parse_assembly(str(module));parsed.verify()
    target_machine=binding.Target.from_default_triple().create_target_machine()
    engine=binding.create_mcjit_compiler(parsed,target_machine);engine.finalize_object()
    class Cookie:pass
    cookie=Cookie();cookie.resources=(native.execution_owner,engine)
    cookie.body_address=engine.get_function_address('body');cookie.entry_offset=0
    expected=id(cookie);reference=weakref.ref(cookie)
    _entry_native.prepare_frame_entry(function,engine.get_function_address('body'),cookie,function.__code__)
    class Node:pass
    class Tail:
        @property
        def parent(self):
            _entry_native.forget_compilation(function)
            assert reference() is not None
            assert lookup(frame_slot.value)==expected
            return None
    tail=Tail();leaf=Node();leaf.parent=tail
    del cookie,engine,native
    try:
        assert lookup(None) is None
        assert install_candidate(function)
        assert function(leaf) is tail
        assert seen.value==expected
        assert lookup(frame_slot.value) is None
        assert reference() is None
    finally:_entry_native.forget_compilation(function)



def test_frame_decline_executes_the_original_trace_before_any_source_effect():
    function=types.FunctionType(walk.__code__.replace(),{})
    api=_entry_native._artifact_entry_addresses();calls=ctypes.c_uint64()
    p=ir.IntType(8).as_pointer();word=ir.IntType(64)
    module=ir.Module();module.triple=binding.get_process_triple()
    body=ir.Function(module,ir.FunctionType(p,[p,word.as_pointer(),p]),'body')
    b=ir.IRBuilder(body.append_basic_block('entry'))
    slot=ir.Constant(word,ctypes.addressof(calls)).inttoptr(word.as_pointer())
    b.store(b.add(b.load(slot),ir.Constant(word,1)),slot)
    target=b.inttoptr(ir.Constant(word,api['frame_decline']),body.function_type.as_pointer())
    b.ret(b.call(target,list(body.args),tail='musttail'))
    parsed=binding.parse_assembly(str(module));parsed.verify()
    machine=binding.Target.from_default_triple().create_target_machine()
    engine=binding.create_mcjit_compiler(parsed,machine);engine.finalize_object()
    owner=types.SimpleNamespace(engine=engine,body_address=engine.get_function_address('body'),entry_offset=0)
    _entry_native.prepare_frame_entry(function,owner.body_address,owner,function.__code__)
    class Node:parent=None
    root=Node();leaf=Node();leaf.parent=root
    try:
        assert install_candidate(function)
        for value in (root,leaf,leaf):assert function(value) is root
        assert calls.value>=3
        try:function(object())
        except AttributeError as error:
            assert error.__traceback__.tb_next.tb_frame.f_code is function.__code__
        else:raise AssertionError('original error disappeared')
    finally:_entry_native.forget_compilation(function)

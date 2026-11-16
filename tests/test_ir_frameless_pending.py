"""A queued eval-breaker event must run at the original callee RESUME."""
import ctypes
import pytest
from types import FunctionType
from llvmlite import ir, binding
from recompyler.ir.symbols import CPythonSymbols
from recompyler.ir.frameless import prepare_frameless


def read(owner):
    return owner.parent


@pytest.mark.parametrize('entry_kind', ['certified', 'raw'])
def test_pending_callback_before_vectorcall_observes_original_callee(entry_kind):
    def identity(owner):return owner
    function=FunctionType((read if entry_kind=='certified' else identity).__code__.replace(), {})
    class Owner: pass
    owner=Owner();before=object();after=object()
    events=[]
    @ctypes.PYFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
    def pending(unused):
        import sys
        frame=sys._getframe(1)
        events.append((frame.f_code, frame.f_lasti))
        owner.parent=after
        return 0
    symbols=CPythonSymbols()
    module=ir.Module();module.triple=binding.get_process_triple()
    p=ir.IntType(8).as_pointer();word=ir.IntType(64);i32=ir.IntType(32)
    body=ir.Function(module,ir.FunctionType(p,[p]),'queue_and_call')
    b=ir.IRBuilder(body.append_basic_block('entry'))
    args=b.alloca(p);b.store(body.args[0],args)
    callback=ir.Constant(word,ctypes.cast(pending,ctypes.c_void_p).value).inttoptr(p)
    add=symbols.declare(module,'Py_AddPendingCall',i32,[p,p])
    b.call(add,[callback,ir.Constant(p,None)])
    call=symbols.declare(module,'PyObject_Vectorcall',p,[p,p.as_pointer(),word,p])
    b.ret(b.call(call,[ir.Constant(word,id(function)).inttoptr(p),args,ir.Constant(word,1),ir.Constant(p,None)]))
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    native=binding.parse_assembly(str(module));native.verify()
    target=binding.Target.from_default_triple().create_target_machine()
    engine=binding.create_mcjit_compiler(native,target);engine.finalize_object()
    invoke=ctypes.PYFUNCTYPE(ctypes.py_object,ctypes.py_object)(engine.get_function_address('queue_and_call'))
    owner.parent=before
    expected=invoke(owner);reference=events[:];events.clear()
    assert expected is (after if entry_kind=='certified' else owner)
    assert reference[0][0] is function.__code__
    if entry_kind=='certified':
        candidate=prepare_frameless(function,counted=True)
        assert candidate is not None
        candidate.install()
        native_hits=lambda:candidate.native_calls
    else:
        from test_ir_frameless_entry import Body, install
        raw=Body();candidate=install(function,raw)
        native_hits=lambda:raw.calls.value
    try:
        # Warm the guarded field cache before queueing the event inside C.
        owner.parent=before
        assert function(owner) is (before if entry_kind=='certified' else owner)
        assert native_hits()>0
        actual=invoke(owner)
        assert actual is expected and events==reference
    finally:
        candidate.close()

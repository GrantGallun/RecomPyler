"""Compilation must not treat public dis/opcode tables as semantic evidence."""
import os
import subprocess
import sys
import pytest


@pytest.mark.parametrize('before_import',[False,True])
def test_frameless_argument_identity_survives_poisoned_opcode_names(before_import):
    script="""import ctypes,dis,sys,types
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
def identity(value):return value
function=types.FunctionType(identity.__code__.replace(),{})
if sys.argv[1]=='False':from recompyler.ir.frameless import prepare_frameless
# CPython 3.14.4 LOAD_FAST_BORROW is opcode 86, independent of public tables.
original=(dis.opname[86],dis._all_opname[86])
dis.opname[86]=dis._all_opname[86]='LOAD_CONST'
try:
 from recompyler.ir.frameless import prepare_frameless
 candidate=prepare_frameless(function,counted=True)
finally:dis.opname[86],dis._all_opname[86]=original
assert candidate is not None
candidate.install()
try:
 token=object()
 assert function(token) is token,'poisoned metadata changed the argument result'
 assert candidate.native_calls==1
finally:candidate.close()
"""
    result=subprocess.run([sys.executable,'-P','-c',script,str(before_import)],
        capture_output=True,text=True,timeout=30,creationflags=0x08004000,
        env=dict(os.environ,PYTHON_JIT='0'))
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.parametrize('adaptive',[False,True])
def test_pinned_decoder_matches_cpython_source_fields(adaptive):
    import dis
    from bench.libs.programs import manifest
    from recompyler.ir.bytecode import get_instructions,exception_entries
    def protected(values):
        try:
            for left,right in values:
                if left is None:continue
                yield left+right
        except TypeError:
            return None
    def outer(value):
        def inner():return value
        return inner
    def compare(left,right):return left<right
    def attributes(value):return value.child
    class Box:child=1
    for _ in range(100):attributes(Box())
    functions=[protected,outer,outer(3),compare,attributes,manifest('train')['nbody'].prepare()]
    for function in functions:
        expected=list(dis.get_instructions(function,adaptive=adaptive))
        actual=list(get_instructions(function,adaptive=adaptive))
        fields=('opname','opcode','arg','argval','offset','start_offset','jump_target','positions')
        assert [[getattr(i,f) for f in fields] for i in actual]==[[getattr(i,f) for f in fields] for i in expected]
        assert list(exception_entries(function))==list(dis.Bytecode(function).exception_entries)


def test_public_cache_categories_and_decoder_functions_cannot_change_compiled_reads(monkeypatch):
    import dis
    import opcode
    import types
    from recompyler.ir.frameless import prepare_frameless
    def source(owner):return owner.child
    function=types.FunctionType(source.__code__.replace(),{})
    with monkeypatch.context() as patch:
        patch.setitem(dis._inline_cache_entries,'LOAD_ATTR',0)
        patch.setattr(dis,'hasname',[])
        patch.setattr(dis,'hasconst',[])
        patch.setitem(opcode.opmap,'LOAD_ATTR',82)
        def forbidden(*args,**kwargs):raise AssertionError('public decoder was called')
        patch.setattr(dis,'get_instructions',forbidden)
        candidate=prepare_frameless(function,counted=True)
    assert candidate is not None
    class Box:pass
    box=Box();box.child=object()
    candidate.install()
    try:
        assert function(box) is box.child
        assert candidate.native_calls==1
    finally:candidate.close()


def test_extended_arguments_and_positions_match_cpython():
    import dis
    from recompyler.ir.bytecode import get_instructions
    namespace={}
    source='def wide(value):\n'+''.join(f'    local_{i}={i+1000}\n' for i in range(300))+'    return local_299+value\n'
    exec(source,namespace)
    function=namespace['wide']
    actual=list(get_instructions(function));expected=list(dis.get_instructions(function))
    assert any(i.opname=='EXTENDED_ARG' for i in actual)
    fields=('opname','arg','argval','offset','start_offset','jump_target','positions')
    assert [[getattr(i,f) for f in fields] for i in actual]==[[getattr(i,f) for f in fields] for i in expected]


def test_compilation_does_not_format_application_constants():
    import types
    from recompyler.ir.frameless import prepare_frameless
    class Constant:
        def __repr__(self):raise AssertionError('compiler invoked application repr')
    value=Constant()
    def source():return 'placeholder'
    function=types.FunctionType(source.__code__.replace(co_consts=tuple(value if type(item) is str else item for item in source.__code__.co_consts)),{})
    candidate=prepare_frameless(function,counted=True)
    assert candidate is not None
    candidate.install()
    try:
        assert function() is value
        assert candidate.native_calls==1
    finally:candidate.close()


def test_async_for_backward_target_and_with_exception_opcode_match_cpython():
    import dis
    from recompyler.ir.bytecode import get_instructions
    async def asynchronous(values):
        async for value in values:pass
    def protected(context):
        with context:pass
    for function in (asynchronous,protected):
        expected=list(dis.get_instructions(function));actual=list(get_instructions(function))
        fields=('opname','opcode','arg','argval','offset','jump_target')
        assert [[getattr(i,f) for f in fields] for i in actual]==[[getattr(i,f) for f in fields] for i in expected]


def test_audit_code_swap_cannot_certify_a_different_public_frameless_body():
    script="""import ctypes,sys,types
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
from recompyler.ir.frameless import prepare_frameless
def identity(value):return value
def other(value):return None
function=types.FunctionType(identity.__code__.replace(),{})
original=identity.__code__.replace();function.__code__=original
state={'reads':0,'active':True}
def audit(event,args):
 if state['active'] and event=='object.__getattr__' and args[0] is function and args[1]=='__code__':
  state['reads']+=1
  function.__code__=other.__code__ if state['reads']==2 else original
sys.addaudithook(audit)
candidate=prepare_frameless(function,counted=True)
state['active']=False
function.__code__=original
assert function.__code__ is original
if candidate is not None:
 candidate.install()
 try:
  token=object()
  assert function(token) is token,'certified another source code body'
  assert candidate.native_calls==1
 finally:candidate.close()
"""
    result=subprocess.run([sys.executable,'-P','-c',script],capture_output=True,text=True,
        timeout=30,creationflags=0x08004000,env=dict(os.environ,PYTHON_JIT='0'))
    assert result.returncode==0,result.stdout+result.stderr

"""Frameless traversal DLLs bind weak deopt maps through native factories."""
import ctypes
import gc
from pathlib import Path
import subprocess
import sys
import types
import weakref
import pytest
from recompyler.ir.frameless import prepare_frameless


def walk(owner):
    current=owner
    while current.parent is not None:current=current.parent
    return current


@pytest.fixture(scope='module')
def traversal_dll(tmp_path_factory):
    from recompyler.libraries.native_dll import build_native_dll
    path=tmp_path_factory.mktemp('traversal-dll')/'walk.dll'
    report=build_native_dll({'walk':(walk,prepare_frameless(walk))},path,counted=True)
    assert report['entries']==1
    return path


def test_linked_traversal_cold_miss_keeps_current_local_and_pinned_owner(traversal_dll):
    from recompyler import _rploader
    from recompyler.ir import _entry_native
    function=types.FunctionType(walk.__code__.replace(),{})
    api=_entry_native._callback_free_addresses()
    lookup=ctypes.PYFUNCTYPE(ctypes.c_void_p,ctypes.py_object)(api['cold_owner'])
    handle=_rploader.attach(function,traversal_dll,'walk');assert handle is not None
    seen=[]
    class Node:pass
    class Tail:
        @property
        def parent(self):
            frame=sys._getframe(1)
            assert frame.f_code is function.__code__
            assert frame.f_locals['owner'] is root and frame.f_locals['current'] is self
            pinned=lookup(function);assert pinned
            handle.close();gc.collect()
            assert lookup(function)==pinned
            seen.append(self)
            return None
    tail=Tail();mid=Node();mid.parent=tail;root=Node();root.parent=mid
    try:
        assert lookup(function) is None
        assert function(root) is tail and seen==[tail]
        assert lookup(function) is None
    finally:handle.close()


def test_linked_traversal_context_and_payload_survive_reentry(traversal_dll):
    from recompyler import _rploader
    function=types.FunctionType(walk.__code__.replace(),{})
    handle=_rploader.attach(function,traversal_dll,'walk');assert handle is not None
    seen=[]
    class Node:pass
    class Tail:
        @property
        def parent(self):
            frame=sys._getframe(1)
            assert frame.f_code is function.__code__ and frame.f_locals['current'] is self
            seen.append(self)
            if self is outer_tail:assert function(inner) is inner_tail
            return None
    outer_tail=Tail();inner_tail=Tail()
    outer=Node();outer.parent=outer_tail;inner=Node();inner.parent=inner_tail
    try:assert function(outer) is outer_tail and seen==[outer_tail,inner_tail]
    finally:handle.close()


def test_cold_plan_descriptor_must_match_the_original_native_plan(tmp_path):
    from dataclasses import replace
    from recompyler.libraries.native_dll import build_native_dll
    from recompyler.libraries.artifacts import UnportableBody
    compiled=prepare_frameless(walk)
    plans=list(compiled.owner.cold_plans)
    plans[0]=replace(plans[0],offset=plans[0].offset+2)
    compiled.owner=replace(compiled.owner,cold_plans=tuple(plans))
    with pytest.raises(UnportableBody,match='cold.*plan'):
        build_native_dll({'walk':(walk,compiled)},tmp_path/'wrong-plan.dll')


def test_traversal_native_context_keeps_no_source_code_or_function(traversal_dll):
    from recompyler import _rploader
    function=types.FunctionType(walk.__code__.replace(),{})
    function_reference=weakref.ref(function);code_reference=weakref.ref(function.__code__)
    handle=_rploader.attach(function,traversal_dll,'walk');assert handle is not None
    del function;gc.collect()
    assert function_reference() is None and code_reference() is None and not handle.active
    handle.close()


@pytest.mark.parametrize('jit',[0,1])
def test_fresh_traversal_dll_cold_callback_needs_no_python_ir_or_compile(traversal_dll,jit):
    import os
    root=Path(__file__).resolve().parents[1]/'src'
    script='''import sys,ctypes
sys.path.insert(0,sys.argv[1])
def walk(owner):
    current=owner
    while current.parent is not None:current=current.parent
    return current
class Node:pass
seen=[]
class Tail:
 @property
 def parent(self):
  frame=sys._getframe(1)
  assert frame.f_code is walk.__code__ and frame.f_locals['current'] is self
  seen.append(self)
  return None
tail=Tail();root=Node();root.parent=tail
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name.split('.')[0] not in ('llvmlite','numba','numpy','setuptools'),name
  assert name not in ('recompyler.ir','recompyler.heap','recompyler.lift','recompyler.ir.deopt','recompyler.ir.compiler'),name
sys.meta_path.insert(0,Block())
def audit(event,args):assert event!='compile',event
sys.addaudithook(audit)
from recompyler import _rploader
handle=_rploader.attach(walk,sys.argv[2],'walk')
assert handle is not None and handle.active
library=ctypes.WinDLL(sys.argv[2]);hits=library.Recompyler_EntryHits
hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
before=hits(0)
for _ in range(31):assert walk(root) is tail
assert hits(0)==before+31 and seen==[tail]*31
handle.close()
assert 'recompyler.ir' not in sys.modules and 'recompyler.ir.deopt' not in sys.modules
print('native-traversal-cold-exact')
'''
    result=subprocess.run([sys.executable,'-S','-P','-c',script,str(root),str(traversal_dll)],
        capture_output=True,text=True,timeout=30,creationflags=0x08004000,
        env=dict(os.environ,PYTHON_JIT=str(jit)))
    assert result.returncode==0,result.stdout+result.stderr
    assert 'native-traversal-cold-exact' in result.stdout

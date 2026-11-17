"""Source-semantic immortals require no runtime ownership or source-root walk."""
import gc
import sys
import weakref
from types import FunctionType

import pytest


def nothing(): return None

def yes(): return True

def no(): return False

def small(): return 42

def fractional(): return 2.75


@pytest.mark.parametrize('source', [nothing, yes, no, small])
def test_immortal_returns_do_not_emit_a_runtime_refcount_test(source):
    from recompyler.ir.frameless import prepare_frameless
    function = FunctionType(source.__code__.replace(), {})
    candidate = prepare_frameless(function, counted=True)
    assert candidate is not None
    assert 'load i32' not in str(candidate.owner.module)
    expected = function()
    candidate.install()
    try:
        assert function() is expected and candidate.native_calls == 1
    finally:
        candidate.close()


def test_mortal_literal_retains_owned_result_after_source_code_dies():
    from recompyler.ir.frameless import prepare_frameless
    events = []
    class Value:
        def __del__(self): events.append('finalizer')
    value = Value()
    reference = weakref.ref(value, lambda _: events.append('weakref'))
    function = FunctionType(nothing.__code__.replace(co_consts=(value,)), {})
    del value
    candidate = prepare_frameless(function, counted=True)
    assert candidate is not None and 'load i32' in str(candidate.owner.module)
    candidate.install()
    try:
        result = function()
    finally:
        candidate.close()
    del function
    gc.collect()
    assert reference() is result and not events
    del result
    assert reference() is None and events == ['finalizer', 'weakref']


@pytest.mark.parametrize('source,symbol', [(nothing,'_Py_NoneStruct'),(yes,'_Py_TrueStruct'),(no,'_Py_FalseStruct')])
def test_dll_singleton_roots_do_not_read_source_code_or_constants(source, symbol):
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.ir import _entry_native
    from recompyler.libraries.artifacts import _normalise
    from recompyler.libraries.native_dll import _source_roots, _context_ir
    function = FunctionType(source.__code__.replace(), {})
    candidate = prepare_frameless(function)
    text, descriptors = _normalise(function, candidate.owner)
    roots = _source_roots(function.__code__, descriptors)
    text = _context_ir(text, len(descriptors), 0, candidate.owner.abi,
                       roots=roots, layout=_entry_native._artifact_layout())
    assert symbol in text and 'rpl_code' not in text and 'rpl_constants' not in text

@pytest.fixture(scope='module')
def singleton_dll(tmp_path_factory):
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.libraries.native_dll import build_native_dll
    path = tmp_path_factory.mktemp('singleton-dll') / 'singletons.dll'
    entries = {source.__name__:(source,prepare_frameless(source))
               for source in (nothing,yes,no,small)}
    build_native_dll(entries,path,counted=True)
    return path


def test_singleton_dll_is_exact_in_fresh_jit_off_child_without_compiler(singleton_dll):
    import os
    from pathlib import Path
    import subprocess
    root = Path(__file__).resolve().parents[1] / 'src'
    script = '''import ctypes,sys
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
sys.path.insert(0,sys.argv[1])
def nothing(): return None
def yes(): return True
def no(): return False
def small(): return 42
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name.split('.')[0] not in ('llvmlite','numba','numpy','setuptools'),name
  assert name not in ('recompyler.ir','recompyler.heap','recompyler.lift'),name
sys.meta_path.insert(0,Block())
def audit(event,args):assert event!='compile',event
sys.addaudithook(audit)
from recompyler import _rploader
library=ctypes.WinDLL(sys.argv[2]);hits=library.Recompyler_EntryHits
hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
for index,(function,expected) in enumerate(((nothing,None),(yes,True),(no,False),(small,42))):
 handle=_rploader.attach(function,sys.argv[2],function.__name__)
 assert handle is not None and handle.active
 before=hits(index)
 assert function() is expected and hits(index)==before+1
 handle.close()
print('linked-singletons-exact')
'''
    result = subprocess.run([sys.executable,'-S','-P','-c',script,str(root),str(singleton_dll)],
                            capture_output=True,text=True,timeout=60,
                            creationflags=0x08004000,
                            env=dict(os.environ,PYTHON_JIT='0'))
    assert result.returncode == 0, result.stdout+result.stderr
    assert 'linked-singletons-exact' in result.stdout

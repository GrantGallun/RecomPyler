"""Portable raw float stacks reconstruct existing weak native deopt plans."""
import ctypes
import gc
import json
import os
from pathlib import Path
import subprocess
import sys
import weakref
from dataclasses import replace

import pytest
from test_ir_frameless_float_expression import expression, branch_stack, prepare


@pytest.fixture(scope='module')
def numeric_dll(tmp_path_factory):
    from recompyler.libraries.native_dll import build_native_dll
    function, candidate = prepare(counted=False)
    path = tmp_path_factory.mktemp('float-dll') / 'float.dll'
    branch, branch_candidate = prepare(branch_stack, counted=False)
    build_native_dll({'expression': (function, candidate), 'branch':(branch,branch_candidate)}, path, counted=True)
    return path


@pytest.mark.parametrize('jit', ['0', '1'])
def test_numeric_dll_first_call_and_current_pc_misses_need_no_compiler(numeric_dll, jit):
    root = Path(__file__).resolve().parents[1] / 'src'
    script = '''import ctypes,faulthandler,struct,sys,weakref
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
faulthandler.enable()
sys.path.insert(0,sys.argv[1])
def expression(a,b,c,d):return ((a+b)*c)/d
def branch_stack(a,b,c,d,e):return (a+b)*c+d/e
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name.split('.')[0] not in ('llvmlite','numba','numpy','setuptools'),name
  assert name not in ('recompyler.ir','recompyler.heap','recompyler.lift'),name
sys.meta_path.insert(0,Block())
def audit(event,args):assert event!='compile',event
sys.addaudithook(audit)
from recompyler import _rploader
handle=_rploader.attach(expression,sys.argv[2],'expression')
assert handle is not None and handle.active
library=ctypes.WinDLL(sys.argv[2]);hits=library.Recompyler_EntryHits
hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
assert expression(1.25,2.75,3.0,2.0)==6.0 and hits(0)==1
assert expression(1e308,1e308,0.0,2.0)!=expression(1e308,1e308,0.0,2.0)
try:expression(1.0,2.0,3.0,-0.0)
except ZeroDivisionError as error:
 tb=error.__traceback__.tb_next
 assert tb.tb_frame.f_code is expression.__code__
 assert tb.tb_frame.f_locals==dict(a=1.0,b=2.0,c=3.0,d=-0.0)
else:raise AssertionError('zero division did not raise')
seen=[]
class Factor:
 def __rmul__(self,left):
  frame=sys._getframe(1)
  assert frame.f_code is expression.__code__ and frame.f_locals['c'] is self
  seen.append(left)
  assert expression(1.0,2.0,3.0,3.0)==3.0
  handle.close()
  return 12.0
assert expression(1.25,2.75,Factor(),3.0)==4.0 and seen==[4.0]
branch_handle=_rploader.attach(branch_stack,sys.argv[2],'branch')
assert branch_handle is not None and branch_handle.active
class Divisor:
 def __rtruediv__(self,left):
  frame=sys._getframe(1)
  assert frame.f_code is branch_stack.__code__ and frame.f_locals['e'] is self
  assert left==9.0
  return 2.25
assert branch_stack(1.25,2.5,3.0,9.0,Divisor())==13.5
branch_handle.close()
assert not handle.active and 'recompyler.ir' not in sys.modules
print('portable-float-current-stack-exact')
'''
    result = subprocess.run([sys.executable, '-S', '-P', '-c', script, str(root), str(numeric_dll)],
                            capture_output=True, text=True, timeout=60,
                            creationflags=0x08004000, env=dict(os.environ, PYTHON_JIT=jit))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'portable-float-current-stack-exact' in result.stdout


def test_weak_plan_export_checks_actual_native_source_and_fields():
    from recompyler.ir import _deopt_native
    function, candidate = prepare(counted=False)
    plan = candidate.owner.cold_plans[1]
    data = _deopt_native._export_weak_plan(plan.capsule, function.__code__)
    assert data[:2] == (plan.offset, plan.offset)
    assert data[2] == (0,1,2,3) and data[3] == (4,5)
    assert data[5] == (0,0,0,0,3,0)
    with pytest.raises(ValueError, match='source'):
        _deopt_native._export_weak_plan(plan.capsule, expression.__code__)
    reference = weakref.ref(function.__code__)
    del function, candidate
    gc.collect()
    assert reference() is None


def test_export_rejects_mismatched_cold_plan_wrapper(tmp_path):
    from recompyler.ir.frameless import ColdPlan
    from recompyler.libraries.artifacts import UnportableBody
    from recompyler.libraries.native_dll import build_native_dll
    function, candidate = prepare(counted=False)
    plans = candidate.owner.cold_plans
    candidate.owner = replace(candidate.owner, cold_plans=(ColdPlan(plans[0].capsule,plans[1].offset),)+plans[1:])
    with pytest.raises(UnportableBody, match='cold plan'):
        build_native_dll({'expression':(function,candidate)}, tmp_path / 'wrong.dll')


def test_numeric_object_cache_loads_current_stack_without_recompilation(tmp_path, monkeypatch):
    from recompyler.ir import compile_function, _entry_native
    from recompyler.ir.compiler import _frameless_candidates
    from recompyler.libraries.artifacts import ArtifactCache
    function, candidate = prepare(counted=False)
    compile_function(function, strict=True)
    _frameless_candidates[function] = candidate
    cache = ArtifactCache(tmp_path, compiler_tag='numeric-stack-fixture')
    cache.store(function)
    _frameless_candidates.pop(function)
    _entry_native.forget_compilation(function)
    import llvmlite.binding as llvm
    original = llvm.parse_assembly
    def empty_only(text,*args,**kwargs):
        assert text == '', 'cached load reparsed source IR'
        return original(text,*args,**kwargs)
    monkeypatch.setattr(llvm,'parse_assembly',empty_only)
    receipt = cache.load(function)
    assert receipt and receipt['object_cache_hit']
    loaded = _frameless_candidates[function]
    assert loaded.owner.cold_address and len(loaded.owner.cold_state) == function.__code__.co_stacksize+1
    loaded.install()
    try:
        assert function(1.25,2.75,3.0,2.0) == 6.0
        class Factor:
            def __rmul__(self,left):
                assert left == 4.0
                return 12.0
        assert function(1.25,2.75,Factor(),3.0) == 4.0
    finally:
        loaded.close()
        _frameless_candidates.pop(function,None)
        _entry_native.forget_compilation(function)


def test_wrong_raw_state_capacity_and_strong_native_plans_cannot_export(tmp_path):
    from recompyler.ir import _deopt_native
    from recompyler.ir.frameless import ColdPlan
    from recompyler.libraries.artifacts import UnportableBody
    from recompyler.libraries.native_dll import build_native_dll
    function, candidate = prepare(counted=False)
    owner = candidate.owner
    candidate.owner = replace(owner, cold_state=(ctypes.c_uint64 * 2)())
    with pytest.raises(UnportableBody, match='capacity'):
        build_native_dll({'expression':(function,candidate)}, tmp_path / 'wrong-state.dll')
    data = _deopt_native._export_weak_plan(owner.cold_plans[0].capsule, function.__code__)
    strong = _deopt_native.plan(function.__code__, *data)
    candidate.owner = replace(owner, cold_plans=(ColdPlan(strong,data[0]),)+owner.cold_plans[1:])
    with pytest.raises(UnportableBody, match='cold plan source'):
        build_native_dll({'expression':(function,candidate)}, tmp_path / 'strong.dll')


def test_two_attachments_keep_raw_states_and_weak_source_lifetimes_separate(numeric_dll):
    from types import FunctionType
    from recompyler import _rploader
    functions = [FunctionType(expression.__code__.replace(),{}) for _ in range(2)]
    handles = [_rploader.attach(function,numeric_dll,'expression') for function in functions]
    assert all(handle is not None and handle.active for handle in handles)
    events = []
    class Factor:
        def __rmul__(self,left):
            events.append(left)
            assert functions[1](2.0,3.0,4.0,5.0) == 4.0
            return 12.0
    try:
        assert functions[0](1.25,2.75,Factor(),3.0) == 4.0 and events == [4.0]
        refs = [(weakref.ref(function),weakref.ref(function.__code__)) for function in functions]
        functions.clear()
        gc.collect()
        assert all(source() is None and code() is None for source,code in refs)
        assert not any(handle.active for handle in handles)
    finally:
        for handle in handles:
            handle.close()

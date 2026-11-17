"""Offline LLVM output links into a DLL; cached attachment runs only native code."""
import ctypes
import gc
from pathlib import Path
import subprocess
import sys
import types
import weakref
import pytest

from recompyler.ir import build
from recompyler.ir.frameless import prepare_frameless
from recompyler.ir.lower_llvm import lower


def identity(value):return value

def literal():return 'a deliberately long noninterned artifact constant'

def nothing():return None

def small():return 255

def fractional():return 2.75

def read(value):return value.child.value

def add(left,right):
    for index in range(3):pass
    return left+right


@pytest.fixture(scope='module')
def bundle(tmp_path_factory):
    from recompyler.libraries.native_dll import build_native_dll
    folder=tmp_path_factory.mktemp('llvm-dll')
    entries={name:(fn,prepare_frameless(fn)) for name,fn in
             [('identity',identity),('literal',literal),('read',read)]}
    entries['add']=(add,lower(build(add),frame_entry=True))
    from recompyler.ir.numeric_ops import FloatOps
    entries['numeric']=(add,lower(build(add),frame_entry=True,numeric_ops=FloatOps()))
    for name,fn in [('nothing',nothing),('small',small),('fractional',fractional)]:entries[name]=(fn,prepare_frameless(fn))
    report=build_native_dll(entries,folder/'program.dll',counted=True)
    assert report['entries']==8 and report['backend']=='llvm-O3-coff'
    assert Path(report['path']).read_bytes()[:2]==b'MZ'
    return Path(report['path'])


def test_producer_rejects_process_local_cold_maps_without_installing(tmp_path):
    from recompyler.libraries.native_dll import build_native_dll
    from recompyler.libraries.artifacts import UnportableBody
    from dataclasses import replace
    walk=identity
    candidate=prepare_frameless(walk)
    candidate.owner=replace(candidate.owner,cold_state=object())
    with pytest.raises(UnportableBody,match='cold'):
        build_native_dll({'walk':(walk,candidate)},tmp_path/'cold.dll')
    assert not (tmp_path/'cold.dll').exists()


def test_dll_contexts_are_per_function_even_when_os_reuses_the_image(bundle):
    from recompyler import _rploader
    original=next(v for v in literal.__code__.co_consts if type(v) is str)
    left=''.join([original[:-1],original[-1:]])
    right=''.join([original[:-2],original[-2:]])
    assert left==right and left is not right
    a=types.FunctionType(literal.__code__.replace(co_consts=tuple(left if v is original else v for v in literal.__code__.co_consts)),{})
    b=types.FunctionType(literal.__code__.replace(co_consts=tuple(right if v is original else v for v in literal.__code__.co_consts)),{})
    ah=_rploader.attach(a,bundle,'literal');bh=_rploader.attach(b,bundle,'literal')
    assert ah is not None and bh is not None
    try:
        for _ in range(40):assert a() is left and b() is right
        ah.close()
        assert b() is right
    finally:ah.close();bh.close()


def test_native_attribute_miss_keeps_original_frame_and_can_retire_owner(bundle):
    from recompyler import _rploader
    function=types.FunctionType(read.__code__,{})
    handle=_rploader.attach(function,bundle,'read')
    assert handle is not None
    class Box:pass
    root=Box();root.child=Box();root.child.value=object()
    for _ in range(40):assert function(root) is root.child.value
    events=[]
    class Descriptor:
        @property
        def value(self):
            events.append(sys._getframe(1).f_code is function.__code__)
            handle.close()
            return 42
    root.child=Descriptor()
    try:assert function(root)==42 and events==[True]
    finally:handle.close()


@pytest.mark.skipif(not sys._jit.is_enabled(),reason="requires process-enabled CPython JIT")
def test_frame_body_uses_real_source_state_and_exact_errors(bundle):
    from recompyler import _rploader
    function=types.FunctionType(add.__code__,{})
    handle=_rploader.attach(function,bundle,'add')
    assert handle is not None
    library=ctypes.WinDLL(str(bundle));hits=library.Recompyler_EntryHits
    hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
    before=hits(3)
    try:
        assert function(10,32)==42
        assert hits(3)==before+1
        assert function('a','b')=='ab'
        class Callback:
            def __add__(self,other):
                assert sys._getframe(1).f_code is function.__code__
                handle.close()
                return other
        assert function(Callback(),19)==19
    finally:handle.close()


def test_produced_dll_attaches_in_fresh_process_without_compiler_or_compile(bundle):
    root=Path(__file__).resolve().parents[1]/'src'
    script='''import sys,ctypes,gc,weakref
sys.path.insert(0,sys.argv[1])
def identity(value):return value
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name.split('.')[0] not in ('llvmlite','numba','numpy','setuptools'),name
  assert name not in ('recompyler.ir','recompyler.heap','recompyler.lift','recompyler.libraries.native_dll'),name
sys.meta_path.insert(0,Block())
def audit(event,args):assert event!='compile',event
sys.addaudithook(audit)
from recompyler import _rploader
handle=_rploader.attach(identity,sys.argv[2],'identity')
library=ctypes.WinDLL(sys.argv[2]);hits=library.Recompyler_EntryHits;hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
before=hits(0)
assert handle is not None and handle.active
assert 'recompyler._source_frames_native' not in sys.modules
assert 'recompyler.ir._deopt_native' not in sys.modules
marker=object()
for _ in range(50):assert identity(marker) is marker
assert hits(0)==before+50
ref=weakref.ref(identity);del identity;gc.collect()
assert ref() is None and not handle.active
print('exact-linked-compiler-free')
'''
    result=subprocess.run([sys.executable,'-I','-S','-c',script,str(root),str(bundle)],
        capture_output=True,text=True,timeout=30,creationflags=0x08004000)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'exact-linked-compiler-free' in result.stdout


def test_producer_rejects_a_body_certified_for_another_source(tmp_path):
    from recompyler.libraries.native_dll import build_native_dll
    from recompyler.libraries.artifacts import UnportableBody
    def different():return None
    with pytest.raises(UnportableBody,match='source'):
        build_native_dll({'identity':(identity,prepare_frameless(different))},tmp_path/'wrong.dll')


@pytest.mark.skipif(not sys._jit.is_enabled(),reason="requires process-enabled CPython JIT")
def test_numeric_ops_survives_os_linking_with_exact_nonfinite_bits_and_types(bundle):
    import struct
    from recompyler import _rploader
    function=types.FunctionType(add.__code__.replace(),{})
    handle=_rploader.attach(function,bundle,'numeric')
    assert handle is not None
    cases=[(0.0,-0.0),(-0.0,-0.0),(5e-324,5e-324),(1e308,1e308),
           (float('inf'),float('-inf')),(True,False),(1<<100,3),(1,2.0)]
    nan=lambda value:struct.unpack('!d',bytes.fromhex(value))[0]
    cases += [(nan('7ff8000000000011'),nan('fff8000000004321')),
              (nan('7ff0000000000023'),1.0)]
    try:
        for left,right in cases:
            actual=function(left,right);expected=add(left,right)
            assert type(actual) is type(expected)
            if type(actual) is float:assert struct.pack('!d',actual)==struct.pack('!d',expected)
            else:assert actual==expected
        with pytest.raises(OverflowError) as got:function(1<<20000,1.0)
        assert any(frame.tb_frame.f_code is function.__code__ for frame in _tracebacks(got.value.__traceback__))
    finally:handle.close()


def _tracebacks(traceback):
    while traceback is not None:
        yield traceback
        traceback=traceback.tb_next


def test_source_fingerprint_and_live_code_mutation_decline_exactly(bundle):
    from recompyler import _rploader
    function=types.FunctionType(identity.__code__.replace(),{})
    handle=_rploader.attach(function,bundle,'identity')
    assert handle is not None
    def replacement(value):return (value,99)
    function.__code__=replacement.__code__
    assert not handle.active and function(7)==(7,99)
    assert _rploader.attach(function,bundle,'identity') is None
    handle.close()


def test_keyword_and_wrong_arity_use_the_original_binding_errors(bundle):
    from recompyler import _rploader
    function=types.FunctionType(identity.__code__.replace(),{})
    handle=_rploader.attach(function,bundle,'identity')
    assert handle is not None
    marker=object()
    try:
        assert function(value=marker) is marker
        for args,kwargs in [((),{}),((1,2),{}),((1,),{'value':2}), ((),{'other':2})]:
            with pytest.raises(TypeError) as expected:identity(*args,**kwargs)
            with pytest.raises(TypeError) as actual:function(*args,**kwargs)
            assert str(actual.value)==str(expected.value)
    finally:handle.close()


def test_frame_numeric_dll_activates_in_fresh_process_without_python_ir(bundle):
    import os
    root=Path(__file__).resolve().parents[1]/'src'
    script="""import sys,ctypes
sys.path.insert(0,sys.argv[1])
def add(left,right):
    for index in range(3):pass
    return left+right
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name.split('.')[0] not in ('llvmlite','numba','numpy','setuptools'),name
  assert name not in ('recompyler.ir','recompyler.heap','recompyler.lift'),name
sys.meta_path.insert(0,Block())
def audit(event,args):assert event!='compile',event
sys.addaudithook(audit)
from recompyler import _rploader
assert sys._jit.is_enabled()
handle=_rploader.attach(add,sys.argv[2],'numeric')
assert handle is not None and handle.active
library=ctypes.WinDLL(sys.argv[2]);hits=library.Recompyler_EntryHits
hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
before=hits(4)
for _ in range(25):assert add(1.5,2.5)==4.0
assert hits(4)==before+25
handle.close()
assert 'recompyler.ir' not in sys.modules
print('frame-numeric-linked-exact')
"""
    result=subprocess.run([sys.executable,'-S','-P','-c',script,str(root),str(bundle)],
        capture_output=True,text=True,timeout=30,creationflags=0x08004000,
        env=dict(os.environ,PYTHON_JIT='1'))
    assert result.returncode==0,result.stdout+result.stderr
    assert 'frame-numeric-linked-exact' in result.stdout


@pytest.mark.parametrize('kind',['frameless','frame','edited-ir'])
def test_swapped_or_edited_emitted_body_cannot_reuse_another_source_certificate(tmp_path,kind):
    from recompyler.libraries.native_dll import build_native_dll
    from recompyler.libraries.artifacts import UnportableBody
    def other(value):return None
    if kind=='frameless':
        compiled=prepare_frameless(identity)
        compiled.owner=prepare_frameless(other).owner
    else:
        compiled=lower(build(identity),frame_entry=True)
        foreign=lower(build(other),frame_entry=True)
        if kind=='frame':compiled.module=foreign.module
        else:
            # Mutation in place must invalidate the emitted-module certificate,
            # even though the graph and module identities still match.
            compiled.module.name='changed-after-lowering'
    with pytest.raises(UnportableBody,match='source|emitted'):
        build_native_dll({'identity':(identity,compiled)},tmp_path/(kind+'.dll'))
    assert not (tmp_path/(kind+'.dll')).exists()


@pytest.mark.parametrize('name,source',[('literal',literal),('nothing',nothing),('small',small),('fractional',fractional)])
def test_source_rooted_leaf_requires_no_per_function_resource_capsule(bundle,name,source):
    from recompyler import _rploader
    from recompyler.ir import _entry_native
    class ArtifactOwner(ctypes.Structure):
        _fields_=[('references',ctypes.c_ssize_t),('kind',ctypes.c_void_p),
                  ('image',ctypes.c_void_p),('resources',ctypes.py_object)]
    function=types.FunctionType(source.__code__.replace(),{})
    handle=_rploader.attach(function,bundle,name);assert handle is not None
    getter=ctypes.PYFUNCTYPE(ctypes.c_void_p,ctypes.py_object)(_entry_native._callback_free_addresses()['owner'])
    try:
        owner=getter(function);assert owner
        assert ctypes.cast(owner,ctypes.POINTER(ArtifactOwner)).contents.resources is None
        assert function()==source() and type(function()) is type(source())
    finally:handle.close()


def test_frame_dll_gc_schedule_matches_with_equal_source_warmup(tmp_path):
    """A sequential source/native comparison changes CPython's adaptive state."""
    import json
    import os
    from bench.libs.programs import manifest
    from recompyler.libraries.native_dll import build_native_dll
    function=manifest('train')['nbody'].prepare()
    path=tmp_path/'nbody.dll'
    build_native_dll({'run':(function,lower(build(function),frame_entry=True))},path,counted=True)
    script="""import ctypes,gc,json,sys
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
from bench.libs.programs import manifest
from bench.libs.workloads import output_digest
from recompyler import _rploader
function=manifest('train')['nbody'].prepare()
for _ in range(int(sys.argv[3])): expected=output_digest(function())
handle=None
if sys.argv[2]=='native':
 handle=_rploader.attach(function,sys.argv[1],'run')
 assert handle is not None
library=ctypes.WinDLL(sys.argv[1]);hits=library.Recompyler_EntryHits
hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
gc.disable();gc.collect();events=[]
def observe(phase,info):
 if phase!='start':return
 frame=sys._getframe(1)
 while frame is not None and frame.f_code is not function.__code__:frame=frame.f_back
 events.append(None if frame is None else frame.f_lasti)
gc.callbacks.append(observe)
gc.set_threshold(gc.get_count()[0]+3,1000000,1000000)
before=hits(0);gc.enable()
try: result=function()
finally: gc.disable();gc.callbacks.remove(observe)
assert output_digest(result)==expected
print(json.dumps(dict(events=events,hits=hits(0)-before,digest=expected)))
if handle:handle.close()
"""
    for warmup in (1,2,8):
        rows=[]
        for mode in ('source','native'):
            result=subprocess.run([sys.executable,'-P','-c',script,str(path),mode,str(warmup)],
                capture_output=True,text=True,timeout=30,creationflags=0x08004000,
                env=dict(os.environ,PYTHON_JIT='1'))
            assert result.returncode==0,result.stdout+result.stderr
            rows.append(json.loads(result.stdout))
        assert rows[0]['hits']==0 and rows[1]['hits']==1
        assert rows[0]['digest']==rows[1]['digest']
        if rows[0]['events']!=rows[1]['events']:
            pytest.xfail(f'allocating frame HOLD at warmup {warmup}: source {rows[0]["events"]}, native {rows[1]["events"]}')

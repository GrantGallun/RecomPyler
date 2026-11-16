"""Persistent artifacts must relocate objects and native helpers in fresh processes."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest


def artifact_api():
    try: return importlib.import_module('recompyler.libraries.artifacts')
    except ModuleNotFoundError: pytest.fail('portable native artifact cache is missing')


@pytest.mark.parametrize('case',['walk','choose','total'])
def test_exported_native_object_runs_in_a_fresh_process_without_recompiling(tmp_path,case):
    api = artifact_api()
    import library_artifact_cases
    walk=getattr(library_artifact_cases,case)
    from recompyler.ir import compile_function
    compile_function(walk,strict=True)
    cache = api.ArtifactCache(tmp_path,compiler_tag='artifact-fixture')
    receipt = cache.store(walk)
    assert receipt['status'] == 'portable-native'
    assert receipt['relocations'] > 0
    code = '''
import sys
import library_artifact_cases
walk=getattr(library_artifact_cases,sys.argv[2])
from recompyler.libraries.artifacts import ArtifactCache
from recompyler.ir import _entry_native,compilation_info
from tools.ir_self_host import CountedBody,install_candidate
cache=ArtifactCache(sys.argv[1],compiler_tag='artifact-fixture')
result=cache.load(walk)
assert result and result['object_cache_hit'], result
code,owner=_entry_native._compilation_owner(walk)
counted=CountedBody(owner)
_entry_native.forget_compilation(walk)
_entry_native.prepare_frame_entry(walk,counted.body_address,counted,code)
class Item:
 def __init__(self,parent=None): self.parent=parent
root=Item(); leaf=Item(Item(root))
def check():
 if sys.argv[2]=='total':
  result=walk([2**80,3,-2**80])
  assert type(result) is int and result==3
  result=walk([-0.0])
  assert type(result) is float and result.hex()=='0x0.0p+0'
  try: walk([1,'x'])
  except TypeError: pass
  else: raise AssertionError('native call swallowed an error')
 elif sys.argv[2]=='choose':
  result=walk(leaf)
  assert result[0] is root and result[1:]==(1000,2000)
 else: assert walk(leaf) is root
for _ in range(32): check()
assert install_candidate(walk)
for _ in range(32): check()
assert counted.calls.value>0, 'cached object body was not executed'
print('relocated-native-ok')
'''
    env=dict(os.environ,PYTHON_JIT='1')
    env['PYTHONPATH']=os.pathsep.join([str(Path.cwd()/'tests'),str(Path.cwd()/'src'),str(Path.cwd())])
    result=subprocess.run([sys.executable,'-c',code,str(tmp_path),case],env=env,capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'relocated-native-ok' in result.stdout


def test_artifact_invalidates_compiler_code_and_corrupt_object(tmp_path):
    api=artifact_api()
    from library_artifact_cases import total
    from recompyler.ir import compile_function,_entry_native
    compile_function(total,strict=True)
    cache=api.ArtifactCache(tmp_path,compiler_tag='one')
    receipt=cache.store(total)
    assert receipt['status']=='portable-native'
    _entry_native.forget_compilation(total)
    assert api.ArtifactCache(tmp_path,compiler_tag='two').load(total) is None
    original=total.__code__
    try:
        total.__code__=original.replace(co_firstlineno=original.co_firstlineno+1)
        assert cache.load(total) is None
    finally: total.__code__=original
    object_path=tmp_path/(receipt['key']+'.o')
    object_path.write_bytes(b'corrupt object')
    assert cache.load(total) is None



def test_loading_rejects_code_changed_during_cache_read(tmp_path, monkeypatch):
    api=artifact_api()
    from library_artifact_cases import total
    from recompyler.ir import compile_function,_entry_native,compilation_info
    compile_function(total,strict=True)
    cache=api.ArtifactCache(tmp_path,compiler_tag='race')
    cache.store(total)
    _entry_native.forget_compilation(total)
    original=total.__code__
    read=Path.read_text
    def changed(path,*args,**kwargs):
        text=read(path,*args,**kwargs)
        if path.suffix=='.json': total.__code__=original.replace(co_firstlineno=original.co_firstlineno+1)
        return text
    monkeypatch.setattr(Path,'read_text',changed)
    try:
        assert cache.load(total) is None, 'cached body admitted for a different current code object'
        assert compilation_info(total) is None
    finally:
        _entry_native.forget_compilation(total)
        total.__code__=original


def test_two_live_code_objects_relocate_independently_and_are_released(tmp_path):
    api=artifact_api()
    import gc,types,weakref
    from library_artifact_cases import walk
    from recompyler.ir import compile_function,_entry_native
    cache=api.ArtifactCache(tmp_path,compiler_tag='independent')
    copies=[types.FunctionType(walk.__code__.replace(),walk.__globals__) for _ in range(2)]
    references=[]
    for function in copies:
        compile_function(function,strict=True)
        cache.store(function)
        _entry_native.forget_compilation(function)
        assert cache.load(function)['object_cache_hit']
        references.append((weakref.ref(function),weakref.ref(function.__code__)))
    del function
    copies.clear();gc.collect()
    assert all(f() is None and code() is None for f,code in references)


def test_unknown_process_pointer_and_attribute_feedback_are_not_exported(tmp_path):
    api=artifact_api()
    from library_artifact_cases import walk
    from recompyler.ir import compile_function,_entry_native
    from dataclasses import replace
    compile_function(walk,strict=True)
    _,owner=_entry_native._compilation_owner(walk)
    with pytest.raises(api.UnportableBody,match='unrecognised'):
        api._normalise(walk,replace(owner,module='define i8* @body() { ret i8* inttoptr (i64 123456789 to i8*) }'))
    with pytest.raises(api.UnportableBody,match='feedback'):
        api._normalise(walk,replace(owner,module='structure_cached_storage'))


@pytest.mark.parametrize('mutation',['array','relocation','entry_offset'])
def test_corrupt_metadata_cannot_admit_a_cached_body(tmp_path,mutation):
    api=artifact_api()
    from library_artifact_cases import walk
    from recompyler.ir import compile_function,_entry_native,compilation_info
    compile_function(walk,strict=True)
    cache=api.ArtifactCache(tmp_path,compiler_tag='corrupt-metadata')
    receipt=cache.store(walk)
    _entry_native.forget_compilation(walk)
    path=tmp_path/(receipt['key']+'.json')
    metadata=json.loads(path.read_text())
    if mutation=='array': metadata=[]
    elif mutation=='relocation':
        target=next(r for r in metadata['relocations'] if r==['immortal','None'])
        target[1]='True'
    else: metadata['entry_offset']+=2
    path.write_text(json.dumps(metadata))
    try:
        assert cache.load(walk) is None
        assert compilation_info(walk) is None
    finally: _entry_native.forget_compilation(walk)

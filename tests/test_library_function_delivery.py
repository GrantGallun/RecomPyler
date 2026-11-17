"""Factory results use the same cache policy and weak installed-handle inventory.

Numeric times below are policy fixtures, not benchmark evidence.
"""
import gc
import weakref
from types import SimpleNamespace
import pytest
from recompyler.libraries.cache import DecisionCache
from recompyler.libraries.hook import LibrarySession


def factory():
    def target(value):return value
    return target


def prepared_session(fn,tmp_path,*,calls=100,native_ns=5,verified=True):
    from test_program_admission import observations,artifact,prediction
    from recompyler.libraries.admission import member_identity
    cache=DecisionCache(tmp_path/'cache',compiler_tag='policy-fixture')
    members=[dict(member_identity(fn,'policy-fixture'),entry='entry0')]
    samples=observations(members,native=native_ns,stock=10)
    if not verified:samples[0]['recompyler']['digest']='e'*64
    cache.record_program('a'*64,members=members,observations=samples,
        native_entries={members[0]['identity']:int(calls>=100)},artifact=artifact(tmp_path,stamp='policy-fixture'),prediction=prediction())
    return LibrarySession((fn.__module__,),cache,False,program_context='a'*64)


def test_actual_factory_function_uses_existing_policy(tmp_path,monkeypatch):
    import recompyler.ir as ir
    fn=factory();session=prepared_session(fn,tmp_path);seen=[]
    handle=SimpleNamespace(active=True,close=lambda:None)
    monkeypatch.setattr(ir,'compilation_info',lambda function:None)
    def install(function,path,entry):
        seen.append(id(function))
        return handle
    from recompyler import _rploader
    monkeypatch.setattr(_rploader,'attach',install)
    try:
        assert session.process_function(fn) is fn
        assert session.process_function(fn) is fn
        assert seen==[id(fn)] and session.report['installed']==1
        count,identities=session.installation_snapshot()
        assert count==1 and len(identities)==1 and fn.__qualname__ in identities[0]
        handle.active=False
        assert session.installation_snapshot()==(0,[])
    finally:session.close()


@pytest.mark.parametrize('options',[dict(calls=99),dict(native_ns=11),dict(verified=False)])
def test_factory_activation_does_not_bypass_measurements(tmp_path,monkeypatch,options):
    fn=factory();session=prepared_session(fn,tmp_path,**options)
    monkeypatch.setattr(session,'_install_artifact',lambda *args:pytest.fail('unmeasured installation'))
    try:
        assert session.process_function(fn) is fn
        assert session.installation_snapshot()==(0,[])
    finally:session.close()


def test_factory_inventory_does_not_extend_function_lifetime(tmp_path,monkeypatch):
    import recompyler.ir as ir
    fn=factory();reference=weakref.ref(fn);session=prepared_session(fn,tmp_path)
    monkeypatch.setattr(ir,'compilation_info',lambda function:None)
    handle=SimpleNamespace(active=True,close=lambda:None)
    from recompyler import _rploader
    monkeypatch.setattr(_rploader,'attach',lambda function,path,entry:handle)
    try:
        session.process_function(fn)
        del fn;gc.collect()
        assert reference() is None
        assert session.installation_snapshot()==(0,[])
    finally:session.close()


def test_closed_session_does_not_touch_a_factory_result(tmp_path,monkeypatch):
    fn=factory();session=prepared_session(fn,tmp_path)
    session.close()
    monkeypatch.setattr(session.cache,'receipt',lambda *args:pytest.fail('closed session read cache'))
    assert session.process_function(fn) is fn


def test_cold_factory_registration_and_snapshot_import_no_compiler(tmp_path,monkeypatch):
    import builtins
    fn=factory();session=LibrarySession((fn.__module__,),DecisionCache(tmp_path),False)
    original=builtins.__import__
    def guarded(name,*args,**kwargs):
        if name.startswith(('recompyler.ir','llvmlite','numpy','numba')):
            raise AssertionError('compiler import on cold function delivery: '+name)
        return original(name,*args,**kwargs)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(builtins,'__import__',guarded)
            assert session.process_function(fn) is fn
            assert session.installation_snapshot()==(0,[])
    finally:session.close()


def test_active_inventory_imports_no_compiler(tmp_path,monkeypatch):
    import builtins
    fn=factory();session=LibrarySession((fn.__module__,),DecisionCache(tmp_path),False)
    handle=SimpleNamespace(active=True,close=lambda:None)
    session.installations[fn]=handle
    original=builtins.__import__
    def guarded(name,*args,**kwargs):
        if name.startswith(('recompyler.ir','llvmlite','numpy','numba')):
            raise AssertionError('compiler import in installed-handle snapshot: '+name)
        return original(name,*args,**kwargs)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(builtins,'__import__',guarded)
            count,identities=session.installation_snapshot()
            assert count==len(identities)==1
    finally:session.close()


def test_cached_factory_function_installs_in_fresh_process(tmp_path):
    import importlib.util
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    from recompyler.ir import compile_function
    from recompyler.libraries.artifacts import ArtifactCache
    source=tmp_path/'factory_source.py'
    source.write_text('def factory():\n    def target(value): return value\n    return target\n')
    spec=importlib.util.spec_from_file_location('_factory_source_fixture',source)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    fn=module.factory();compile_function(fn,strict=True)
    cache=DecisionCache(tmp_path/'cache',compiler_tag='policy-fixture')
    artifact=ArtifactCache(cache.directory/'native',compiler_tag=cache.compiler_tag).store(fn)
    cache.record(fn,calls=100,cpython_ns=10,native_ns=5,verified=True,
                 artifact_digest=artifact['object_digest'],artifact_manifest_digest=artifact['manifest_digest'])
    child=tmp_path/'load_factory.py'
    child.write_text('''import gc,importlib.util,json,sys,weakref
from pathlib import Path
from recompyler.libraries.cache import DecisionCache
from recompyler.libraries.hook import LibrarySession
from recompyler.ir import compiler,lower_llvm
root=Path(sys.argv[1])
spec=importlib.util.spec_from_file_location('_factory_source_fixture',root/'factory_source.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
fn=module.factory();reference=weakref.ref(fn)
def forbidden(*args,**kwargs):raise AssertionError('compilation during factory cache delivery')
compiler.compile_function=forbidden;lower_llvm.lower=forbidden
session=LibrarySession((fn.__module__,),DecisionCache(root/'cache',compiler_tag='policy-fixture'),False)
try:
 assert session.process_function(fn) is fn
 assert session.report['installed']==0,session.report
 token=object();assert fn(token) is token
 assert session.installation_snapshot()[0]==0
 del fn;gc.collect()
 assert reference() is None
 assert session.installation_snapshot()==(0,[])
 print(json.dumps(dict(installed_before_gc=0,source_released=True,compiled_during_load=False)))
finally:session.close()
''')
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
    result=subprocess.run([sys.executable,str(child),str(tmp_path)],env=env,capture_output=True,text=True,
                          creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert json.loads(result.stdout.splitlines()[-1])==dict(installed_before_gc=0,source_released=True,compiled_during_load=False)

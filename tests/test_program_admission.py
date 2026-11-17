"""S108 whole-program evidence and exact membership; no micro-only defaults."""
import hashlib
import sys
from pathlib import Path
import pytest
from recompyler.libraries.cache import DecisionCache,function_identity


def target(value):return value+1


def member(function=target,stamp='test'):
    from recompyler.libraries.admission import member_identity
    return dict(member_identity(function,stamp),entry='entry0')


def observations(members,*,native=1,stock=2,digest='d'*64):
    rows=[]
    for pair in range(3):
        row={}
        for index,engine in enumerate(('cpython_off','cpython_on','recompyler')):
            row[engine]=dict(status='ok',seconds=native if engine=='recompyler' else stock,digest=digest,
                pid=pair*3+index+1,process_nonce=('%064x'%(pair*3+index+1)),
                installed=len(members) if engine=='recompyler' else 0,installed_ids=[m['identity'] for m in members] if engine=='recompyler' else [])
        for observed in row.values():
            observed['time_account']=dict(whole_seconds=observed['seconds'],seconds={'other':observed['seconds']},
                unexplained_fraction=0,method='deterministic policy fixture; not measured evidence')
            observed['counters']=dict(compile_calls_after_bootstrap=0)
        rows.append(row)
    return rows


def prediction():
    return dict(native_work_saved_seconds=1,crossings=1,crossing_toll_seconds=0,load_seconds=0,basis='independent deterministic policy fixture; not timing evidence')


def artifact(tmp_path,stamp='test'):
    path=tmp_path/'program.dll';path.write_bytes(b'linked-native-artifact')
    return dict(kind='native-dll',path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),runtime_stamp=stamp)


def test_micro_receipt_alone_never_enables_default(tmp_path):
    cache=DecisionCache(tmp_path,compiler_tag='test')
    cache.record(target,calls=1000,cpython_ns=20,native_ns=1,verified=True,artifact_digest='f'*64)
    assert not cache.eligible(target)


def test_whole_program_receipt_authorizes_only_exact_context_and_member(tmp_path):
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test');members=[member()]
    row=cache.record_program('a'*64,members=members,observations=observations(members),native_entries={members[0]['identity']:1},artifact=artifact(tmp_path),prediction=prediction())
    assert row['accepted'] is True
    assert cache.eligible(target,program_context='a'*64)
    assert not cache.eligible(target,program_context='b'*64)
    assert not DecisionCache(cache.directory,compiler_tag='changed').eligible(target,program_context='a'*64)


@pytest.mark.parametrize('native,stock',[(2,1),(1,1),(1,1.05)])
def test_slower_equal_and_noise_level_sets_never_authorize(tmp_path,native,stock):
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test');members=[member()]
    row=cache.record_program('a'*64,members=members,observations=observations(members,native=native,stock=stock),native_entries={members[0]['identity']:1},artifact=artifact(tmp_path),prediction=prediction())
    assert not row['accepted'] and cache.program_receipt('a'*64) is None


def test_changed_output_wrong_membership_and_no_native_hits_decline(tmp_path):
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test');members=[member()];binary=artifact(tmp_path)
    samples=observations(members);samples[0]['recompyler']['digest']='e'*64
    row=cache.record_program('a'*64,members=members,observations=samples,native_entries={members[0]['identity']:1},artifact=binary,prediction=prediction())
    assert not row['accepted']
    samples=observations(members);samples[1]['recompyler']['installed_ids']=[]
    assert not cache.record_program('a'*64,members=members,observations=samples,native_entries={members[0]['identity']:1},artifact=binary,prediction=prediction())['accepted']
    assert not cache.record_program('a'*64,members=members,observations=observations(members),native_entries={},artifact=binary,prediction=prediction())['accepted']


def test_program_receipt_binds_actual_DLL_and_rejects_missing_processes(tmp_path):
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test');members=[member()];binary=artifact(tmp_path)
    with pytest.raises(ValueError,match='three'):
        cache.record_program('a'*64,members=members,observations=observations(members)[:2],native_entries={members[0]['identity']:1},artifact=binary,prediction=prediction())
    cache.record_program('a'*64,members=members,observations=observations(members),native_entries={members[0]['identity']:1},artifact=binary,prediction=prediction())
    Path(binary['path']).write_bytes(b'replaced')
    assert cache.program_receipt('a'*64) is None


def test_script_context_changes_with_source_or_arguments(tmp_path):
    from recompyler.libraries.admission import script_context
    path=tmp_path/'app.py';path.write_text('print(1)\n')
    first=script_context(path,['one'])
    assert first!=script_context(path,['two'])
    path.write_text('print(2)\n')
    assert first!=script_context(path,['one'])


def test_default_session_ignores_micro_only_receipt(tmp_path,monkeypatch):
    from recompyler.libraries.hook import LibrarySession
    cache=DecisionCache(tmp_path,compiler_tag='test')
    cache.record(target,calls=1000,cpython_ns=20,native_ns=1,verified=True,
                 artifact_digest='a'*64,artifact_manifest_digest='b'*64)
    session=LibrarySession((target.__module__,),cache,False)
    monkeypatch.setattr(session,'_install_artifact',lambda *args:pytest.fail('micro receipt authorized default'))
    try:
        session.process_function(target)
        assert session.report['eligible']==session.report['installed']==0
    finally:session.close()


def test_program_session_uses_DLL_without_compiler_and_keeps_weak_inventory(tmp_path,monkeypatch):
    import gc,weakref
    from types import SimpleNamespace
    from recompyler import _rploader
    from recompyler.libraries.hook import LibrarySession
    def function(value):return value
    members=[member(function)];binary=artifact(tmp_path)
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test')
    cache.record_program('a'*64,members=members,observations=observations(members),
        native_entries={members[0]['identity']:1},artifact=binary,prediction=prediction())
    seen=[];handle=SimpleNamespace(active=True,close=lambda:None)
    def attach(fn,path,entry):
        seen.append((id(fn),path,entry));return handle
    monkeypatch.setattr(_rploader,'attach',attach)
    session=LibrarySession((function.__module__,),cache,False,program_context='a'*64)
    try:
        assert session.process_function(function) is function
        session.process_function(function)
        assert len(seen)==1 and seen[0][2]=='entry0'
        assert session.installation_snapshot()[0]==1
        reference=weakref.ref(function);del function;gc.collect()
        assert reference() is None and session.installation_snapshot()==(0,[])
    finally:session.close()


def test_member_change_invalidates_the_whole_set_before_first_attach(tmp_path,monkeypatch):
    from recompyler.libraries.admission import member_identity
    from recompyler.libraries.hook import LibrarySession
    from recompyler import _rploader
    import importlib.util
    source=tmp_path/'member_source.py';source.write_text('def f(x):return x\ndef g(x):return x\n')
    spec=importlib.util.spec_from_file_location('member_source',source)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    members=[dict(member_identity(fn,'test'),entry=name) for name,fn in [('f',module.f),('g',module.g)]]
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test')
    cache.record_program('a'*64,members=members,observations=observations(members),
        native_entries={m['identity']:1 for m in members},artifact=artifact(tmp_path),prediction=prediction())
    source.write_text('def f(x):return x\ndef g(x):return 0\n')
    monkeypatch.setattr(_rploader,'attach',lambda *args:pytest.fail('stale partial set installed'))
    session=LibrarySession(('member_source',),cache,False,program_context='a'*64)
    try:
        session.process_function(module.f)
        assert session.installation_snapshot()==(0,[])
    finally:session.close()


def test_actual_linked_DLL_default_policy_in_fresh_process(tmp_path):
    # The numeric observations are policy fixtures, never claimed speed evidence.
    import importlib.util,os,subprocess,json
    from recompyler import _rploader
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.libraries.native_dll import build_native_dll
    from recompyler.libraries.admission import member_identity
    source=tmp_path/'approved_fixture.py';source.write_text('def identity(value):return value\n')
    spec=importlib.util.spec_from_file_location('approved_fixture',source)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    native=build_native_dll({'identity':(module.identity,prepare_frameless(module.identity))},tmp_path/'actual.dll')
    stamp=_rploader.build_stamp()
    members=[dict(member_identity(module.identity,stamp),entry='identity')]
    binary=dict(kind='native-dll',path=native['path'],sha256=native['object_digest'],runtime_stamp=stamp)
    cache=DecisionCache(tmp_path/'cache')
    cache.record_program('a'*64,members=members,observations=observations(members),native_entries={members[0]['identity']:1},artifact=binary,prediction=prediction())
    script="""import sys,importlib.util,gc,weakref,json
from pathlib import Path
root=Path(sys.argv[1])
spec=importlib.util.spec_from_file_location('approved_fixture',root/'approved_fixture.py')
module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name not in ('recompyler.ir','recompyler.ir.compiler','recompyler.ir.lower_llvm','recompyler.heap','recompyler.lift'),name
  assert name.split('.')[0] not in ('numba','llvmlite','numpy','setuptools','platform','sysconfig','tempfile','statistics'),name
sys.meta_path.insert(0,Block())
from recompyler import enable,disable
compiles=[]
def audit(event,args):
 if event=='compile':compiles.append(args[1])
sys.addaudithook(audit)
session=enable(cache_dir=root/'cache',program_context='a'*64)
assert not compiles,compiles
assert session.installation_snapshot()[0]==1,session.report
value=object();assert module.identity(value) is value
reference=weakref.ref(module.identity);del module.identity;gc.collect()
assert reference() is None and session.installation_snapshot()==(0,[])
disable()
print(json.dumps(dict(installed=1,released=True)))
"""
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
    result=subprocess.run([sys.executable,'-c',script,str(tmp_path)],env=env,text=True,capture_output=True,timeout=30,
        creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert json.loads(result.stdout.splitlines()[-1])==dict(installed=1,released=True)


@pytest.mark.parametrize('prediction',[None,dict(native_work_saved_seconds=0.1,crossings=100,crossing_toll_seconds=0.01,load_seconds=0.1,basis='independent fixture profile')])
def test_faster_wall_clock_cannot_override_missing_or_losing_prediction(tmp_path,prediction):
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test');members=[member()]
    row=cache.record_program('a'*64,members=members,observations=observations(members),
        native_entries={members[0]['identity']:1},artifact=artifact(tmp_path),prediction=prediction)
    assert not row['accepted'] and not row['prediction_agrees']
    assert cache.program_receipt('a'*64) is None



def test_partial_native_attachment_failure_retires_the_set(tmp_path,monkeypatch):
    from recompyler import _rploader
    from recompyler.libraries.hook import LibrarySession
    from types import SimpleNamespace
    def first(value):return value
    def second(value):return value
    members=[dict(member(first),entry='first'),dict(member(second),entry='second')]
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test')
    cache.record_program('a'*64,members=members,observations=observations(members),
        native_entries={m['identity']:1 for m in members},artifact=artifact(tmp_path),prediction=prediction())
    handle=SimpleNamespace(active=True)
    handle.close=lambda:setattr(handle,'active',False)
    monkeypatch.setattr(_rploader,'attach',lambda fn,path,entry:handle if entry=='first' else None)
    session=LibrarySession((first.__module__,),cache,False,program_context='a'*64)
    try:
        session.process_function(first)
        assert session.installation_snapshot()==(0,[]), 'incomplete group became active'
        session.process_function(second)
        assert not handle.active and session.installation_snapshot()==(0,[])
        session.process_function(first)
        assert session.installation_snapshot()==(0,[])
    finally:session.close()


@pytest.mark.parametrize('change',['missing','code','collected'])
def test_group_waits_for_all_original_live_functions(tmp_path,monkeypatch,change):
    import gc,types,weakref
    from recompyler import _rploader
    from recompyler.libraries.hook import LibrarySession
    first=types.FunctionType(target.__code__,globals(),target.__name__)
    first.__qualname__='first'
    second=types.FunctionType(target.__code__,globals(),target.__name__)
    second.__qualname__='second'
    members=[dict(member(first),entry='first'),dict(member(second),entry='second')]
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test')
    cache.record_program('a'*64,members=members,observations=observations(members),
        native_entries={m['identity']:1 for m in members},artifact=artifact(tmp_path),prediction=prediction())
    monkeypatch.setattr(_rploader,'attach',lambda *args:pytest.fail('incomplete or changed set attached'))
    session=LibrarySession((first.__module__,),cache,False,program_context='a'*64)
    try:
        session.process_function(first)
        if change=='code':first.__code__=first.__code__.replace(co_consts=(None,2))
        if change=='collected':
            reference=weakref.ref(first);del first;gc.collect()
            assert reference() is None,'pending inventory retained a source function'
        if change!='missing':session.process_function(second)
        assert session.installation_snapshot()==(0,[])
    finally:session.close()


@pytest.mark.parametrize('defect',['missing','bad-sum','compiled'])
def test_wall_clock_and_prediction_need_a_valid_cached_time_account(tmp_path,defect):
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test');members=[member()]
    samples=observations(members)
    for sample in samples:
        row=sample['recompyler']
        if defect=='missing':row.pop('time_account',None)
        elif defect=='bad-sum':row['time_account']=dict(whole_seconds=row['seconds'],seconds={'other':0})
        else:row['counters']['compile_calls_after_bootstrap']=1
    row=cache.record_program('a'*64,members=members,observations=samples,
        native_entries={members[0]['identity']:1},artifact=artifact(tmp_path),prediction=prediction())
    assert not row['accepted']


def test_cached_source_rule_preserves_legitimate_dynamic_compile_counts(tmp_path):
    cache=DecisionCache(tmp_path/'cache',compiler_tag='test');members=[member()]
    samples=observations(members)
    for sample in samples:
        for row in sample.values():
            row['counters'].update(compile_calls_after_bootstrap=18,compile_source_calls_after_bootstrap=0)
    result=cache.record_program('a'*64,members=members,observations=samples,
        native_entries={members[0]['identity']:1},artifact=artifact(tmp_path),prediction=prediction())
    assert result['accepted'] and result['cached_compile_free']

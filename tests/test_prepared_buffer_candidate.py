"""Explicit sealed buffer candidates share the canonical observation worker."""
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest


def fixture(tmp_path,monkeypatch):
    from bench.libs import prepared_worker as worker
    def function():return [[1.0]]
    calls=[]
    fake=SimpleNamespace(code_digest=lambda code:b'c'*32,
        load_heap_kernel=lambda *args:calls.append(args) or (lambda:[[1.0]]))
    import recompyler
    monkeypatch.setattr(recompyler,'_rploader',fake)
    monkeypatch.setitem(sys.modules,'recompyler._rploader',fake)
    dll=tmp_path/'kernel.dll';dll.write_bytes(b'opaque existing image')
    report=dict(path=str(dll),object_digest=hashlib.sha256(dll.read_bytes()).hexdigest(),
        buffer_kernels={'body':dict(source_digest='ab'*32,result_schema_code='LLf')})
    data=worker.buffer_candidate_manifest(function,report,name='nbody',split='train',symbol='body',directory=tmp_path)
    path=tmp_path/'buffer-candidate.json';path.write_text(json.dumps(data))
    return worker,function,path,calls,data


def test_buffer_manifest_routes_to_C_loader_without_heap_or_hook(tmp_path,monkeypatch):
    worker,function,path,calls,data=fixture(tmp_path,monkeypatch)
    for name in ('recompyler.heap','recompyler._prepared','recompyler.libraries.hook'):
        monkeypatch.setitem(sys.modules,name,None)
    candidate=worker.load_candidate(function,path,name='nbody',split='train')
    assert candidate()==[[1.0]] and candidate()==[[1.0]]
    assert len(calls)==1 and calls[0]==(str(tmp_path/'kernel.dll'),'body',bytes.fromhex('ab'*32))
    snapshot=worker.candidate_snapshot(candidate)
    assert snapshot['installed']==0 and snapshot['installed_ids']==[]
    assert snapshot['candidate_invocations']==2
    assert snapshot['candidate_native_calls'] is None
    assert snapshot['delivery_mode']=='raw-buffer-cache'


@pytest.mark.parametrize('mutation',['name','split','code','dll','source_digest','symbol','schema','escape','missing'])
def test_buffer_candidate_rejects_mismatched_manifest_before_OS_load(tmp_path,monkeypatch,mutation):
    worker,function,path,calls,data=fixture(tmp_path,monkeypatch)
    if mutation=='name':data['name']='other'
    elif mutation=='split':data['split']='cpu'
    elif mutation=='code':data['code_digest']='00'*32
    elif mutation=='dll':(tmp_path/'kernel.dll').write_bytes(b'changed')
    elif mutation=='source_digest':data['source_digest']='not hex'
    elif mutation=='symbol':data['symbol']='bad symbol'
    elif mutation=='schema':data['schema_version']=True
    elif mutation=='escape':data['artifact']['file']='../outside.dll'
    else:(tmp_path/'kernel.dll').unlink()
    path.write_text(json.dumps(data))
    with pytest.raises((ValueError,OSError)):worker.load_candidate(function,path,name='nbody',split='train')
    assert calls==[]


def test_native_loader_refusal_is_not_python_fallback(tmp_path,monkeypatch):
    worker,function,path,calls,data=fixture(tmp_path,monkeypatch)
    sys.modules['recompyler._rploader'].load_heap_kernel=lambda *args:None
    with pytest.raises(ValueError,match='unavailable'):worker.load_candidate(function,path,name='nbody',split='train')


def test_actual_nbody_sealed_candidate_runs_in_fresh_C_only_worker(tmp_path):
    import os
    import subprocess
    import textwrap
    from bench.libs.programs import manifest
    from bench.libs.workloads import output_digest
    from bench.libs.prepared_worker import buffer_candidate_manifest
    from recompyler import heap
    from recompyler.ir.heap_buffers import lower_heap_program
    from recompyler.libraries.native_dll import build_native_dll
    function=manifest('train')['nbody'].prepare()
    class SourceOnly(dict):
        def __bool__(self):return True
        def get(self,*args):return True
    program=heap._Program(function);program.compile(SourceOnly())
    kernel=lower_heap_program(program)
    report=build_native_dll({},tmp_path/'program.dll',buffer_kernels=(kernel,))
    data=buffer_candidate_manifest(function,report,name='nbody',split='train',symbol=kernel.symbol,directory=tmp_path)
    (tmp_path/'buffer-candidate.json').write_text(json.dumps(data))
    expected=output_digest(function())
    script=textwrap.dedent("""
        import os,runpy,sys
        forbidden={'numpy','numba','llvmlite','recompyler.heap','recompyler.lift','recompyler.ir','recompyler._prepared','recompyler.libraries'}
        class Block:
            def find_spec(self,name,path=None,target=None):
                assert not any(name==prefix or name.startswith(prefix+'.') for prefix in forbidden),name
        sys.meta_path.insert(0,Block())
        sys.argv=['prepared_worker','nbody','--engine','recompyler','--split','train','--repeats','3']
        runpy.run_module('bench.libs.prepared_worker',run_name='__main__')
    """)
    root=Path(__file__).resolve().parents[1]
    environment=dict(os.environ,RECOMPYLER_FULL_CACHE=str(tmp_path),PYTHON_JIT='1',
        PYTHONPATH=os.pathsep.join([str(root/'src'),str(root)]))
    result=subprocess.run([sys.executable,'-c',script],cwd=root,env=environment,capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stderr
    row=json.loads(result.stdout.splitlines()[-1])
    assert row['status']=='ok' and row['digest']==expected
    assert row['installed']==0 and row['candidate_invocations']==3
    assert row['candidate_native_calls'] is None
    assert row['counters']['loader']['buffer_kernel_calls']>=3
    assert row['counters']['boundary_crossings'] is None
    assert row['exit_resources']['status']=='ok'
    assert row['delivery_mode']=='raw-buffer-cache' and row['runtime_native_compilations'] is None

    from bench.libs.shared_harness import observe
    observed=observe('nbody','recompyler',repeats=3,split='train',
        worker_module='bench.libs.prepared_worker',prepared_cache=tmp_path)
    assert observed['status']=='ok',observed
    assert observed['digest']==expected and observed['installed']==0
    assert observed['time_account']['sum_error_fraction']<1e-12
    assert observed['time_account']['seconds']['native_work'] is None
    assert observed['counters']['loader']['buffer_kernel_calls']>=3
    assert observed['exit_resources']['status']=='ok'


def test_raw_snapshot_does_not_invent_total_runtime_compilation_count():
    from bench.libs.prepared_worker import BufferCandidate,candidate_snapshot
    row=candidate_snapshot(BufferCandidate(lambda:[[1.0]]))
    assert row['runtime_native_compilations'] is None
    assert row['candidate_load_native_compilations']==0
    assert row['delivery_mode']=='raw-buffer-cache'


def test_explicit_missing_candidate_fails_before_source_preparation(tmp_path,monkeypatch):
    from bench.libs import prepared_worker as worker
    monkeypatch.setenv('RECOMPYLER_FULL_CACHE',str(tmp_path))
    monkeypatch.setattr(sys,'argv',['prepared_worker','nbody','--engine','recompyler','--split','train'])
    prepared=[]
    monkeypatch.setattr(worker,'manifest',lambda split:{'nbody':SimpleNamespace(package='bench',prepare=lambda:prepared.append(1))})
    with pytest.raises(ValueError,match='candidate.*missing'):worker.main()
    assert prepared==[]

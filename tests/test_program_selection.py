"""Selection fixtures exercise set policy, not real benchmark gains."""
from recompyler.libraries.measure import choose_set


def test_set_bisection_keeps_only_a_verified_whole_program_winner():
    seen=[]
    def measure(members):
        names=tuple(members);seen.append(names)
        return dict(accepted=('bad' not in names and bool(names)),score=len(names))
    kept,report=choose_set(['good1','bad','good2'],measure)
    assert kept==['good1','good2'] and report['accepted']
    assert ('good1','bad','good2') in seen and ('good1','good2') in seen


def test_individually_good_sets_are_not_combined_without_measurement():
    def measure(members):return dict(accepted=len(members)==1,score=1)
    kept,report=choose_set(['one','two'],measure)
    assert len(kept)==1 and report['accepted']


def test_no_gain_and_wrong_results_leave_no_default_set():
    kept,report=choose_set(['one','two'],lambda members:dict(accepted=False,score=0))
    assert kept==[] and report is None



def test_measured_trial_does_not_publish_a_slower_default(tmp_path,monkeypatch):
    # Deterministic orchestration fixtures, never benchmark timing evidence.
    from bench.libs import admit,bytecode_cache
    from recompyler.libraries.cache import DecisionCache
    from recompyler import _rploader
    from test_program_admission import artifact,member,prediction
    import json
    monkeypatch.setattr(admit,'benchmark_context',lambda *args:'a'*64)
    monkeypatch.setattr(bytecode_cache,'prepare',lambda *args,**kw:dict(label='fixture'))
    members=[member(stamp=_rploader.build_stamp())]
    binary=artifact(tmp_path,stamp=_rploader.build_stamp())
    serial=0
    def observe(name,engine,**kwargs):
        nonlocal serial
        serial+=1
        args=kwargs.get('worker_arguments',[])
        trial='--admission-spec' in args
        proof='--native-proof' in args
        # Trial wins. The actual default path loses and must revoke everything.
        seconds=2 if engine!='recompyler' else (1 if trial else 3)
        return dict(status='ok',seconds=seconds,digest='d'*64,process_nonce='%064x'%serial,
            installed=len(members) if engine=='recompyler' else 0,
            installed_ids=[m['identity'] for m in members] if engine=='recompyler' else [],
            native_entries={members[0]['identity']:1} if proof else {},
            counters=dict(compile_calls_after_bootstrap=0),
            exit_resources=dict(private_bytes=10485760,page_faults=1000,os_threads=1,python_modules=100),
            time_account=dict(whole_seconds=seconds,seconds={'other':seconds},sum_error_fraction=0,unexplained_fraction=0))
    monkeypatch.setattr(admit,'observe',observe)
    from bench.libs import account
    account_options=[]
    def default_accounts(*args,**kwargs):
        account_options.append(kwargs)
        return dict(name='nbody',concurrent_tests_before=[],concurrent_tests_after=[],concurrent_tests_observed=[],samples=[{engine:observe('fixture',engine,worker_arguments=kwargs.get('worker_arguments',())) for engine in ('cpython_off','cpython_on','recompyler')} for _ in range(3)],diagnostics={})
    monkeypatch.setattr(account,'run_accounts',default_accounts)
    cache=tmp_path/'cache'
    report=admit.measure_program('nbody','cpu',cache,dict(members=members,artifact=binary,proof_artifact=binary,predictions={members[0]['identity']:prediction()}),
        lock=tmp_path/'TIMING.lock',ledger=tmp_path/'ledger.md',cache_state='cold')
    assert account_options[0]['cache_state']=='cold' and account_options[0]['library_cache'] is None
    assert account_options[1]['cache_state']=='warm' and 'worker_arguments' not in account_options[1]
    assert report['default_cache_state']=='warm'
    assert report['status']=='default-validation-declined' and report['installed_default']==0
    assert DecisionCache(cache).program_receipt('a'*64) is None
    assert _rploader.approved_modules(cache/'approved.rpi')==()
    assert _rploader.approved_modules(cache/'validation-cache'/'approved.rpi')==()


def test_preparation_records_canonical_declines_without_crashing(tmp_path,monkeypatch):
    from bench.libs import admit
    from bench.libs.workloads import Workload
    from recompyler.ir import frameless
    case = Workload('fixture', 'not_a_loaded_package', lambda: lambda: None, repeats=1)
    monkeypatch.setattr(admit, 'manifest', lambda split: {'fixture': case})
    monkeypatch.setattr(frameless,'prepare_frameless',lambda fn:None)
    row=admit.prepare_program('fixture','cpu',tmp_path)
    assert row['status']=='no-portable-candidates' and not row['members']
    assert row['declined'][0]['reason']=='canonical frameless admission declined'

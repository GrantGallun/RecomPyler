"""Automatic accounts preserve clock intervals and never invent native time."""
import math
import pytest
from bench.libs.account import stamp_account


def stamps():
    names=('parent_started','worker_entered','counter_ready','main_entered','enable_begin','enable_end',
        'prepare_begin','prepare_end','install_begin','install_end','work_begin','work_end','worker_leaving','parent_ended')
    return {key:float(index) for index,key in enumerate(names)}


def test_account_conserves_whole_and_names_every_phase():
    row=stamp_account(stamps(),installed=0)
    assert sum(value for value in row['seconds'].values() if value is not None)==pytest.approx(13)
    assert row['sum_error_fraction']==0
    assert len(row['exact_phase_seconds'])==13
    assert row['seconds']['interpreter_startup']==1
    assert row['seconds']['our_imports_and_loader']==2
    assert row['unexplained_fraction']==pytest.approx(1/13)
    assert row['work_items']


def test_unknown_native_and_compile_costs_are_null():
    row=stamp_account(stamps(),installed=1)
    for name in ('native_work','guards_and_deopts','boxing_and_allocation','boundary_crossings','compile'):
        assert row['seconds'][name] is None


@pytest.mark.parametrize('invalid',[float('nan'),float('inf'),-1])
def test_bad_clock_boundaries_are_rejected(invalid):
    values=stamps();values['work_end']=invalid
    with pytest.raises(ValueError):stamp_account(values,installed=0)


def test_result_import_diagnostics_do_not_perturb_ratio_processes(tmp_path,monkeypatch):
    from contextlib import contextmanager
    from bench.libs import account
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    calls=[]
    def run_case(*args,**kwargs):
        assert kwargs['importtime'] is False
        return dict(samples=[],name='fixture')
    def observe(name,engine,**kwargs):
        calls.append((engine,kwargs))
        return dict(status='ok',importtime='import time: 5 | 5 | recompyler',counters={})
    @contextmanager
    def locked(*args,**kwargs):yield
    monkeypatch.setattr(account,'run_case',run_case)
    monkeypatch.setattr(account,'observe',observe)
    monkeypatch.setattr(account,'timing_lock',locked)
    row=account.run_accounts('json_encode','libraries',pairs=3,cache_state='cold',library_cache=None,
        folder=tmp_path,lock=tmp_path/'lock',ledger=tmp_path/'ledger')
    assert len(calls)==3 and all(options['importtime'] for engine,options in calls)
    assert row['diagnostics']['cpython_off']['importtime']['ours_self_seconds']==5e-6
    calls.clear()
    account.run_accounts('json_encode','libraries',pairs=3,cache_state='cold',library_cache=None,
        folder=tmp_path,lock=tmp_path/'lock',ledger=tmp_path/'ledger',tier='inner')
    assert calls==[]


def test_worker_uses_loader_events_without_calling_them_program_allocations(monkeypatch):
    import sys
    from types import SimpleNamespace
    from bench.libs.program_worker import loader_counters
    monkeypatch.setitem(sys.modules,'recompyler._rploader',SimpleNamespace(loader_snapshot=lambda:dict(
        schema_version=1,artifact_load_calls=2,artifact_attach_successes=3,arena_backing_allocations=4)))
    row=loader_counters()
    assert row['artifact_load_calls']==2 and row['artifact_attach_successes']==3
    assert 'allocations' not in row and 'boundary_crossings' not in row
    monkeypatch.setitem(sys.modules,'recompyler._rploader',SimpleNamespace())
    assert loader_counters() is None


def test_uninstrumented_process_is_unexplained_instead_of_missing():
    from bench.libs.account import observation_account
    row = dict(status='ok', seconds=2, installed=0)
    observation_account(row, 10., 12.)
    account = row['time_account']
    assert account['whole_seconds'] == 2
    assert account['seconds']['unexplained'] == 2
    assert account['sum_error_fraction'] == 0
    assert account['unexplained_fraction'] == 1
    assert account['work_items']
    assert row['counters']['compile_calls_after_bootstrap'] is None
    assert row['counters']['artifacts_loaded'] is None


def test_warmup_is_disjoint_and_resident_metric_keeps_its_own_account():
    from bench.libs.account import observation_account
    values=stamps()
    values['warmup_begin']=values['install_end']
    values['warmup_end']=values['work_begin']
    row=dict(status='ok',installed=0,phase_stamps=values,work_seconds=1,
        metric='resident work after warmup')
    observation_account(row, 0., 13.)
    assert row['time_account']['whole_seconds']==13
    phases=row['time_account']['exact_phase_seconds']
    assert phases['warmup_begin__warmup_end']==1
    assert row['work_account']['whole_seconds']==1
    assert row['work_account']['scope']=='resident work after warmup; excludes process startup and warmup'


def test_prepared_worker_emits_canonical_counters_and_all_process_stamps(tmp_path):
    from bench.libs.shared_harness import observe
    row=observe('json_encode','recompyler',worker_module='bench.libs.prepared_worker',
        cache_state='warm',library_cache=tmp_path)
    assert row['status']=='ok',row
    assert row['time_account']['sum_error_fraction'] < 1e-12
    assert row['time_account']['exact_phase_seconds']
    assert row['counters']['boundary_crossings']==0
    assert type(row['counters']['compile_calls_after_bootstrap']) is int
    assert row['installed']==0


def test_generic_counter_snapshot_does_not_guess_candidate_native_events():
    from bench.libs.program_worker import counter_snapshot
    row=counter_snapshot(session=None,installed=0,candidate=True)
    assert row['boundary_crossings'] is None
    assert row['guard_checks'] is None
    assert row['deopts_by_reason'] is None
    assert row['artifacts_loaded'] is None


def test_account_command_routes_cpu_scoreboard_through_same_entry(monkeypatch,tmp_path):
    import sys
    from bench.libs import account,scoreboard_runner
    seen=[]
    monkeypatch.setattr(scoreboard_runner,'main',lambda argv=None:seen.append(argv) or 0)
    monkeypatch.setattr(sys,'argv',['account','--split','cpu_scoreboard','--only','nbody',
        '--pypy','existing-pypy.exe','--tier','inner','--output',str(tmp_path/'score.json')])
    assert account.main()==0
    assert '--tier' in seen[0] and seen[0][seen[0].index('--tier')+1]=='inner'
    assert seen[0][seen[0].index('--pypy')+1]=='existing-pypy.exe'


def test_fallback_counts_source_compiles_and_imported_module_diff(tmp_path):
    import subprocess,sys,json,os
    script="""import sys,json
sys.modules['bench.libs._account_native']=None
from bench.libs.program_worker import counter_snapshot
before=counter_snapshot()
compile('x=1','<dynamic>','exec')
compile('x=1','example.py','exec')
sys.modules['recompyler.counter_fixture']=object()
after=counter_snapshot()
print(json.dumps([before,after]))
"""
    result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True,env=dict(os.environ),timeout=30)
    assert result.returncode==0,result.stderr
    before,after=json.loads(result.stdout)
    assert after['compile_calls_after_bootstrap']-before['compile_calls_after_bootstrap']==2
    assert after['compile_source_calls_after_bootstrap']-before['compile_source_calls_after_bootstrap']==1
    assert after['modules_imported_ours']-before['modules_imported_ours']==1
    assert after['modules_imported_stock'] is not None


def test_candidate_account_cannot_report_zero_native_work_from_default_count():
    row=stamp_account(stamps(),installed=0,counters={'boundary_crossings':None})
    assert row['seconds']['native_work'] is None
    assert row['seconds']['guards_and_deopts'] is None


@pytest.mark.parametrize('duration',[0,-1,float('nan'),float('inf')])
def test_unknown_account_rejects_invalid_whole_intervals(duration):
    from bench.libs.account import unexplained_account
    with pytest.raises(ValueError):unexplained_account(duration,'fixture')


@pytest.mark.parametrize('text',['','sampler failed before any imports','import time: self [us] | cumulative | imported package'])
def test_missing_import_diagnostic_is_unknown_not_zero(text):
    from bench.libs.account import import_costs
    costs=import_costs(text)
    assert costs['ours_self_seconds'] is None
    assert costs['stock_self_seconds'] is None


def test_stock_only_import_diagnostic_can_prove_zero_product_imports():
    from bench.libs.account import import_costs
    costs=import_costs('import time: 12 | 12 | json')
    assert costs['ours_self_seconds']==0
    assert costs['stock_self_seconds']==12e-6


@pytest.mark.parametrize('backend',[None,'python'])
def test_lightweight_counter_path_avoids_loading_native_helper(monkeypatch,backend):
    import subprocess,sys,json,os
    script="""import json,sys
from bench.libs.program_worker import counter_snapshot
before=counter_snapshot()
compile('x=1','<dynamic>','exec')
compile('x=1','fixture.py','exec')
after=counter_snapshot()
print(json.dumps(dict(before=before,after=after,native='bench.libs._account_native' in sys.modules)))
"""
    env=dict(os.environ);env.pop('RECOMPYLER_BENCH_COUNTER_BACKEND',None)
    if backend is not None:env['RECOMPYLER_BENCH_COUNTER_BACKEND']=backend
    result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True,env=env,timeout=30)
    assert result.returncode==0,result.stderr
    row=json.loads(result.stdout)
    assert row['native'] is False
    assert row['after']['backend']=='python-audit'
    for name,delta in [('compile_calls_after_bootstrap',2),('compile_source_calls_after_bootstrap',1)]:
        assert row['after'][name]-row['before'][name]==delta


def test_counter_cost_model_includes_bootstrap_and_scales_snapshot():
    from bench.libs.account import counter_cost_model
    sample=dict(status='ok',seconds=.1,phase_stamps={'worker_entered':1.,'counter_ready':1.00002},
        counters=dict(backend='python-audit',audit_events_after_bootstrap=100,compile_calls_after_bootstrap=0,import_events_after_bootstrap=0,modules_total_ours=1,modules_total_stock=199))
    rows=[dict(name='fixture',samples=[{engine:sample for engine in ('cpython_off','cpython_on','recompyler')}])]
    probes=[dict(backend='python-audit',event_tolls=dict(other=1e-7,compile=1e-7,import_=1e-7),
        snapshot_seconds=1e-5,cold_snapshot_seconds=1e-5,modules_total=100,loader=False)]
    result=counter_cost_model(rows,probes)
    assert result['budget_met_by_cost_model'] is True
    assert result['estimates'][0]['modeled_counter_seconds']==pytest.approx(.00005)
    assert result['estimates'][0]['fraction']==pytest.approx(.0005)
    probes[0]['snapshot_seconds']=.01
    assert counter_cost_model(rows,probes)['budget_met_by_cost_model'] is False


def test_counter_cost_model_cannot_certify_missing_processes_or_backends():
    from bench.libs.account import counter_cost_model
    assert counter_cost_model([],[])['budget_met_by_cost_model'] is False
    row=dict(name='fixture',samples=[{engine:dict(status='ok',seconds=1) for engine in ('cpython_off','cpython_on','recompyler')}])
    result=counter_cost_model([row],[])
    assert result['budget_met_by_cost_model'] is False
    assert result['unmodeled_processes']==3


def test_counter_cost_model_weights_actual_compile_and_import_events():
    from bench.libs.account import counter_cost_model
    subject=dict(status='ok',seconds=1,phase_stamps={'worker_entered':1.,'counter_ready':1.},
        counters=dict(backend='python-audit',audit_events_after_bootstrap=100,compile_calls_after_bootstrap=2,
            import_events_after_bootstrap=3,modules_total_ours=0,modules_total_stock=100,loader=None))
    rows=[dict(name='fixture',samples=[{engine:subject for engine in ('cpython_off','cpython_on','recompyler')}])]
    probes=[dict(backend='python-audit',snapshot_seconds=0,cold_snapshot_seconds=0,modules_total=100,loader=False,
        event_tolls=dict(other=1e-8,compile=1e-5,import_=1e-6))]
    result=counter_cost_model(rows,probes)
    assert result['estimates'][0]['modeled_counter_seconds']==pytest.approx(95e-8+2e-5+3e-6)
    subject['counters']['loader']={'schema_version':1}
    assert counter_cost_model(rows,probes)['budget_met_by_cost_model'] is False


def test_aggregate_only_probe_and_cold_snapshot_cannot_certify_budget():
    from bench.libs.account import counter_cost_model
    subject=dict(status='ok',seconds=.1,phase_stamps={'worker_entered':1.,'counter_ready':1.},
        counters=dict(backend='python-audit',audit_events_after_bootstrap=100,compile_calls_after_bootstrap=0,
            import_events_after_bootstrap=0,modules_total_ours=0,modules_total_stock=100,loader=None))
    rows=[dict(name='fixture',samples=[{engine:subject for engine in ('cpython_off','cpython_on','recompyler')}])]
    probe=dict(backend='python-audit',audit_enabled_seconds=1e-7,audit_baseline_seconds=0,
        snapshot_seconds=1e-5,modules_total=100,loader=False)
    assert counter_cost_model(rows,[probe])['budget_met_by_cost_model'] is False
    probe.update(event_tolls=dict(other=1e-7,compile=1e-7,import_=1e-7),cold_snapshot_seconds=.001)
    assert counter_cost_model(rows,[probe])['budget_met_by_cost_model'] is False
    probe['cold_snapshot_seconds']=1e-5
    assert counter_cost_model(rows,[probe])['budget_met_by_cost_model'] is True
    subject['counters'].pop('compile_calls_after_bootstrap')
    assert counter_cost_model(rows,[probe])['budget_met_by_cost_model'] is False


def test_lightweight_snapshot_avoids_per_module_python_generator_calls(monkeypatch):
    import sys
    from bench.libs import program_worker as worker
    monkeypatch.setattr(worker,'_counter',None)
    generator_calls=[]
    def profile(frame,event,arg):
        if event=='call' and frame.f_code.co_filename==worker.counter_snapshot.__code__.co_filename and frame.f_code.co_name=='<genexpr>':
            generator_calls.append(frame.f_code)
    previous=sys.getprofile();sys.setprofile(profile)
    try:row=worker.counter_snapshot()
    finally:sys.setprofile(previous)
    assert row['modules_total_stock']+row['modules_total_ours']>0
    assert not generator_calls


@pytest.mark.parametrize('tier',['inner','result'])
def test_short_program_accounts_forward_pypy_without_importtime(tmp_path,monkeypatch,tier):
    from contextlib import contextmanager
    from bench.libs import account
    calls=[];runs=[]
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    def run_case(*args,**kwargs):
        runs.append(kwargs)
        return dict(name='nbody',samples=[])
    def observe(name,engine,**kwargs):
        calls.append(engine)
        assert engine!='pypy'
        return dict(status='ok',importtime='import time: 1 | 1 | json')
    @contextmanager
    def locked(*args,**kwargs):yield
    monkeypatch.setattr(account,'run_case',run_case)
    monkeypatch.setattr(account,'observe',observe)
    monkeypatch.setattr(account,'timing_lock',locked)
    row=account.run_accounts('nbody','train',pairs=3,cache_state='cold',library_cache=None,
        folder=tmp_path,lock=tmp_path/'lock',ledger=tmp_path/'ledger',tier=tier,pypy=tmp_path/'pypy.exe')
    assert runs[0]['pypy']==tmp_path/'pypy.exe'
    assert runs[0]['importtime'] is False
    assert calls==(list(account.ENGINES) if tier=='result' else [])
    if tier=='result':
        assert row['diagnostics']['pypy']['status']=='unavailable'
        assert row['diagnostics']['pypy']['importtime']['ours_self_seconds'] is None


def test_short_program_account_cli_includes_all_pypy_accounts(tmp_path,monkeypatch):
    import json,sys
    from bench.libs import account
    calls=[]
    sample={engine:dict(status='ok',digest='exact',seconds=13,installed=0,installed_ids=[],
        time_account=stamp_account(stamps(),installed=0),counters={})
        for engine in (*account.ENGINES,'pypy')}
    def run_accounts(*args,**kwargs):
        calls.append(kwargs)
        return dict(name='nbody',status='ok',samples=[sample]*3)
    monkeypatch.setattr(account,'run_accounts',run_accounts)
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    monkeypatch.setattr(account,'workspace',lambda:tmp_path)
    monkeypatch.setattr(account,'source_fingerprint',lambda:'frozen')
    target=tmp_path/'account.json'
    monkeypatch.setattr(sys,'argv',['account','--split','train','--only','nbody','--pypy','existing-pypy.exe',
        '--tier','inner','--output',str(target)])
    assert account.main()==0
    assert calls[0]['pypy'].name=='existing-pypy.exe'
    report=json.loads(target.read_text())
    assert report['headline']['pypy']['workloads']==1
    assert report['account_summary']['accounted_processes']==12


@pytest.mark.parametrize('loads', [0, 6])
def test_generic_candidate_keeps_artifact_count_unknown_with_loader_history(monkeypatch, loads):
    from bench.libs import program_worker as worker
    monkeypatch.setattr(worker, 'loader_counters', lambda: {'artifact_load_calls': loads})
    row = worker.counter_snapshot(session=None, installed=0, candidate=True)
    assert row['artifacts_loaded'] is None
    assert row['loader']['artifact_load_calls'] == loads
    # A normal loader-backed observation retains its exact process total.
    assert worker.counter_snapshot()['artifacts_loaded'] == loads


@pytest.mark.parametrize('candidate', [True, False])
def test_summary_flags_unknown_crossings_for_explicit_and_default_installs(candidate):
    from bench.libs.account import observation_account, summary
    row = dict(status='ok', installed=0 if candidate else 1,
        component={'installed_candidate': 1} if candidate else {},
        counters={'boundary_crossings': None})
    observation_account(row, 0., 1.)
    result = summary([{'samples': [{'recompyler': row}]}], engines=('recompyler',))
    assert result['missing_native_counters'] is True
    assert row['installed'] == (0 if candidate else 1)
    assert row['counters']['boundary_crossings'] is None


@pytest.mark.parametrize('crossings', [0, 200000])
def test_summary_preserves_known_crossing_counts_for_explicit_installs(crossings):
    from bench.libs.account import observation_account, summary
    row = dict(status='ok', installed=0, component={'installed_candidate': 1},
        counters={'boundary_crossings': crossings})
    observation_account(row, 0., 1.)
    result = summary([{'samples': [{'recompyler': row}]}], engines=('recompyler',))
    assert result['missing_native_counters'] is False
    assert row['counters']['boundary_crossings'] == crossings


def test_summary_keeps_missing_worker_counters_unknown_without_install_metadata():
    from bench.libs.account import observation_account, summary
    row = dict(status='ok', installed=0)
    observation_account(row, 0., 1.)
    result = summary([{'samples': [{'recompyler': row}]}], engines=('recompyler',))
    assert result['missing_native_counters'] is True
    assert row['counters']['boundary_crossings'] is None

@pytest.mark.parametrize('rows,status,flagged,unknown', [
    ([], 'unknown', [], []),
    ([dict(name='old')], 'unknown', [], ['old']),
    ([dict(name='partial', concurrent_tests_before=[], concurrent_tests_after=[])],
        'unknown', [], ['partial']),
    ([dict(name='bad', concurrent_tests_before=[], concurrent_tests_after=[],
        concurrent_tests_observed=None)], 'unknown', [], ['bad']),
    ([dict(name='quiet', concurrent_tests_before=[], concurrent_tests_after=[],
        concurrent_tests_observed=[])], 'quiet', [], []),
    ([dict(name='busy', concurrent_tests_observed=[dict(ProcessId=42)]),
      dict(name='old')], 'load-flagged', ['busy'], ['old']),
])
def test_timing_quality_never_treats_missing_or_transient_load_as_quiet(rows,status,flagged,unknown):
    from bench.libs.account import timing_quality
    quality = timing_quality(rows)
    assert quality['status'] == status
    assert quality['flagged_workloads'] == flagged
    assert quality['unknown_workloads'] == unknown

@pytest.mark.parametrize('calls', [1, 4])
def test_raw_kernel_calls_prevent_generic_zero_native_counters_and_time(monkeypatch,calls):
    from bench.libs import program_worker as worker
    from bench.libs.account import summary
    monkeypatch.setattr(worker,'loader_counters',lambda:dict(artifact_load_calls=1,
        buffer_kernel_calls=calls))
    counters=worker.counter_snapshot(session=None,installed=0)
    assert counters['loader']['buffer_kernel_calls']==calls
    assert counters['boundary_crossings'] is None
    assert counters['guard_checks'] is None and counters['deopts_by_reason'] is None
    account=stamp_account(stamps(),installed=0,counters=counters)
    assert account['seconds']['native_work'] is None
    row=dict(status='ok',installed=0,counters=counters,time_account=account)
    result=summary([dict(name='nbody',samples=[dict(recompyler=row)])],engines=('recompyler',))
    assert result['buffer_kernel_calls']==[calls]
    assert result['missing_native_counters'] is True


def test_raw_kernel_zero_and_legacy_missing_counts_are_not_conflated(monkeypatch):
    from bench.libs import program_worker as worker
    from bench.libs.account import summary
    observations=[]
    for loader in (dict(artifact_load_calls=0,buffer_kernel_calls=0),None):
        monkeypatch.setattr(worker,'loader_counters',lambda:loader)
        counters=worker.counter_snapshot()
        assert counters['boundary_crossings']==0
        observations.append(dict(recompyler=dict(status='ok',counters=counters)))
    result=summary([dict(name='nbody',samples=observations)],engines=('recompyler',))
    assert result['buffer_kernel_calls']==[0,None]


def test_raw_kernel_native_work_is_unknown_even_in_legacy_zero_crossing_account():
    account=stamp_account(stamps(),installed=0,counters=dict(boundary_crossings=0,
        loader=dict(buffer_kernel_calls=4)))
    assert account['seconds']['native_work'] is None

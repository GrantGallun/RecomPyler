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

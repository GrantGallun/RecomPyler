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

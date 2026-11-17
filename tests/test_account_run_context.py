"""Canonical accounts keep the caller's run, timing lock and ledger together."""
from contextlib import contextmanager
import json
from types import SimpleNamespace
import pytest


def test_account_api_propagates_the_callers_run_context(tmp_path,monkeypatch):
    from bench.libs import account
    calls=[]
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    def run_case(*args,**kwargs):
        calls.append(('cohort',kwargs));return dict(name='json_encode',samples=[])
    def observe(*args,**kwargs):
        calls.append(('observation',kwargs));return dict(status='ok',importtime='')
    @contextmanager
    def locked(lock,ledger,**kwargs):
        calls.append(('lock',dict(kwargs,lock=lock,ledger=ledger)));yield
    monkeypatch.setattr(account,'run_case',run_case)
    monkeypatch.setattr(account,'observe',observe)
    monkeypatch.setattr(account,'timing_lock',locked)
    lock=tmp_path/'TIMING.lock';ledger=tmp_path/'WAVE18-LIFT-PLAN.md'
    account.run_accounts('json_encode','libraries',pairs=3,cache_state='cold',library_cache=None,
        folder=tmp_path,lock=lock,ledger=ledger,run_name='wave18-lift')
    assert len(calls)==5
    assert all(options['run_name']=='wave18-lift' for _,options in calls)
    assert calls[0][1]['ledger']==ledger and calls[1][1]['ledger']==ledger
    assert all(options['bench_lock']==lock for kind,options in calls if kind=='observation')


def test_account_cli_uses_the_explicit_ledger_and_lock(tmp_path,monkeypatch):
    import sys
    from bench.libs import account
    from bench.libs import programs
    calls=[];output=tmp_path/'account.json';lock=tmp_path/'TIMING.lock';ledger=tmp_path/'WAVE18-LIFT-PLAN.md'
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    monkeypatch.setattr(account,'source_fingerprint',lambda:'a'*64)
    monkeypatch.setattr(programs,'manifest',lambda split:{'json_encode':SimpleNamespace(repeats=64)})
    def run_accounts(*args,**kwargs):
        calls.append(kwargs);return dict(name='json_encode',status='ok',samples=[])
    monkeypatch.setattr(account,'run_accounts',run_accounts)
    monkeypatch.setattr(sys,'argv',['account','--only','json_encode','--run-name','wave18-lift',
        '--lock',str(lock),'--ledger',str(ledger),'--output',str(output)])
    assert account.main()==0
    assert calls[0]['run_name']=='wave18-lift' and calls[0]['lock']==lock and calls[0]['ledger']==ledger
    assert json.loads(output.read_text())['run_name']=='wave18-lift'


def test_admission_cli_preserves_explicit_run_context(tmp_path,monkeypatch,capsys):
    import sys
    from bench.libs import admit
    calls=[];lock=tmp_path/'TIMING.lock';ledger=tmp_path/'WAVE18-LIFT-PLAN.md'
    monkeypatch.setattr(admit,'prepare_program',lambda *args,**kwargs:dict(members=[{}]))
    def measure_program(*args,**kwargs):calls.append(kwargs);return dict(status='fixture-no-measurement')
    monkeypatch.setattr(admit,'measure_program',measure_program)
    monkeypatch.setattr(sys,'argv',['admit','json_encode','--split','libraries','--cache',str(tmp_path/'cache'),
        '--run-name','wave18-lift','--lock',str(lock),'--ledger',str(ledger)])
    admit.main()
    assert calls[0]['run_name']=='wave18-lift' and calls[0]['lock']==lock and calls[0]['ledger']==ledger
    assert json.loads(capsys.readouterr().out)['status']=='fixture-no-measurement'

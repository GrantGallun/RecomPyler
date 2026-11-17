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


def test_scoreboard_diagnostics_use_the_callers_lock_owner(tmp_path,monkeypatch):
    from bench.libs import scoreboard_runner as runner
    lock=tmp_path/'TIMING.lock';ledger=tmp_path/'WAVE20-CINDER-PLAN.md'
    def observation(*args,**options):
        assert (lock/'owner.txt').read_text().splitlines()[0]=='wave20-cinder'
        assert options['run_name']=='wave20-cinder'
        return dict(status='ok',importtime='')
    monkeypatch.setattr(runner,'observation',observation)
    runner.diagnostics('nbody',None,tier='result',lock=lock,ledger=ledger,
        run_name='wave20-cinder',pypy='existing.exe',library_cache=None)
    assert not lock.exists() and 'TIMING release' in ledger.read_text()


@pytest.mark.parametrize('engine',['cpython_off','cpython_on','us_default','us_full','pypy_cold','pypy_warm'])
def test_scoreboard_subject_receives_the_callers_run_and_lock(tmp_path,monkeypatch,engine):
    from bench.libs import scoreboard_runner as runner
    lock=tmp_path/'TIMING.lock';cache=tmp_path/'cache';cache.mkdir()
    def run(command,**options):
        env=options['env']
        assert env['RECOMPYLER_BENCH_RUN_NAME']=='wave18-lift'
        assert env['RECOMPYLER_TIMING_RUN']=='wave18-lift'
        assert env['RECOMPYLER_BENCH_LOCK']==str(lock.resolve())
        return SimpleNamespace(returncode=0,stdout=json.dumps(dict(status='ok',
            digest='same',installed=0,installed_ids=[],work_seconds=.001,
            runtime_native_compilations=0,delivery_mode='full-cache')),stderr='')
    monkeypatch.setattr(runner.subprocess,'run',run)
    row=runner.observation('nbody',engine,SimpleNamespace(repeats=1),
        run_name='wave18-lift',bench_lock=lock,pypy='existing.exe',library_cache=cache,
        full_worker='bench.libs.prepared_worker',full_cache=cache)
    assert row['status']=='ok'


def test_canonical_scoreboard_cli_preserves_context_in_cohorts_and_report(tmp_path,monkeypatch):
    import sys
    from bench.libs import account,scoreboard_runner as runner,bytecode_cache,cpu_programs,cohort_load,timing_runner
    root=tmp_path/'clone';root.mkdir();output=root/'.cache/score.json'
    lock=tmp_path/'TIMING.lock';ledger=tmp_path/'WAVE18-LIFT-PLAN.md'
    monkeypatch.setattr(runner,'ROOT',root)
    monkeypatch.setattr(runner,'source_fingerprint',lambda *args:'source')
    monkeypatch.setattr(runner,'c_root',lambda:tmp_path/'missing-read-only-C-ports')
    monkeypatch.setattr(cpu_programs,'fixture_identity',lambda *args:'fixtures')
    monkeypatch.setattr(bytecode_cache,'prepare',lambda *args,**options:{'label':'pyc-fixed'})
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    monkeypatch.setattr(timing_runner,'test_processes',lambda:[])
    monkeypatch.setattr(cohort_load.LoadWatch,'record',lambda self:None)
    monkeypatch.setattr(runner.subprocess,'check_output',lambda *args,**options:'head')
    launches=[]
    def run(command,**options):
        assert (lock/'owner.txt').read_text().splitlines()[0]=='wave18-lift'
        env=options['env'];launches.append(env)
        assert env['RECOMPYLER_BENCH_RUN_NAME']=='wave18-lift'
        assert env['RECOMPYLER_TIMING_RUN']=='wave18-lift'
        assert env['RECOMPYLER_BENCH_LOCK']==str(lock.resolve())
        return SimpleNamespace(returncode=0,stdout=json.dumps(dict(status='ok',
            digest='same',installed=0,installed_ids=[],work_seconds=.001,
            counters={'compile_source_calls_after_bootstrap':0})),stderr='')
    monkeypatch.setattr(runner.subprocess,'run',run)
    monkeypatch.setattr(sys,'argv',['account','--split','cpu_scoreboard','--only','nbody',
        '--pypy','existing-pypy.exe','--output',str(output),'--run-name','wave18-lift',
        '--lock',str(lock),'--ledger',str(ledger)])
    assert account.main()==0
    report=json.loads(output.read_text())
    assert launches and report['run_name']=='wave18-lift'
    assert report['lock']==str(lock.resolve()) and report['ledger']==str(ledger.resolve())
    assert report['config']['run_name']=='wave18-lift'
    assert not lock.exists() and 'TIMING release' in ledger.read_text()

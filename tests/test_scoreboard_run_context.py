"""CPU accounts must identify the run that owns their lock and child processes."""
import json
from types import SimpleNamespace
import pytest


def test_scoreboard_diagnostics_preserve_real_lock_owner(tmp_path,monkeypatch):
    from bench.libs import scoreboard_runner as runner
    lock=tmp_path/'TIMING.lock';ledger=tmp_path/'ledger.md';owners=[]
    def observation(*args,**kwargs):
        owners.append(((lock/'owner.txt').read_text().splitlines()[0],kwargs['run_name']))
        return dict(status='ok',importtime='')
    monkeypatch.setattr(runner,'observation',observation)
    runner.diagnostics('nbody',None,tier='result',lock=lock,ledger=ledger,run_name='wave18-lift',pypy=None,library_cache=None)
    assert owners==[('wave18-lift','wave18-lift')]*4
    assert not lock.exists() and 'TIMING release' in ledger.read_text()


@pytest.mark.parametrize('engine',['cpython_off','us_default','pypy_warm'])
def test_scoreboard_child_uses_callers_run_name(tmp_path,monkeypatch,engine):
    from bench.libs import scoreboard_runner as runner
    from bench.libs import shared_harness
    def child(command,**kwargs):
        env=kwargs['env']
        assert env['RECOMPYLER_BENCH_RUN_NAME']=='wave18-lift'
        assert env['RECOMPYLER_TIMING_RUN']=='wave18-lift'
        return SimpleNamespace(returncode=0,stdout=json.dumps(dict(status='ok',digest='d',seconds=1,work_seconds=1,installed=0)),stderr='')
    monkeypatch.setattr(runner.subprocess,'run',child)
    monkeypatch.setattr(shared_harness,'source_fingerprint',lambda *args:'source')
    runner.observation('nbody',engine,SimpleNamespace(repeats=1),pypy='existing.exe',library_cache=tmp_path,run_name='wave18-lift')


def test_scoreboard_cli_preserves_owner_in_cohort_and_report(tmp_path,monkeypatch):
    from bench.libs import scoreboard_runner as runner,programs,cpu_programs,bytecode_cache,account,timing_runner,cohort_load
    root=tmp_path/'clone';root.mkdir();lock=tmp_path/'TIMING.lock';ledger=tmp_path/'wave18.md';output=root/'.cache/result.json'
    monkeypatch.setattr(runner,'ROOT',root)
    monkeypatch.setattr(runner,'source_fingerprint',lambda *args:'source')
    monkeypatch.setattr(runner.subprocess,'check_output',lambda *args,**kwargs:'head\n')
    monkeypatch.setattr(programs,'manifest',lambda *args:{'nbody':SimpleNamespace(repeats=1)})
    monkeypatch.setattr(cpu_programs,'fixture_identity',lambda *args:'fixture')
    monkeypatch.setattr(bytecode_cache,'prepare',lambda *args,**kwargs:{})
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    monkeypatch.setattr(timing_runner,'test_processes',lambda:[])
    class Watch:
        observed=[]
        def __enter__(self):return self
        def __exit__(self,*args):pass
    monkeypatch.setattr(cohort_load,'LoadWatch',Watch)
    owners=[]
    def observation(*args,**kwargs):
        owners.append(((lock/'owner.txt').read_text().splitlines()[0],kwargs['run_name']))
        return dict(status='ok',seconds=1,digest='same',installed=0,installed_ids=[])
    monkeypatch.setattr(runner,'observation',observation)
    assert runner.main(['--pypy',str(root/'pypy.exe'),'--output',str(output),'--only','nbody',
        '--lock',str(lock),'--ledger',str(ledger),'--run-name','wave18-lift'])==0
    assert owners==[('wave18-lift','wave18-lift')]*25
    report=json.loads(output.read_text())
    assert report['config']['run_name']=='wave18-lift'
    assert not lock.exists() and 'TIMING release' in ledger.read_text()

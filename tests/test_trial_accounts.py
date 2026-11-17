"""Explicit trials reuse the canonical account and fresh-process machinery."""
from contextlib import contextmanager
from pathlib import Path
import pytest


@contextmanager
def unlocked(*args, **kwargs):
    yield


def test_shared_harness_passes_trial_arguments_only_to_candidate(tmp_path, monkeypatch):
    from bench.libs import shared_harness as shared, bytecode_cache
    monkeypatch.setattr(shared, 'timing_lock', unlocked)
    monkeypatch.setattr(bytecode_cache, 'prepare', lambda *a, **k: {'label': 'fixture'})
    calls = []
    def observe(name, engine, **kwargs):
        calls.append((engine, kwargs))
        return dict(status='ok', digest='d' * 64, seconds=1,
                    counters={'compile_source_calls_after_bootstrap': 0})
    monkeypatch.setattr(shared, 'observe', observe)
    arguments = ['--admission-spec', str(tmp_path / 'trial.json')]
    row = shared.run_case('nbody', split='train', pairs=3, pypy=tmp_path / 'pypy.exe',
                          lock=tmp_path / 'lock', ledger=tmp_path / 'ledger',
                          worker_arguments=arguments)
    assert row['status'] == 'ok' and len(calls) == 12
    for engine, options in calls:
        assert options['worker_arguments'] == (arguments if engine == 'recompyler' else ())
        assert options['executable'] == (tmp_path / 'pypy.exe' if engine == 'pypy' else None)


@pytest.mark.parametrize('tier', ['inner', 'result'])
def test_trial_account_diagnostics_use_same_candidate_as_ratio_samples(tmp_path, monkeypatch, tier):
    from bench.libs import account
    calls = []
    runs = []
    monkeypatch.setattr(account, 'ensure_counter', lambda: None)
    monkeypatch.setattr(account, 'timing_lock', unlocked)
    def run_case(*args, **kwargs):
        runs.append(kwargs)
        return dict(name='nbody', samples=[])
    def observe(name, engine, **kwargs):
        calls.append((engine, kwargs))
        return dict(status='ok', importtime='import time: 5 | 5 | recompyler')
    monkeypatch.setattr(account, 'run_case', run_case)
    monkeypatch.setattr(account, 'observe', observe)
    arguments = ['--admission-spec', str(tmp_path / 'trial.json')]
    row = account.run_accounts('nbody', 'train', pairs=3, cache_state='cold', library_cache=None,
                              folder=tmp_path, lock=tmp_path / 'lock', ledger=tmp_path / 'ledger',
                              pypy=tmp_path / 'pypy.exe', tier=tier, worker_arguments=arguments)
    assert runs[0]['worker_arguments'] == arguments and runs[0]['importtime'] is False
    assert len(calls) == (3 if tier == 'result' else 0)
    for engine, options in calls:
        assert options['worker_arguments'] == (arguments if engine == 'recompyler' else ())
        assert options['importtime'] is True
    if tier == 'result':
        assert row['diagnostics']['pypy']['status'] == 'unavailable'


@pytest.mark.parametrize('cache_state', ['cold', 'warm'])
def test_rejected_trial_keeps_accounts_pypy_and_diagnostics(tmp_path, monkeypatch, cache_state):
    from bench.libs import admit, account
    from recompyler import _rploader
    from test_program_admission import artifact, member, observations, prediction
    monkeypatch.setattr(admit, 'benchmark_context', lambda *a: 'a' * 64)
    monkeypatch.setattr(admit, 'timing_lock', unlocked)
    members = [member(stamp=_rploader.build_stamp())]
    binary = artifact(tmp_path, stamp=_rploader.build_stamp())
    samples = observations(members, native=3, stock=2)
    for sample in samples:
        for observed in sample.values():
            observed['time_account']['sum_error_fraction'] = 0
        sample['pypy'] = dict(sample['cpython_off'])
    monkeypatch.setattr(admit, 'observe', lambda *a, **k: dict(status='ok', digest='d' * 64,
        native_entries={members[0]['identity']: 64}))
    calls = []
    def run_accounts(*args, **kwargs):
        calls.append(kwargs)
        return dict(name='nbody', status='ok', samples=samples, diagnostics={'fixture': 'separate importtime'},
                    bytecode={'label': 'fixture'})
    monkeypatch.setattr(account, 'run_accounts', run_accounts)
    cache = tmp_path / 'cache'
    report = admit.measure_program('nbody', 'train', cache,
        dict(members=members, artifact=binary, proof_artifact=binary,
             predictions={members[0]['identity']: prediction()}),
        lock=tmp_path / 'lock', ledger=tmp_path / 'ledger',
        cache_state=cache_state, pypy=tmp_path / 'pypy.exe', tier='result')
    assert report['status'] == 'no-winning-set' and report['installed_default'] == 0
    assert len(calls) == 1
    assert calls[0]['cache_state'] == cache_state
    assert calls[0]['library_cache'] == (cache.resolve() if cache_state == 'warm' else None)
    assert calls[0]['pypy'] == tmp_path / 'pypy.exe'
    assert '--admission-spec' in calls[0]['worker_arguments']
    trial = report['trials'][0]
    assert trial['account_diagnostics'] == {'fixture': 'separate importtime'}
    assert trial['account_summary']['accounted_processes'] == 12
    assert trial['observations'][0]['pypy']['digest'] == 'd' * 64
    assert trial['cache_state'] == cache_state


def test_admission_cli_forwards_trial_account_options(tmp_path, monkeypatch, capsys):
    import json, sys
    from bench.libs import admit
    spec = tmp_path / 'spec.json'
    spec.write_text(json.dumps({'members': [{'fixture': True}]}))
    calls = []
    def measure(*args, **kwargs):
        calls.append(kwargs)
        return {'status': 'fixture', 'installed_default': 0}
    monkeypatch.setattr(admit, 'measure_program', measure)
    monkeypatch.setattr(sys, 'argv', ['admit', 'nbody', '--split', 'train', '--spec', str(spec),
        '--cache', str(tmp_path / 'cache'), '--cache-state', 'cold', '--pypy', 'existing-pypy.exe',
        '--tier', 'inner'])
    admit.main()
    assert calls[0] == dict(pairs=3, cache_state='cold', pypy=Path('existing-pypy.exe'), tier='inner')
    assert json.loads(capsys.readouterr().out)['installed_default'] == 0

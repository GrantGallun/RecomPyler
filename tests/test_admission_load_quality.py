"""Disturbed timing cohorts remain diagnostic and cannot publish defaults."""
from contextlib import contextmanager
import pytest


@contextmanager
def unlocked(*args, **kwargs):
    yield


@pytest.mark.parametrize('stage,field,want', [
    ('trial', None, 'accepted'),
    ('trial', 'concurrent_tests_before', 'no-winning-set'),
    ('trial', 'concurrent_tests_after', 'no-winning-set'),
    ('trial', 'concurrent_tests_observed', 'no-winning-set'),
    ('trial', 'missing', 'no-winning-set'),
    ('default', 'concurrent_tests_observed', 'default-validation-declined'),
    ('default', 'missing', 'default-validation-declined'),
])
def test_only_quiet_trial_and_default_cohorts_publish_receipts(tmp_path, monkeypatch, stage, field, want):
    from bench.libs import account, admit, timing_runner
    from recompyler import _rploader
    from recompyler.libraries.cache import DecisionCache
    from test_program_admission import artifact, member, observations, prediction
    monkeypatch.setattr(admit, 'benchmark_context', lambda *args: 'a' * 64)
    monkeypatch.setattr(admit, 'timing_lock', unlocked)
    monkeypatch.setattr(timing_runner, 'test_processes', lambda: [])
    members = [member(stamp=_rploader.build_stamp())]
    binary = artifact(tmp_path, stamp=_rploader.build_stamp())
    samples = observations(members)
    for sample in samples:
        for row in sample.values():
            row['counters']['compile_source_calls_after_bootstrap'] = 0
            row['time_account']['sum_error_fraction'] = 0
            row['exit_resources'] = dict(private_bytes=10485760, page_faults=1000, os_threads=1, python_modules=100)
    monkeypatch.setattr(admit, 'observe', lambda *args, **kwargs: dict(
        status='ok', digest='d' * 64, native_entries={members[0]['identity']: 64}))
    def run_accounts(*args, **kwargs):
        cohort = dict(name='nbody', status='ok', samples=samples, diagnostics={},
            concurrent_tests_before=[], concurrent_tests_after=[], concurrent_tests_observed=[])
        actual_stage = 'trial' if kwargs.get('worker_arguments') else 'default'
        if stage == actual_stage:
            if field == 'missing':
                cohort.pop('concurrent_tests_observed')
            elif field:
                cohort[field] = [dict(ProcessId=42, Name='python.exe')]
        return cohort
    monkeypatch.setattr(account, 'run_accounts', run_accounts)
    directory = tmp_path / 'cache'
    report = admit.measure_program('nbody', 'train', directory, dict(
        members=members, artifact=binary, proof_artifact=binary,
        predictions={members[0]['identity']: prediction()}),
        lock=tmp_path / 'lock', ledger=tmp_path / 'ledger')
    assert report['status'] == want
    assert report['installed_default'] == (1 if want == 'accepted' else 0)
    assert (DecisionCache(directory).program_receipt('a' * 64) is not None) == (want == 'accepted')
    trial = report['trials'][0]
    assert trial['account_summary']['accounted_processes'] == 9
    assert trial['timing_quality']['status'] == (
        'unknown' if stage == 'trial' and field == 'missing' else
        'load-flagged' if stage == 'trial' and field else 'quiet')
    if stage == 'default':
        assert report['default_timing_quality']['status'] == ('unknown' if field == 'missing' else 'load-flagged')


def test_shared_trial_cohort_preserves_transient_load_between_quiet_endpoints(tmp_path, monkeypatch):
    from bench.libs import shared_harness as shared, bytecode_cache, cohort_load, timing_runner
    monkeypatch.setattr(shared, 'timing_lock', unlocked)
    monkeypatch.setattr(bytecode_cache, 'prepare', lambda *args, **kwargs: {})
    monkeypatch.setattr(timing_runner, 'test_processes', lambda: [])
    current = []
    watch = cohort_load.LoadWatch(poll=lambda: list(current), interval=3600)
    monkeypatch.setattr(cohort_load, 'LoadWatch', lambda **kwargs: watch)
    calls = 0
    def observe(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            current.append(dict(ProcessId=42, Name='python.exe'))
            watch.record()
            current.clear()
        return dict(status='ok', digest='d' * 64, seconds=1,
            counters=dict(compile_source_calls_after_bootstrap=0))
    monkeypatch.setattr(shared, 'observe', observe)
    result = shared.run_case('nbody', split='train', pairs=3,
        lock=tmp_path / 'lock', ledger=tmp_path / 'ledger')
    assert result['status'] == 'ok'
    assert result['concurrent_tests_before'] == result['concurrent_tests_after'] == []
    assert result['concurrent_tests_observed'] == [dict(ProcessId=42, Name='python.exe')]
    from bench.libs.account import timing_quality
    assert timing_quality([result])['status'] == 'load-flagged'

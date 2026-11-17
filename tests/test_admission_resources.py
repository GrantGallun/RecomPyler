"""S121 resource limits qualify canonical admission, independently of speed."""
from copy import deepcopy
import pytest
from test_admission_load_quality import unlocked


@pytest.mark.parametrize('stage,declined', [
    ('trial', 'no-winning-set'), ('default', 'default-validation-declined'),
])
@pytest.mark.parametrize('defect,resource_status', [
    (None, 'within-budget'),
    ('private_bytes', 'exceeds-budget'), ('page_faults', 'exceeds-budget'),
    ('os_threads', 'exceeds-budget'), ('python_modules', 'exceeds-budget'),
    ('missing', 'unknown'), ('missing-one', 'unknown'),
])
def test_resource_limits_must_pass_before_publishing(tmp_path, monkeypatch, stage, declined, defect, resource_status):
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
        # Each candidate delta is exactly the owner-approved inclusive limit.
        sample['recompyler']['exit_resources'].update(private_bytes=12582912, page_faults=1200, python_modules=105)
    monkeypatch.setattr(admit, 'observe', lambda *args, **kwargs: dict(
        status='ok', digest='d' * 64, native_entries={members[0]['identity']: 64}))
    def run_accounts(*args, **kwargs):
        cohort = dict(name='nbody', status='ok', samples=deepcopy(samples), diagnostics={},
            concurrent_tests_before=[], concurrent_tests_after=[], concurrent_tests_observed=[])
        actual_stage = 'trial' if kwargs.get('worker_arguments') else 'default'
        if actual_stage == stage:
            row = cohort['samples'][1]['recompyler']
            if defect == 'missing':
                row.pop('exit_resources')
            elif defect == 'missing-one':
                row['exit_resources'].pop('page_faults')
            elif defect:
                row['exit_resources'][defect] += 1
        return cohort
    monkeypatch.setattr(account, 'run_accounts', run_accounts)
    directory = tmp_path / 'cache'
    report = admit.measure_program('nbody', 'train', directory, dict(
        members=members, artifact=binary, proof_artifact=binary,
        predictions={members[0]['identity']: prediction()}),
        lock=tmp_path / 'lock', ledger=tmp_path / 'ledger')
    accepted = defect is None
    assert report['status'] == ('accepted' if accepted else declined)
    assert report['installed_default'] == (1 if accepted else 0)
    assert (DecisionCache(directory).program_receipt('a' * 64) is not None) == accepted
    trial = report['trials'][0]
    assert trial['account_summary']['accounted_processes'] == 9
    assert trial['timing_quality']['status'] == 'quiet'
    assert trial['resource_check']['status'] == (resource_status if stage == 'trial' else 'within-budget')
    if stage == 'default' or accepted:
        assert report['default_resource_check']['status'] == (resource_status if stage == 'default' else 'within-budget')
    if not accepted:
        assert _rploader.approved_modules(directory / 'approved.rpi') == ()
    assert _rploader.approved_modules(directory / 'validation-cache' / 'approved.rpi') == ()

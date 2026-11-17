"""S121 process-exit resources are neutral and missing values never pass."""
import os
import sys
import pytest


def test_native_exit_snapshot_reads_own_process_without_importing_product():
    from bench.libs import _account_native as helper
    before=set(sys.modules)
    row=helper.exit_resources()
    assert set(sys.modules)==before
    assert row['python_modules']==len(before)
    if os.name=='nt':
        assert row['status']=='ok'
        for key in ('private_bytes','page_faults','os_threads','os_modules','working_set_bytes','peak_working_set_bytes'):
            assert type(row[key]) is int and row[key]>0
    else:
        assert row['private_bytes'] is None


def test_resource_account_requires_all_stock_and_candidate_exit_counts():
    from bench.libs.account import resource_check
    def row(**updates):
        values=dict(private_bytes=10_000_000,page_faults=5000,os_threads=1,python_modules=100)
        values.update(updates);return dict(status='ok',exit_resources=values)
    stock=row();candidate=row(private_bytes=12_097_152,page_faults=5200,python_modules=105)
    result=resource_check([dict(cpython_on=stock,recompyler=candidate)])
    assert result['status']=='within-budget'
    assert result['samples'][0]['deltas']['private_bytes']==2*1024*1024
    for key,extra in [('private_bytes',1),('page_faults',1),('os_threads',1),('python_modules',1)]:
        bad=dict(candidate,exit_resources=dict(candidate['exit_resources']))
        bad['exit_resources'][key]+=extra
        assert resource_check([dict(cpython_on=stock,recompyler=bad)])['status']=='exceeds-budget'
    for invalid in (None,-1,True,'0'):
        assert resource_check([dict(cpython_on=stock,recompyler=row(page_faults=invalid))])['status']=='unknown'
    assert resource_check([dict(cpython_on=stock,recompyler=dict(status='ok'))])['status']=='unknown'
    assert resource_check([])['status']=='unknown'


def test_account_summary_keeps_resource_checks_for_each_candidate_mode():
    from bench.libs.account import summary
    counts=dict(private_bytes=100,page_faults=1,os_threads=1,python_modules=10)
    stock=dict(status='ok',exit_resources=counts)
    full=dict(status='ok',installed=0,exit_resources=dict(counts,os_threads=2))
    rows=[dict(name='nbody',samples=[dict(cpython_on=stock,us_default=stock,us_full=full)])]
    result=summary(rows,engines=('cpython_on','us_default','us_full'))
    assert result['resource_checks']['nbody']['us_default']['status']=='within-budget'
    assert result['resource_checks']['nbody']['us_full']['status']=='exceeds-budget'
    assert result['resource_checks']['nbody']['us_full']['samples'][0]['deltas']['os_threads']==1


def test_exit_resources_stay_unknown_without_optional_native_helper(monkeypatch):
    from bench.libs import program_worker as worker
    monkeypatch.setattr(worker,'_resource_counter',None)
    row=worker.exit_resources()
    assert row['status']=='unavailable' and row['private_bytes'] is None
    assert row['os_threads'] is None and row['python_modules']==len(sys.modules)


def test_fresh_stock_and_prepared_worker_publish_resources(tmp_path):
    from bench.libs.shared_harness import observe
    for engine,worker in [('cpython_off','bench.libs.program_worker'),('recompyler','bench.libs.prepared_worker')]:
        row=observe('json_encode',engine,worker_module=worker,cache_state='warm',library_cache=tmp_path)
        assert row['status']=='ok',row
        assert row['exit_resources']['status']=='ok',row
        assert row['exit_resources']['os_threads']>=1
        assert row['time_account']['sum_error_fraction']<1e-12


def test_old_cost_probe_cannot_certify_new_resource_collection():
    from bench.libs.account import counter_cost_model
    subject=dict(status='ok',seconds=1,phase_stamps={'worker_entered':1.,'counter_ready':1.},exit_resources={},
        counters=dict(backend='python-audit',audit_events_after_bootstrap=0,compile_calls_after_bootstrap=0,
            import_events_after_bootstrap=0,modules_total_ours=0,modules_total_stock=100,loader=None))
    rows=[dict(name='fixture',samples=[{engine:subject for engine in ('cpython_off','cpython_on','recompyler')}])]
    probe=dict(backend='python-audit',snapshot_seconds=0,cold_snapshot_seconds=0,modules_total=100,loader=False,
        event_tolls=dict(other=0,compile=0,import_=0))
    assert counter_cost_model(rows,[probe])['budget_met_by_cost_model'] is False
    probe['exit_resources_included']=True
    assert counter_cost_model(rows,[probe])['budget_met_by_cost_model'] is True


def test_scoreboard_renders_exit_resource_deltas_beside_time_accounts():
    from bench.libs.account import resource_lines,resource_check
    row=dict(status='ok',exit_resources=dict(private_bytes=100,page_faults=10,os_threads=1,python_modules=100))
    lines=resource_lines({'nbody':{'us_full':resource_check([dict(cpython_on=row,us_full=row)],candidate='us_full')}})
    text='\n'.join(lines)
    assert 'nbody' in text and 'us_full' in text and 'within-budget' in text
    assert 'Private' in text and 'faults' in text and 'threads' in text and 'modules' in text

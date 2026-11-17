import pytest


def test_c_checks_preserve_exact_float_bits_and_reject_missing_values():
    from bench.libs.cpu_scoreboard import parse_checks,checks_digest
    a=parse_checks('check value 0x0p+0\ncheck count 42\nseconds 1.0\n')
    b=parse_checks('check value -0x0p+0\ncheck count 42\nseconds 2.0\n')
    assert checks_digest(a)!=checks_digest(b)
    assert checks_digest(a)==checks_digest(parse_checks('check count 42\ncheck value 0x0p+0\n'))
    with pytest.raises(ValueError):parse_checks('seconds 1.0\n')
    with pytest.raises(ValueError):parse_checks('check x 1\ncheck x 2\n')


def test_scoreboard_never_substitutes_missing_C_or_mismatched_output():
    from bench.libs.cpu_scoreboard import comparison
    row=comparison(default={'seconds':4,'digest':'d'},pypy_warm={'seconds':2,'digest':'d'},c=None)
    assert row['us_over_pypy_warm']==2 and row['us_over_c'] is None
    with pytest.raises(ValueError,match='output'):
        comparison(default={'seconds':4,'digest':'d'},pypy_warm={'seconds':2,'digest':'wrong'},c=None)


def test_gap_to_C_ranking_uses_same_whole_program_scope():
    from bench.libs.cpu_scoreboard import rank_opportunities
    rows=[dict(name='a',us_seconds=4,c_seconds=1),dict(name='b',us_seconds=2,c_seconds=.1),dict(name='missing',us_seconds=4,c_seconds=None)]
    ranked=rank_opportunities(rows)
    assert [row['name'] for row in ranked]==['b','a','missing']
    assert ranked[0]['gap_times_share']==pytest.approx(20*.2)
    assert ranked[-1]['gap_times_share'] is None


def test_Cmatched_group_preserves_all_previous_presets():
    from bench.libs.programs import manifest
    cases=manifest('cpu_scoreboard')
    assert len(cases)==12 and cases['nbody'].repeats==1
    assert manifest('cpu')['nbody'].repeats==64
    assert manifest('cpu_long')['nbody'].repeats==4096
    assert manifest('train')['nbody'].repeats==64

def test_warm_sample_excludes_startup_and_warmup_and_checks_every_output():
    from bench.libs.pypy_warm_worker import sample
    ticks=iter([0,1,2,3,4,5,6])
    calls=[]
    row=sample(lambda:calls.append(1) or 42,repeats=2,warmup_seconds=2,clock=lambda:next(ticks))
    assert row['warmup_calls']>=3 and row['work_seconds']==1
    assert len(calls)==row['warmup_calls']+2
    values=iter([1,2,3,4,5])
    with pytest.raises(ValueError,match='output'):
        sample(lambda:next(values),repeats=1,warmup_seconds=0,clock=lambda:0)


def test_fixture_bytecode_load_only_never_compiles_source(tmp_path,monkeypatch):
    from bench.libs import fixture_bytecode
    monkeypatch.setattr(fixture_bytecode,'ROOT',tmp_path)
    code=fixture_bytecode.prepared_code(b'value=42\n','example')
    monkeypatch.setenv('RECOMPYLER_BENCH_LOAD_ONLY','1')
    def forbidden(*args,**kwargs):raise AssertionError('source compiled in measured fixture load')
    monkeypatch.setattr('builtins.compile',forbidden)
    namespace={};exec(fixture_bytecode.prepared_code(b'value=42\n','example'),namespace)
    assert namespace['value']==42
    with pytest.raises(ModuleNotFoundError,match='offline'):
        fixture_bytecode.prepared_code(b'value=43\n','example')

def test_scoreboard_aggregation_has_matching_subset_counts_and_default_installs():
    from bench.libs.scoreboard_runner import summarize
    samples=[]
    for _ in range(3):
        samples.append({name:dict(status='ok',seconds=value,digest='same',installed=0,installed_ids=[]) for name,value in [('cpython_off',5),('cpython_on',4),('pypy_cold',2),('pypy_warm',1),('c',.5),('us_default',4)]}|{'us_full':dict(status='unavailable',reason='no cache worker')})
    result=summarize([dict(name='nbody',samples=samples)],['nbody'])
    assert result['headline']['default']['us_over_pypy_warm']['median']==4
    assert result['headline']['default']['us_over_c']['median']==pytest.approx(8)
    assert result['headline']['installed_default']==0
    assert result['rows'][0]['native_share']['default']['fraction']==0
    assert result['headline']['full']['us_over_c']['workloads']==0


def test_profiles_must_match_scoreboard_source_and_digest():
    from bench.libs.scoreboard_runner import profile_reports
    profile=dict(name='nbody',engine='cpython_on',status='ok',source_sha256='old',split='cpu_scoreboard',workload={'digest':'d'},attribution={'counts':{'interpreter':3,'c_api':1}})
    with pytest.raises(ValueError,match='source'):
        profile_reports('nbody','new','d',[profile])

def test_corrupt_fixture_cache_declines_in_load_only_mode(tmp_path,monkeypatch):
    from bench.libs import fixture_bytecode
    monkeypatch.setattr(fixture_bytecode,'ROOT',tmp_path)
    fixture_bytecode.prepared_code(b'value=42\n','example')
    path=next((tmp_path/'.cache/fixture-bytecode').glob('*.marshal'));path.write_bytes(b'broken')
    monkeypatch.setenv('RECOMPYLER_BENCH_LOAD_ONLY','1')
    with pytest.raises(ModuleNotFoundError,match='offline'):fixture_bytecode.prepared_code(b'value=42\n','example')


def test_load_watch_preserves_transient_processes_not_just_endpoints():
    from bench.libs.cohort_load import LoadWatch
    batches=iter([[],[dict(ProcessId=42,Name='python.exe')],[]])
    watch=LoadWatch(poll=lambda:next(batches))
    watch.record();watch.record();watch.record()
    assert [row['ProcessId'] for row in watch.observed]==[42]

def test_invalid_fixture_receipt_declines_in_load_only_mode(tmp_path,monkeypatch):
    from bench.libs import fixture_bytecode
    monkeypatch.setattr(fixture_bytecode,'ROOT',tmp_path)
    fixture_bytecode.prepared_code(b'value=42\n','example')
    next((tmp_path/'.cache/fixture-bytecode').glob('*.json')).write_text('not-json')
    monkeypatch.setenv('RECOMPYLER_BENCH_LOAD_ONLY','1')
    with pytest.raises(ModuleNotFoundError,match='offline'):fixture_bytecode.prepared_code(b'value=42\n','example')

def test_C_fixture_load_only_path_does_not_parse_or_compile_source(monkeypatch):
    from bench.libs.cpu_c_fixtures import prepare,REPETITIONS
    monkeypatch.setitem(REPETITIONS,'nbody',1)
    prepare('nbody')
    monkeypatch.setenv('RECOMPYLER_BENCH_LOAD_ONLY','1')
    def forbidden(*args,**kwargs):raise AssertionError('runtime source compilation')
    with monkeypatch.context() as local:
        local.setattr('builtins.compile',forbidden)
        work=prepare('nbody')
    assert callable(work)

def test_completed_scoreboard_resume_refreshes_profiles_without_new_processes(tmp_path,monkeypatch):
    import json,sys
    from bench.libs import scoreboard_runner as runner,bytecode_cache,cpu_programs
    from bench.libs.shared_harness import cache_fingerprint
    root=tmp_path/'clone';cache=root/'.cache/s107-default-libraries';cache.mkdir(parents=True)
    output=root/'.cache/score.json';profiles=root/'.cache/profiles.json'
    samples=[{name:dict(status='ok',seconds=value,digest='same',installed=0,installed_ids=[]) for name,value in [('cpython_off',5),('cpython_on',4),('pypy_cold',2),('pypy_warm',1),('c',.5),('us_default',4)]}|{'us_full':dict(status='unavailable',reason='no full worker')} for _ in range(3)]
    config=dict(counter_backend='python',tier='result',pairs=3,pypy=str((root/'pypy.exe').resolve()),python=sys.executable,warmup=5,cache=str(cache.resolve()),cache_sha256=cache_fingerprint(cache),full_worker=None,fixture_sha256='fixtures',bytecode='pyc-fixed checked-hash package precompile; load-only content-addressed fixture code; inherited disable unset')
    from bench.libs.cpu_c_fixtures import PORTS,PARAMETERS,REPETITIONS
    import hashlib
    config.update(full_cache=None,full_cache_sha256=hashlib.sha256().hexdigest(),port_parameters={name:dict(PARAMETERS[name],repetitions=REPETITIONS[name]) for name in PORTS})
    output.write_text(json.dumps(dict(source_sha256='source',config=config,rows=[dict(name='nbody',samples=samples)])))
    profiles.write_text(json.dumps([dict(name='nbody',engine='cpython_on',status='ok',source_sha256='source',split='cpu_scoreboard',workload={'digest':'same'},attribution={'counts':{'interpreter':3,'c_api':1}})]))
    monkeypatch.setattr(runner,'ROOT',root);monkeypatch.setattr(runner,'source_fingerprint',lambda *args:'source')
    monkeypatch.setattr(cpu_programs,'fixture_identity',lambda *args:'fixtures')
    monkeypatch.setattr(runner.subprocess,'check_output',lambda *args,**kwargs:'head\n')
    def forbidden(*args,**kwargs):raise AssertionError('resume launched preparation')
    monkeypatch.setattr(bytecode_cache,'prepare',forbidden)
    monkeypatch.setattr(sys,'argv',['scoreboard','--pypy',str(root/'pypy.exe'),'--output',str(output),'--only','nbody','--resume','--profiles',str(profiles)])
    assert runner.main()==0
    assert json.loads(output.read_text())['summary']['rows'][0]['ceilings']['cpython_on']['ceiling_lower']==4

def test_warm_cache_fingerprint_includes_linked_Dll(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    from bench.libs import shared_harness as harness
    monkeypatch.setattr(harness,'ROOT',tmp_path)
    cache=tmp_path/'artifacts';cache.mkdir();dll=cache/'program.dll';dll.write_bytes(b'first')
    def run(command,**kwargs):
        dll.write_bytes(b'changed')
        return SimpleNamespace(returncode=0,stdout=json.dumps(dict(status='ok',digest='d',installed=0)))
    monkeypatch.setattr(harness.subprocess,'run',run)
    with pytest.raises(ValueError,match='cache changed'):
        harness.observe('nbody','recompyler',split='cpu_scoreboard',cache_state='warm',library_cache=cache,worker_arguments=('--program-context','fixture'))


def test_full_cache_and_real_lock_reach_only_the_selected_child(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    from bench.libs import shared_harness as harness
    monkeypatch.setattr(harness,'ROOT',tmp_path)
    cache=tmp_path/'prepared';cache.mkdir();lock=tmp_path/'TIMING.lock';seen={}
    def run(command,**kwargs):
        seen.update(kwargs['env'])
        return SimpleNamespace(returncode=0,stdout=json.dumps(dict(status='ok',digest='d',installed=0)))
    monkeypatch.setattr(harness.subprocess,'run',run)
    harness.observe('nbody','recompyler',prepared_cache=cache,bench_lock=lock,worker_arguments=('--program-context','fixture'))
    assert seen['RECOMPYLER_PREPARED_CACHE']==seen['RECOMPYLER_FULL_CACHE']==str(cache.resolve())
    assert seen['RECOMPYLER_BENCH_LOCK']==str(lock.resolve())

def test_native_profiles_honor_explicit_shared_lock(tmp_path,monkeypatch):
    import json,sys
    from types import SimpleNamespace
    from bench.libs import profile_programs as profile,bytecode_cache,cpu_programs,timing_runner
    lock=tmp_path/'shared/TIMING.lock';lock.parent.mkdir();ledger=tmp_path/'ledger.md';output=tmp_path/'profiles'
    monkeypatch.setattr(profile,'source_fingerprint',lambda *args:'source')
    monkeypatch.setattr(cpu_programs,'fixture_identity',lambda *args:'fixtures')
    monkeypatch.setattr(bytecode_cache,'prepare',lambda *args,**kwargs:{'label':'pyc-fixed'})
    monkeypatch.setattr(timing_runner,'test_processes',lambda:[])
    def record(command,**kwargs):
        assert lock.is_dir()
        from pathlib import Path
        Path(command[command.index('--output')+1]).write_text(json.dumps({'shared':{'frames':[{'name':'PyEval_EvalFrameDefault','file':'python314.dll'}]},'profiles':[{'type':'sampled','samples':[[0]],'weights':[1],'unit':'seconds'}]}))
        Path(command[command.index('--body-map')+1]).write_text('[]')
        return SimpleNamespace(returncode=0,stdout='{"status":"ok","digest":"d"}\n',stderr='')
    monkeypatch.setattr(profile,'record',record)
    monkeypatch.setattr(sys,'argv',['profile','--spy','existing.exe','--only','nbody','--engine','cpython_off','--split','cpu_scoreboard','--samples','1','--output',str(output),'--lock',str(lock),'--ledger',str(ledger)])
    assert profile.main()==0
    assert not lock.exists() and 'TIMING release' in ledger.read_text()


def test_c_process_account_does_not_subtract_best_loop_from_whole(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from bench.libs import scoreboard_runner as runner
    (tmp_path/'nbody.exe').write_bytes(b'existing read-only fixture stand-in')
    monkeypatch.setattr(runner,'c_root',lambda:tmp_path)
    monkeypatch.setattr(runner.subprocess,'run',lambda *a,**k:SimpleNamespace(
        returncode=0,stdout='check value 42\nseconds 0.001\n',stderr=''))
    ticks=iter([10.,12.]);monkeypatch.setattr(runner,'perf_counter',lambda:next(ticks))
    row=runner.observation('nbody','c',None,pypy=None,library_cache=None)
    assert row['seconds']==2
    assert row['time_account']['whole_seconds']==2
    assert row['time_account']['seconds']['native_work'] is None
    assert row['time_account']['unexplained_fraction']==1
    assert row['counters']['allocations'] is None


def test_warm_pypy_exposes_process_and_resident_accounts(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    from bench.libs import scoreboard_runner as runner
    raw=dict(status='ok',digest='d',work_seconds=.25,installed=0,
        metric='resident work after warmup')
    monkeypatch.setattr(runner.subprocess,'run',lambda *a,**k:SimpleNamespace(
        returncode=0,stdout=json.dumps(raw),stderr=''))
    ticks=iter([10.,12.]);monkeypatch.setattr(runner,'perf_counter',lambda:next(ticks))
    row=runner.observation('nbody','pypy_warm',SimpleNamespace(repeats=1),pypy='existing.exe',library_cache=None)
    assert row['seconds']==.25 and row['process_seconds_including_warmup']==2
    assert row['time_account']['whole_seconds']==2
    assert row['work_account']['whole_seconds']==.25
    assert row['counters']['compile_calls_after_bootstrap'] is None


def test_warm_sample_preserves_actual_warmup_and_work_boundaries():
    from bench.libs.pypy_warm_worker import sample
    ticks=iter([0,1,2,3,4,5,6])
    row=sample(lambda:42,repeats=2,warmup_seconds=2,clock=lambda:next(ticks))
    stamps=row['resident_phase_stamps']
    assert stamps['warmup_begin']==0
    assert stamps['warmup_end']==3
    assert stamps['work_begin']==4 and stamps['work_end']==5


def test_scoreboard_reports_accounts_missing_from_legacy_samples():
    from bench.libs.scoreboard_runner import summarize,ENGINES
    sample={engine:dict(status='ok',digest='same',seconds=1,installed=0,installed_ids=[]) for engine in ENGINES}
    row=summarize([dict(name='nbody',samples=[sample]*3)],['nbody'])
    assert row['account_summary']['processes']==21
    assert row['account_summary']['accounted_processes']==0
    assert row['account_summary']['missing_accounts']==21


def test_scoreboard_import_diagnostics_are_separate_and_tiered(tmp_path,monkeypatch):
    from contextlib import contextmanager
    from bench.libs import scoreboard_runner as runner
    calls=[]
    @contextmanager
    def locked(*args,**kwargs):yield
    monkeypatch.setattr('bench.libs.runner.timing_lock',locked)
    monkeypatch.setattr(runner,'observation',lambda name,engine,case,**options:
        calls.append((engine,options)) or dict(status='ok',importtime='import time: 3 | 3 | recompyler'))
    options=dict(lock=tmp_path/'lock',ledger=tmp_path/'ledger',pypy='existing',library_cache=None)
    assert runner.diagnostics('nbody',None,tier='inner',**options)=={}
    assert calls==[]
    row=runner.diagnostics('nbody',None,tier='result',**options)
    assert len(calls)==4 and all(options['importtime'] for engine,options in calls)
    assert row['us_default']['importtime']['ours_self_seconds']==3e-6
    assert row['c']['status']=='unavailable'


@pytest.mark.parametrize('engine', ['cpython_off', 'cpython_on', 'us_default', 'us_full'])
def test_scoreboard_refuses_ratios_from_asymmetric_source_compiles(engine):
    from bench.libs.scoreboard_runner import summarize, ENGINES
    samples = [{name: dict(status='ok', seconds=1, digest='same', installed=0,
        installed_ids=[], counters={'compile_source_calls_after_bootstrap': 0})
        for name in ENGINES} for _ in range(3)]
    samples[1][engine]['counters']['compile_source_calls_after_bootstrap'] = 16
    with pytest.raises(ValueError, match='source compilation differs'):
        summarize([dict(name='nbody', samples=samples)], ['nbody'])


def test_scoreboard_keeps_legacy_bytecode_fairness_explicitly_unknown():
    from bench.libs.scoreboard_runner import summarize, ENGINES
    sample = {name: dict(status='ok', seconds=1, digest='same', installed=0,
        installed_ids=[]) for name in ENGINES}
    result = summarize([dict(name='nbody', samples=[sample]*3)], ['nbody'])
    assert result['rows'][0]['bytecode_fairness']['default']['comparable'] is None
    assert result['rows'][0]['bytecode_fairness']['full']['status'] == 'unknown'


def test_full_candidate_native_share_is_not_inferred_from_default_install_count():
    from bench.libs.scoreboard_runner import summarize, ENGINES
    sample = {name: dict(status='ok', seconds=1, digest='same', installed=0,
        installed_ids=[]) for name in ENGINES}
    sample['us_full'].update(candidate_native_calls=64, candidate_aot_calls=64,
        candidate_jit_calls=0, candidate_fallback_calls=0)
    result = summarize([dict(name='nbody', samples=[sample]*3)], ['nbody'])
    assert result['headline']['installed_default'] == 0
    assert result['rows'][0]['native_share']['default']['fraction'] == 0
    assert result['rows'][0]['native_share']['full']['fraction'] is None

@pytest.mark.parametrize('field', [
    'concurrent_tests_before', 'concurrent_tests_after', 'concurrent_tests_observed'])
def test_scoreboard_surfaces_selected_load_in_headline_rows_and_markdown(field):
    from bench.libs.scoreboard_runner import summarize, render, ENGINES
    samples = [{engine: dict(status='ok', seconds=1, digest='same', installed=0,
        installed_ids=[]) for engine in ENGINES} for _ in range(3)]
    row = dict(name='nbody', samples=samples, concurrent_tests_before=[],
        concurrent_tests_after=[], concurrent_tests_observed=[])
    row[field] = [dict(ProcessId=42, Name='python.exe')]
    result = summarize([row], ['nbody'])
    assert result['status'] == 'ok'  # Exact output is independent of load.
    assert result['headline']['timing_quality']['status'] == 'load-flagged'
    assert result['headline']['timing_quality']['flagged_workloads'] == ['nbody']
    assert result['rows'][0]['timing_quality']['status'] == 'load-flagged'
    assert result['headline']['default']['us_over_c']['median'] == 1
    markdown = render(dict(summary=result))
    assert 'LOAD-FLAGGED' in markdown and 'provisional' in markdown
    assert '| nbody |' in markdown and 'load-flagged' in markdown


def test_scoreboard_load_quality_uses_only_selected_repeat_and_keeps_legacy_unknown():
    from bench.libs.scoreboard_runner import summarize, render, ENGINES
    samples = [{engine: dict(status='ok', seconds=1, digest='same', installed=0,
        installed_ids=[]) for engine in ENGINES} for _ in range(3)]
    quiet = dict(name='nbody', samples=samples, concurrent_tests_before=[],
        concurrent_tests_after=[], concurrent_tests_observed=[],
        attempts=[dict(concurrent_tests_observed=[dict(ProcessId=42)])])
    legacy = dict(name='float', samples=samples)
    result = summarize([quiet, legacy], ['nbody', 'float'])
    assert result['headline']['timing_quality']['status'] == 'unknown'
    assert result['headline']['timing_quality']['flagged_workloads'] == []
    assert result['headline']['timing_quality']['unknown_workloads'] == ['float']
    assert result['rows'][0]['timing_quality']['status'] == 'quiet'
    assert result['rows'][1]['timing_quality']['status'] == 'unknown'
    assert 'UNKNOWN' in render(dict(summary=result))

@pytest.mark.parametrize('name', ['nbody', 'spectral_norm'])
def test_typed_cython_reference_column_never_borrows_another_workload(name):
    from bench.libs.scoreboard_runner import summarize, render, ENGINES
    samples = [{engine: dict(status='ok', seconds=1, digest='same', installed=0,
        installed_ids=[]) for engine in ENGINES} for _ in range(3)]
    result = summarize([dict(name=name, samples=samples)], [name])
    column = result['rows'][0]['columns']['cython_typed']
    assert column['status'] == 'unavailable'
    assert 'median' not in column
    if name == 'nbody':
        assert 'workload mismatch' in column['reasons'][0]
        assert column['available_workload'] == dict(bodies=12, steps=120, calls=64)
        assert column['required_workload'] == dict(bodies=5, steps=20000, dt=.01,
            repetitions=256)
    else:
        assert 'no existing matched typed-Cython port' in column['reasons'][0]
    markdown = render(dict(summary=result))
    assert 'Typed Cython ms' in markdown
    assert column['reasons'][0] in markdown
    assert result['headline']['default']['us_over_c']['median'] == 1
    assert result['headline']['installed_default'] == 0


def test_raw_kernel_counter_prevents_zero_default_native_share():
    from bench.libs.scoreboard_runner import summarize, ENGINES
    samples = [{engine: dict(status='ok', seconds=1, digest='same', installed=0,
        installed_ids=[]) for engine in ENGINES} for _ in range(3)]
    for sample in samples:
        sample['us_default']['counters']=dict(loader=dict(buffer_kernel_calls=4))
    result=summarize([dict(name='nbody',samples=samples)],['nbody'])
    assert result['headline']['installed_default']==0
    assert result['rows'][0]['native_share']['default']['fraction'] is None
    assert result['account_summary']['buffer_kernel_calls']==[4,None]

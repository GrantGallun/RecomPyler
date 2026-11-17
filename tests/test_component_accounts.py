"""Explicit component diagnostics use the canonical worker, never admission."""
import json
import sys
import pytest


def test_components_are_separate_and_keep_the_original_call_target():
    from bench.libs.programs import manifest
    cases = manifest('components')
    assert set(cases) == {'identity', 'attribute_chain', 'tuple_index', 'heap_find_0', 'heap_find_4'}
    assert not set(cases) & set(manifest('train'))
    for name, case in cases.items():
        fixture = case.prepare()
        code = fixture.function.__code__
        expected = fixture.function(fixture.argument)
        if not name.startswith('heap_find_'): assert fixture() == expected
        assert fixture.function.__code__ is code
        assert fixture.calls > 0 and case.repeats == 1


def test_compile_stamps_are_disjoint_and_sum_to_whole():
    from bench.libs.account import stamp_account
    from test_time_account import stamps
    values = stamps()
    values.update(compile_begin=values['prepare_end'], compile_end=values['install_begin'])
    account = stamp_account(values, installed=1)
    assert account['seconds']['compile'] == 1
    assert account['sum_error_fraction'] == 0
    assert 'compile_begin__compile_end' in account['exact_phase_seconds']
    assert account['seconds']['native_work'] is None


def test_component_cli_keeps_diagnostic_ratios_out_of_default_headline(tmp_path, monkeypatch):
    from bench.libs import account
    seen = []
    monkeypatch.setattr(account, 'ensure_counter', lambda: None)
    def run(*args, **kwargs):
        seen.append((args, kwargs))
        return dict(name='identity', status='error', samples=[])
    monkeypatch.setattr(account, 'run_accounts', run)
    path = tmp_path / 'account.json'
    monkeypatch.setattr(sys, 'argv', ['account', '--split', 'components', '--only', 'identity',
        '--component-compiler', 't1', '--tier', 'inner', '--output', str(path)])
    assert account.main() == 0
    assert seen[0][1]['worker_arguments'] == ('--component-compiler', 't1')
    report = json.loads(path.read_text())
    assert report['headline']['status'] == 'not-applicable'
    assert report['headline']['installed_default'] == 0
    assert 'component_comparison' in report
    assert report['component_compiler'] == 't1'


def test_component_option_cannot_enter_training_or_admission(tmp_path, monkeypatch):
    from bench.libs import account
    monkeypatch.setattr(sys, 'argv', ['account', '--split', 'train', '--only', 'nbody',
        '--component-compiler', 't1', '--output', str(tmp_path / 'bad.json')])
    with pytest.raises(SystemExit): account.main()


@pytest.mark.parametrize('name', ['identity', 'attribute_chain', 'tuple_index'])
@pytest.mark.parametrize('backend', ['t1', 'llvm'])
def test_component_fresh_worker_installs_candidate_without_default_receipt(backend, name, tmp_path):
    from bench.libs.shared_harness import observe
    candidate = observe(name, 'recompyler', split='components', repeats=1,
        worker_arguments=('--component-compiler', backend), cache_state='cold')
    if candidate['status'] != 'ok':
        # The canonical frame seed can refuse this generic getitem entry.
        # A decline is diagnostic failure, never a successful stock fallback.
        assert (backend, name) == ('llvm', 'tuple_index'), candidate
        assert 'component native entry did not install' in candidate.get('stderr', ''), candidate
        return
    stock = observe(name, 'cpython_off', split='components', repeats=1)
    assert stock['status'] == 'ok', stock
    assert candidate['digest'] == stock['digest']
    assert candidate['installed'] == 0 and candidate['installed_ids'] == []
    assert candidate['component']['installed_candidate'] == 1
    assert candidate['component']['active_after_work'] is True
    assert candidate['component']['compiler'] == backend
    assert candidate['component']['body_address'] > 0
    assert candidate['counters']['boundary_crossings'] is None
    assert candidate['counters']['native_attachments'] == 1
    assert candidate['work_account']['unexplained_fraction'] == 1
    assert candidate['time_account']['seconds']['compile'] > 0
    assert candidate['time_account']['sum_error_fraction'] < 1e-12
    assert candidate['time_account']['seconds']['native_work'] is None
    assert stock['time_account']['seconds']['compile'] == 0
    assert stock['counters']['modules_total_ours'] == 0


def test_noop_component_compiler_cannot_claim_an_installed_candidate(monkeypatch):
    from bench.libs import components
    fixture = components.workloads()['identity'].prepare()
    monkeypatch.setattr(components, 'compiler', lambda backend: lambda fn: fn)
    with pytest.raises(ValueError, match='native'):
        components.prepare_candidate(fixture.function, 't1')


def test_component_rows_cannot_be_relabelled_as_a_default_headline():
    from bench.libs.shared_harness import headline
    row = dict(name='identity', status='ok', samples=[dict(recompyler=dict(component={}))])
    assert headline([row], ['identity'])['status'] == 'not-applicable'


@pytest.mark.parametrize('method', ['prepare_program', 'measure_program'])
def test_components_are_excluded_from_admission_api(method, tmp_path):
    from bench.libs import admit
    with pytest.raises(ValueError, match='components'):
        if method == 'prepare_program': admit.prepare_program('identity', 'components', tmp_path)
        else: admit.measure_program('identity', 'components', tmp_path, {})


def comparison_rows():
    from bench.libs.account import observation_account
    sample = {}
    for engine, work in [('cpython_off', .4), ('cpython_on', .3), ('recompyler', .2)]:
        item = dict(status='ok', digest='x', installed=0, seconds=1., work_seconds=work,
            metric='explicit component', component_calls=20)
        observation_account(item, 0., 1.)
        sample[engine] = item
    return [dict(name='fixture', status='ok', samples=[sample]*3)]


def test_component_comparisons_require_both_accounts_and_equal_calls():
    from bench.libs.components import comparisons
    rows = comparison_rows()
    value = comparisons(rows)['rows']['fixture']['cpython_off']
    assert value['work_over_candidate']['median'] == 2
    assert value['call_loop_seconds_per_call']['median'] == .02
    rows[0]['samples'][0]['recompyler'].pop('work_account')
    assert comparisons(rows)['rows']['fixture']['cpython_off']['status'] == 'incomplete'
    rows = comparison_rows()
    rows[0]['samples'][0]['cpython_off']['component_calls'] = 21
    with pytest.raises(ValueError, match='call count'): comparisons(rows)


def test_component_cleanup_invalidates_t1_handle_and_keeps_original_code():
    from bench.libs.components import workloads, prepare_candidate
    fixture = workloads()['identity'].prepare()
    fn, code = fixture.function, fixture.function.__code__
    candidate = prepare_candidate(fn, 't1')
    try:
        candidate.install()
        assert candidate.snapshot()['active_after_work']
    finally: candidate.close()
    assert not candidate.handle.active and fn.__code__ is code
    assert fn(71) == 71


@pytest.mark.parametrize('depth', [0, 4])
def test_heap_find_fixture_uses_actual_unchanged_source_and_exact_root(depth):
    from bench.libs.programs import manifest
    from recompyler import heap
    case = manifest('components')['heap_find_' + str(depth)]
    fixture = case.prepare()
    assert fixture.function is heap._find
    assert fixture.function.__code__ is heap._find.__code__
    node = fixture.argument
    for _ in range(depth): node = node.parent
    assert node.parent is None and node is fixture.expected
    assert fixture.function(fixture.argument) is node
    assert fixture() == ('exact-root', depth, fixture.calls)
    assert fixture.metadata['target'] == 'recompyler.heap:_find'
    assert fixture.metadata['parent_links'] == depth


def test_heap_find_projection_detects_wrong_root():
    from bench.libs.programs import manifest
    fixture = manifest('components')['heap_find_4'].prepare()
    fixture.function = lambda value: value
    with pytest.raises(AssertionError, match='root identity'): fixture()


@pytest.mark.parametrize('depth', [0, 4])
def test_heap_find_stock_worker_records_exact_fixture_identity(depth):
    from bench.libs.shared_harness import observe
    row = observe('heap_find_' + str(depth), 'cpython_off', split='components', repeats=1)
    assert row['status'] == 'ok', row
    assert row['component_fixture'] == dict(target='recompyler.heap:_find', parent_links=depth)
    assert row['component_calls'] == 200000
    assert row['work_account']['unexplained_fraction'] == 1


def test_heap_find_rebound_source_argument_is_not_rewritten_for_frameless_entry():
    from bench.libs.programs import manifest
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.copy_patch_tier import classify, Unsupported
    fn = manifest('components')['heap_find_0'].prepare().function
    code = fn.__code__
    assert prepare_frameless(fn) is None
    with pytest.raises(Unsupported): classify(fn)
    assert fn.__code__ is code


def test_component_bytecode_preparation_closes_compiler_dependencies():
    from bench.libs.bytecode_cache import prepare
    from bench.libs.shared_harness import observe
    receipt = prepare(sys.executable, split='components', names=['identity'], component_compiler='llvm')
    assert receipt['component_compiler'] == 'llvm'
    assert receipt['compiler_dependency_preparation'] == 'ok'
    for engine in ('cpython_off', 'cpython_on', 'recompyler'):
        row = observe('identity', engine, split='components', repeats=1,
            worker_arguments=('--component-compiler', 'llvm') if engine == 'recompyler' else ())
        assert row['status'] == 'ok', row
        assert row['counters']['compile_source_calls_after_bootstrap'] == 0


def test_shared_component_preparation_only_imports_compiler_offline_for_cpython(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from bench.libs import shared_harness as shared, bytecode_cache, timing_runner
    seen = []
    def prepare(*args, **kwargs):
        seen.append((args, kwargs))
        return dict(label='fixture')
    @contextmanager
    def unlocked(*args, **kwargs): yield
    monkeypatch.setattr(bytecode_cache, 'prepare', prepare)
    monkeypatch.setattr(shared, 'timing_lock', unlocked)
    monkeypatch.setattr(timing_runner, 'test_processes', lambda: [])
    monkeypatch.setattr(shared, 'observe', lambda *a, **k: dict(status='ok', digest='x', seconds=1,
        counters=dict(compile_source_calls_after_bootstrap=0)))
    shared.run_case('identity', split='components', pairs=3, pypy=tmp_path/'pypy.exe',
        lock=tmp_path/'lock', ledger=tmp_path/'ledger', worker_arguments=('--component-compiler','llvm'))
    assert seen[0][1]['component_compiler'] == 'llvm'
    assert seen[1][1].get('component_compiler') is None

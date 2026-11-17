import sys
import pytest


def test_cpu_and_library_groups_preserve_separate_heldout():
    from bench.libs.programs import manifest
    cpu=manifest('cpu');libraries=manifest('libraries')
    assert set(cpu)=={'nbody','spectral_norm','richards','raytrace','chaos','deltablue','go','float','fannkuch','nqueens','poker','scimark'}
    assert len(libraries)==15 and 'selfcompile' not in libraries
    assert set(manifest('heldout'))=={'held_csv','held_decimal','held_graph'}
    assert cpu['nbody'].prepare is not manifest('train')['nbody'].prepare
    assert cpu['poker'].repeats==1


def test_fixture_loader_reads_source_without_external_bytecode_writes(tmp_path):
    from bench.libs.cpu_programs import load_fixture
    folder=tmp_path/'bm_nbody';folder.mkdir()
    source=folder/'run_benchmark.py';source.write_text('import pyperf\ndef marker(): return 42\n')
    previous=sys.dont_write_bytecode
    module=load_fixture('nbody',corpus=tmp_path)
    try:
        assert module.marker()==42 and module._fixture_sha256
        assert not (folder/'__pycache__').exists()
        assert sys.dont_write_bytecode is previous
    finally:sys.modules.pop(module.__name__,None)


def test_missing_fixture_is_unavailable_without_installation(tmp_path):
    from bench.libs.cpu_programs import load_fixture
    with pytest.raises(ModuleNotFoundError,match='local CPU fixture'):load_fixture('nbody',corpus=tmp_path)

def test_long_cpu_preset_is_fixed_and_preserves_legacy():
    from bench.libs.programs import manifest
    legacy=manifest('cpu');long=manifest('cpu_long')
    assert set(legacy)==set(long)
    assert all(long[name].repeats>legacy[name].repeats for name in long)
    assert manifest('train')['nbody'].repeats==64
    assert legacy['nbody'].repeats==64 and long['nbody'].repeats==4096

@pytest.fixture
def poker_fixture(tmp_path, monkeypatch):
    from bench.libs import cpu_programs

    monkeypatch.setenv('POKER_BOT', str(tmp_path))
    for name in ('NUMBA_CACHE_DIR', 'CUDA_CACHE_PATH'):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(cpu_programs, 'ROOT', tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ('benchmark', 'evaluator', 'legacy_strategy', 'external_poker_dependency'):
        monkeypatch.delitem(sys.modules, name, raising=False)

    (tmp_path / 'evaluator.py').write_text('def warmup(): return {3: 7}\n')
    (tmp_path / 'legacy_strategy.py').write_text('def _score(table): return table[3]\n')
    (tmp_path / 'external_poker_dependency.py').write_text('def identity(value): return value\n')
    (tmp_path / 'benchmark.py').write_text(
        'from evaluator import warmup\n'
        'from legacy_strategy import _score\n'
        'from external_poker_dependency import identity\n'
        'class Result:\n'
        '    def to_dict(self, *, include_timing, include_logs):\n'
        '        assert not include_timing and not include_logs\n'
        '        return {"score": identity(_score(warmup()))}\n'
        'def play_pair(first, second, deals, seed):\n'
        '    assert (first, second, deals, seed) == ("adaptive", "equity", 2, "recompyler-workload")\n'
        '    return Result()\n'
    )
    try:
        yield
    finally:
        for name in ('benchmark', 'evaluator', 'legacy_strategy', 'external_poker_dependency'):
            sys.modules.pop(name, None)


def test_poker_admission_profiles_owned_sibling_code(poker_fixture):
    from bench.libs.admit import _profile_functions
    from bench.libs.programs import manifest
    from bench.libs.workloads import output_digest

    case = manifest('cpu_scoreboard')['poker']
    assert case.package == 'benchmark'
    run = case.prepare()
    selected, report = _profile_functions(run, case, 1)
    functions = {row['function']() for row in selected}
    assert sys.modules['benchmark'].play_pair in functions
    assert sys.modules['evaluator'].warmup in functions
    assert sys.modules['legacy_strategy']._score in functions
    assert sys.modules['external_poker_dependency'].identity not in functions
    assert report['digest'] == output_digest({'score': 7})


def test_poker_default_worker_enrolls_owned_siblings(poker_fixture, monkeypatch, capsys):
    import json
    from types import SimpleNamespace
    import recompyler
    from bench.libs import program_worker
    from bench.libs.programs import manifest
    from bench.libs.workloads import output_digest

    # Preload the roots before enabling delivery to exercise explicit enrollment.
    manifest('cpu_scoreboard')['poker'].prepare()
    enrolled = []

    class Session:
        report = {'installed': 0}

        def process_function(self, function):
            return function

        def process_module(self, module):
            enrolled.append(module)

        def close(self):
            pass

    def enable(*, packages, **options):
        assert {'benchmark', 'evaluator', 'legacy_strategy'} <= set(packages)
        assert 'external_poker_dependency' not in packages
        return Session()

    monkeypatch.setattr(recompyler, 'enable', enable)
    monkeypatch.setattr(sys, '_jit', SimpleNamespace(is_enabled=lambda: True))
    monkeypatch.setattr(sys, 'argv', [
        'program_worker', 'poker', '--engine', 'recompyler',
        '--split', 'cpu_scoreboard', '--no-counters',
    ])
    program_worker.main()
    assert {module.__name__ for module in enrolled} == {'benchmark', 'evaluator', 'legacy_strategy'}
    assert json.loads(capsys.readouterr().out)['digest'] == output_digest({'score': 7})


def test_only_poker_extends_candidate_scope():
    from bench.libs.programs import SPLITS, manifest

    for split in SPLITS:
        for name, case in manifest(split).items():
            if name == 'poker':
                assert case.package == 'benchmark'
                assert {'benchmark', 'evaluator', 'legacy_strategy'} <= set(case.package_roots)
            else:
                assert case.package_roots == (case.package,)

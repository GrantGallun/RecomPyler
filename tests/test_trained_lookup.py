"""Check training lookup in memory and in independent fork processes."""
import sys
from types import ModuleType, SimpleNamespace
from _sha2 import sha256

import pytest

from recompyler import _stencil_cache, ir
from recompyler._instruction_stream import instructions
from recompyler.ir import _typed_config, _typed_image, typed_cache as cache, typed_loader


@pytest.fixture
def offline(monkeypatch, tmp_path):
    # Also exercise this path in a suite which has already loaded typed.py.
    monkeypatch.delattr(ir, 'typed', raising=False)
    monkeypatch.delitem(sys.modules, 'recompyler.ir.typed', raising=False)
    module = ModuleType('lookup_subject')
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec('def f(x): return x + 1', vars(module))
    fn = module.f
    code = fn.__code__
    site = next(i for i, op, _, _ in instructions(code) if op == 'BINARY_OP')
    feedback = {id(code): {site: 'BINARY_OP_ADD_INT'}}
    adapter = SimpleNamespace(cache_payload_digest=lambda data: sha256(data).digest())
    shared = SimpleNamespace(adapter=adapter, root=tmp_path / 'stencils', entropy=b'example')
    image = (1, 2)
    monkeypatch.setattr(_typed_config, '_on_fork', lambda: True)
    monkeypatch.setattr(typed_loader, '_runtime', lambda: (adapter, None, ('test',), image))
    monkeypatch.setattr(cache, '_build_id', lambda: 'test-build')
    monkeypatch.setattr(cache, '_host_cpu', lambda: 'test-cpu')
    monkeypatch.setattr(_stencil_cache, 'open_cache', lambda *a: shared)
    monkeypatch.setattr(cache, 'CACHE_STATS', cache.Counter())
    objects = cache._TrainingObjects(shared, feedback)
    hot = {id(code): {(1, None)}}
    objects.prepare(fn, [((), code)], hot.copy(), False, {}, image)
    key, token = objects.pending[id(fn), id(code)]
    data = b'inert test bytes'
    digest = sha256(data).digest()
    row = [1, None, 0, {}, {}, [], len(data)]
    header = cache._encode((key, [row]))
    records = {token: (header, digest), digest: (data,)}
    monkeypatch.setattr(_stencil_cache.ProtectedRecords, 'read', lambda self, path, key: records[key])
    run = cache.TrainingRun()
    run._counts[id(code)] = lambda: code, {(1, None): run._HOT}
    return SimpleNamespace(module=module, fn=fn, code=code, site=site, feedback=feedback,
                           shared=shared, image=image, objects=objects, hot=hot, key=key,
                           token=token, data=data, digest=digest, row=row, records=records,
                           run=run, tmp_path=tmp_path)


def test_hit_publishes_without_importing_lowerer(offline, monkeypatch):
    case = offline

    class NoLowering:
        def find_spec(self, fullname, *args):
            if fullname in ('recompyler.ir.typed', 'recompyler.ir.lower_llvm'):
                pytest.fail('hit imported ' + fullname)

    monkeypatch.setattr(sys, 'meta_path', [NoLowering(), *sys.meta_path])

    def image(data, symbols):
        assert data == case.data and not symbols
        return {'body': 0}, ((),)

    monkeypatch.setattr(_typed_image, 'prepare_image', image)
    published = []
    result = case.run.publish([case.module.__name__], None, shared=case.tmp_path,
                              feedback=case.feedback, sink=published.append)
    assert result == {'compiled': 0, 'declined': 0, 'published': 1}
    assert len(published) == 1 and cache.CACHE_STATS['trained_hit'] == 1
    assert 'recompyler.ir.typed' not in sys.modules


@pytest.mark.parametrize('change', [
    'cpu', 'compiler', 'limit', 'feedback', 'observed', 'digest', 'header',
    'unobserved', 'binding', 'length', 'generator', 'owner',
])
def test_changed_inputs_leave_work_for_compiler(offline, monkeypatch, change):
    c = offline
    if change == 'cpu':
        monkeypatch.setattr(cache, '_host_cpu', lambda: 'other-cpu')
    elif change == 'compiler':
        monkeypatch.setattr(cache, '_build_id', lambda: 'other-build')
    elif change == 'limit':
        monkeypatch.setattr(_typed_config, 'ENTRY_BUDGET', _typed_config.ENTRY_BUDGET + 1)
    elif change == 'feedback':
        c.feedback[id(c.code)][c.site] = 'BINARY_OP_ADD_FLOAT'
    elif change == 'observed':
        c.hot[id(c.code)] = {(4, 0)}
    elif change == 'digest':
        c.records[c.digest] = (c.data[::-1],)
    elif change == 'header':
        c.key = 'wrong-key'
    elif change == 'unobserved':
        c.row[:2] = [4, 0]
    elif change == 'binding':
        descriptor = ('runtime', 'unknown')
        c.row[3] = {cache._symbol(descriptor): [descriptor]}
    elif change == 'length':
        c.row[-1] += 1
    elif change == 'owner':
        monkeypatch.setitem(sys.modules, c.module.__name__, ModuleType(c.module.__name__))
    c.records[c.token] = (cache._encode((c.key, [c.row])), c.digest)
    objects = cache._TrainingObjects(c.shared, c.feedback)
    observed = c.hot.copy()
    selection = {}
    objects.prepare(c.fn, [((), c.code)], observed, change == 'generator', selection, c.image)
    assert observed == c.hot and not selection and not objects.prepared
    assert not cache.CACHE_STATS['trained_hit']


def test_loaded_compiler_controls_eligibility(offline, monkeypatch):
    c = offline
    compiler = ModuleType('recompyler.ir.typed')
    calls = []

    def decline(*args):
        calls.append(args)
        return None

    compiler._cache_for = decline
    monkeypatch.setattr(ir, 'typed', compiler, raising=False)
    monkeypatch.setitem(sys.modules, compiler.__name__, compiler)
    assert cache._training_cache(c.objects, c.fn, c.code, False, c.image) is None
    assert calls == [(c.objects, c.fn, c.code, False)]


@pytest.mark.skipif(not _typed_config._on_fork(), reason="requires the Windows fork")
def test_fresh_process_hits_skip_lowering_and_mixed_profiles_compile(tmp_path, monkeypatch):
    import marshal
    import subprocess
    from _recompyler_run import file_stamp

    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    child = """
import marshal, sys
task, name = sys.argv[1:]
with open(task, 'rb') as stream:
    sys.path[:] = marshal.load(stream)[1]
from recompyler import _run_cache_worker as worker
assert worker.compile_module(task, name)
from recompyler.ir.typed_cache import CACHE_STATS
print(CACHE_STATS['trained_hit'], int('recompyler.ir.typed' in sys.modules),
      int('recompyler.ir.lower_llvm' in sys.modules))
"""

    def train(number, constant):
        source = tmp_path / 'sample.py'
        source.write_text(f'def first(a, b): return ((a + b) + b) + {constant}\n'
                          'def second(a, b): return ((a + b) + b) + b\n')
        module = ModuleType('sample')
        monkeypatch.setitem(sys.modules, module.__name__, module)
        exec(compile(source.read_text(), str(source), 'exec'), vars(module))
        functions = {}
        for fn in module.first, module.second:
            for _ in range(100):
                fn(2, 3)
            code = fn.__code__
            functions[fn.__name__] = code, [(code, [(1, None)], code._co_code_adaptive)]
        task = tmp_path / 'run' / 'sample' / str(number) / 'feedback'
        task.parent.mkdir(parents=True)
        job = {module.__name__: (str(source), file_stamp(str(source)), functions, {})}
        task.write_bytes(marshal.dumps((None, sys.path, job)))
        args = [sys.executable, '-I', '-S', '-B', '-c', child, task, module.__name__]
        result = subprocess.run(args, capture_output=True, timeout=30, check=True)
        assert not result.stderr
        session = typed_loader.install_module(module, task.parent, trained_only=True)
        try:
            assert module.first(5, 7) == 19 + constant
            assert module.second(5, 7) == 26
            assert session.stats['functions_loaded'] == 2
        finally:
            session.close()
        return tuple(map(int, result.stdout.split()))

    assert train(1, 3) == (0, 1, 1)
    assert train(2, 3) == (2, 0, 0)
    assert train(3, 5) == (1, 1, 1)
    assert train(4, 5) == (2, 0, 0)

"""Do not start a worker when every observed entry is structurally unusable."""
import ctypes
import marshal
import sys
from types import ModuleType

import pytest
import _recompyler_run as runner
from recompyler import _instruction_stream as stream, _run_training as train
from recompyler.ir import _adaptive

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not stream._FAST,
                                reason="CPython 3.14 Windows runner")


def factory(x):
    def add():
        return x + 1
    return add


def bypass(x):
    if x:
        return x + 2
    def inner():
        return x
    return inner


def dense(n):
    for i in range(n):
        y = i * i + 1
        yield y ^ (i * 3 + y - 2)


def short(n):
    for i in range(n):
        yield i


def profile(*entries):
    obs = tuple((fn.__code__, loc, fn.__code__._co_code_adaptive) for fn, loc in entries)
    return ('module.py', (), {1: (factory.__code__, obs)}, {})


START = ((1, None),)
JUMP = ((4, 30),)
RESUME = ((2, 44),)


def test_structural_admission_preserves_late_promotion():
    assert stream.has_training_entry is _adaptive.has_training_entry
    assert train._foreground_watches({'__main__': profile((factory, START), (short, RESUME))}) == ()
    assert train._foreground_watches({'__main__': profile((short, JUMP))}) == ()
    assert not stream.has_training_entry(dense.__code__, JUMP)
    for loc in (START, RESUME, JUMP + RESUME):
        assert train._foreground_watches({'__main__': profile((factory, START), (dense, loc))}) is None
    assert train._foreground_watches({'__main__': profile((factory, START)), 'lib': profile((bypass, START))}) is None
    assert train._foreground_watches({'__main__': profile((factory, START + JUMP))}) is None


def test_watches_match_worker_scope_and_do_not_hide_a_useful_peer(monkeypatch):
    code = dense.__code__
    _, stamp, functions, bindings = profile((dense, JUMP), (dense, JUMP))
    main = code.co_filename, stamp, functions, bindings
    job = {'__main__': main}
    assert train._foreground_watches(job) == (runner._generator_key(code),)
    assert train._foreground_watches({'other': main}) == ()
    assert train._foreground_watches({'__main__': profile((dense, JUMP))}) == ()
    assert train._foreground_watches(dict(job, other=profile((bypass, START)))) is None
    monkeypatch.setattr(train, '_generator_key', lambda _: 1 / 0)
    assert train._foreground_watches(job) is None


def _jump_case(kind=None, *, hint=False, cache_only=False):
    import dis

    def total(n):
        z = 0
        for i in range(n):
            z += i
        return z

    code = total.__code__
    ops = {op.opname: op.offset for op in dis.get_instructions(code)}
    offset = ops["BINARY_OP"] + (2 if cache_only else 0)
    adaptive = bytearray(code.co_code)
    if kind and not hint:
        adaptive[offset] = dis._all_opmap[kind]
    observation = (code, ((4, ops["JUMP_BACKWARD"]),), bytes(adaptive), (),
                   ((offset, kind),) if hint else ())
    return (code.co_filename, (), {1: (factory.__code__, (observation,))}, {})


def test_untyped_jump_keeps_discovery_open():
    from recompyler import _run_cache_worker as worker

    for main in (_jump_case(), _jump_case("BINARY_OP_ADD_INT", cache_only=True)):
        job = {"__main__": main}
        assert not worker._has_training_input(main[2])
        assert train._foreground_watches(job) is None
        assert train._foreground_watches(job, defer_untyped=True) is train._DEFER_FEEDBACK


@pytest.mark.parametrize("hint", [True, False])
def test_jump_evidence_keeps_the_entire_job(hint):
    from recompyler import _run_cache_worker as worker

    useful = _jump_case("BINARY_OP_ADD_INT", hint=hint)
    assert worker._has_training_input(useful[2])
    job = {"__main__": _jump_case(), "helper": useful}
    assert train._foreground_watches(job, defer_untyped=True) is None


def test_untyped_jump_preserves_uncertainty_and_other_entries(monkeypatch):
    job = {"__main__": _jump_case()}
    for peer in (profile((bypass, START)), profile((dense, RESUME))):
        assert train._foreground_watches(dict(job, other=peer), defer_untyped=True) is None
    code, obs = job["__main__"][2][1]
    job["__main__"][2][1] = code, ((obs[0][0], obs[0][1], b""),)
    assert train._foreground_watches(job, defer_untyped=True) is None
    monkeypatch.setattr(train, "_MAX_CODE", 1)
    assert train._foreground_watches({"__main__": _jump_case()}, defer_untyped=True) is None


def test_evidence_scan_matches_full_feedback():
    import dis

    assert not any(stream.uses_adaptive_type(name) for name in stream.opcode.opmap)
    assert stream.has_adaptive_evidence is _adaptive.has_adaptive_evidence
    code = (lambda x: x + 2).__code__
    pc = next(op.offset for op in dis.get_instructions(code) if op.opname == "BINARY_OP")
    for offset in (pc, pc + 2):
        for op in range(256):
            adaptive = bytearray(code.co_code)
            adaptive[offset] = op
            expected = _adaptive.snapshot_feedback(code, adaptive, ())
            assert stream.has_adaptive_evidence(code, adaptive) == _adaptive.has_type_evidence(expected.values())


def test_missing_decoder_never_imports_at_exit(monkeypatch):
    job = {'__main__': profile((factory, START))}
    monkeypatch.delitem(sys.modules, stream.__name__)
    assert train._foreground_watches(job) is None
    assert stream.__name__ not in sys.modules
    dummy = ModuleType(stream.__name__)
    dummy.__getattr__ = lambda key: pytest.fail('unexpected attribute lookup')
    monkeypatch.setitem(sys.modules, stream.__name__, dummy)
    assert train._foreground_watches(job) is None
    dummy.has_training_entry = lambda *args, **kwargs: pytest.fail('foreign function')
    dummy._FAST = True
    dummy.pending_generators = stream.pending_generators
    assert train._foreground_watches(job) is None


def test_uncertain_or_large_snapshots_stay_in_worker(monkeypatch):
    job = {'__main__': profile((factory, START))}
    assert train._foreground_watches({'lib': ('path', (), {1: (None, ((None, START),))}, {})}) is None
    monkeypatch.setattr(train, '_MAX_CODE', 1)
    assert train._foreground_watches(job) is None
    assert train._foreground_watches({}, (dense.__code__,)) is None


def test_only_eligible_observed_generators_need_watch_keys():
    code = dense.__code__
    assert train._foreground_watches({}, (short.__code__,)) == ()
    assert train._foreground_watches({}, (code, code)) == (runner._generator_key(code),)
    assert train._foreground_watches({'lib': profile((bypass, START))}, (code,)) is None


def publish(root, generation, source, inputs, layouts=(), monitor=False):
    train._publish_untrained(str(root), runner.file_stamp(str(source)), generation,
                             layouts, inputs, monitor=monitor)


@pytest.mark.parametrize('monitor', [False, True])
def test_empty_publication_validates_dependencies(tmp_path, monitor):
    script, dep = tmp_path / 'main.py', tmp_path / 'helper.py'
    script.write_text('pass')
    dep.write_text('pass')
    root = tmp_path / 'cache'
    inputs = tuple((str(p), runner.file_stamp(str(p))) for p in (script, dep))
    publish(root, '10', script, inputs, monitor=monitor)
    assert runner._ready(str(root), inputs[0][1]) == ((), str(root / '10'))
    assert not (root / 'use-tier0').exists()
    assert runner._read_manifest(root)[6] == ('monitor' if monitor else 'passthrough')
    assert not list(root.rglob('feedback'))
    dep.write_text('changed = True')
    assert runner._ready(str(root), inputs[0][1]) is None
    publish(root, '11', script, inputs, monitor=monitor)
    assert runner._read_manifest(str(root))[1] == '10'
    publish(root, '12', script, ((str(dep), runner.file_stamp(str(dep))),))
    assert runner._read_manifest(str(root))[1] == '12'


@pytest.mark.parametrize('monitor', [False, True])
def test_watch_without_layout_can_request_new_generation(tmp_path, monitor):
    source = tmp_path / 'main.py'
    source.write_text('pass')
    stamp = runner.file_stamp(source)
    root = tmp_path / 'cache'
    watch = (runner._generator_key(dense.__code__),)
    train._publish_untrained(str(root), stamp, '43', (), ((str(source), stamp),),
                             monitor=monitor, watch=watch)
    folder = root / '43'
    assert runner._read_manifest(root)[5] == watch
    assert runner._ready(root, stamp) == ((), str(folder))
    assert not (root / 'use-tier0').exists()
    assert runner._read_manifest(root)[6] == ('monitor' if monitor else 'passthrough')
    assert list(folder.iterdir()) == []
    folder.rename(root / 'aside')
    assert runner._ready(root, stamp) is None
    (root / 'aside').rename(folder)
    (folder / 'rediscover').touch()
    assert runner._ready(root, stamp) is None


def test_closed_layout_is_stamped_and_rechecked(tmp_path):
    script = tmp_path / 'main.py'
    script.write_text('pass')
    root = tmp_path / 'cache'
    site = ((str(script), '<module>', 1), (str(script), 'f', 2))
    publish(root, '20', script, (), (site,))
    manifest = runner._read_manifest(str(root))
    path = root / '20' / 'layouts'
    assert marshal.loads(path.read_bytes(), allow_code=False) == (site,)
    assert runner._ready(str(root), manifest[0]) == ((), str(root / '20'))
    path.write_bytes(b'broken')
    assert runner._ready(str(root), manifest[0]) is None


def test_busy_lease_and_ready_generation_win(tmp_path):
    script = tmp_path / 'main.py'
    script.write_text('pass')
    root = tmp_path / 'cache'
    root.mkdir()
    with runner._build_lease(str(root), create=True):
        publish(root, '30', script, (), monitor=True)
    assert not (root / 'ready').exists() and not (root / 'use-tier0').exists()
    publish(root, '31', script, ())
    previous = (root / 'ready').read_bytes()
    publish(root, '32', script, (), monitor=True)
    assert (root / 'ready').read_bytes() == previous
    assert not (root / 'use-tier0').exists()


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative'),
                    reason="requires fork native frames")
@pytest.mark.parametrize('body, warm_stat', [
    ("def f(n):\n    def g(): return n+1\n    return g\n"
     "answer=0\nfor n in range(32): answer+=bool(f(n))", b'mode=warm-passthrough'),
    ("def f(n): return sum(i for i in range(n))\n"
     "answer=sum(f(i+32) for i in range(32))", b'layout_hits=32'),
])
def test_cli_immediate_publication(tmp_path, monkeypatch, body, warm_stat):
    from test_typed_run_cli import invoke

    monkeypatch.setenv('RECOMPYLER_JIT', '0')
    monkeypatch.delenv('RECOMPYLER_STENCIL_CACHE', raising=False)
    script = tmp_path / 'inline.py'
    script.write_text(body + '\nprint(answer)\n')
    expected = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, '--stats', script)
    assert expected.returncode == cold.returncode == 0 and expected.stdout == cold.stdout
    directory = tmp_path / 'cache'
    ready, = directory.rglob('ready')
    previous = ready.read_bytes()
    assert not list(directory.rglob('feedback'))
    warm = invoke(tmp_path, '--stats', script)
    assert warm.returncode == 0 and warm.stdout == expected.stdout
    assert warm_stat in warm.stderr and ready.read_bytes() == previous
    assert not list(directory.rglob('feedback'))


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative'),
                    reason="requires fork native frames")
def test_cli_direct_layout_after_monitored_revision(tmp_path, monkeypatch):
    from test_typed_run_cli import invoke

    monkeypatch.setenv('RECOMPYLER_JIT', '0')
    monkeypatch.delenv('RECOMPYLER_STENCIL_CACHE', raising=False)
    script = tmp_path / 'changing.py'
    previous = None
    for count, expr, route in ((16, 'i', 'monitor'), (41, 'i + 1', 'layouts')):
        script.write_text(f'def f(n): return sum({expr} for i in range(n))\n'
                          f'answer = sum(f(i + 32) for i in range({count}))\nprint(answer)\n')
        plain = invoke(tmp_path, script, plain=True)
        fresh = invoke(tmp_path, '--stats', script)
        warm = invoke(tmp_path, '--stats', script)
        assert fresh.returncode == warm.returncode == plain.returncode == 0
        assert fresh.stdout == warm.stdout == plain.stdout
        assert b'mode=cold' in fresh.stderr
        ready, = (tmp_path / 'cache').rglob('ready')
        record = marshal.loads(ready.read_bytes(), allow_code=False)
        assert record[6] == route and record[1] != previous
        previous = record[1]
        if route == 'layouts':
            assert b'layout_hits=41 ' in warm.stderr

"""Watch setup and snapshot share code identity without loading planners."""
import atexit
import builtins
import marshal
import sys
from types import CodeType, SimpleNamespace

import _recompyler_run as runner
import recompyler
from recompyler import _native_discovery, _run_feedback


def test_pruned_and_complete_trees():
    root = compile('''def first():
    def nested(): pass
async def suspend():
    def hidden(): pass
def last(): pass
''', 'tree.py', 'exec')
    assert runner._sources is _native_discovery._sources is recompyler._sources
    assert _run_feedback._code_sources is recompyler._sources
    first, suspend, last = [c for c in root.co_consts if type(c) is CodeType]
    nested, = [c for c in first.co_consts if type(c) is CodeType]
    hidden, = [c for c in suspend.co_consts if type(c) is CodeType]
    for bits in (0x80, 0x100, 0x180, 0x200, 0x20):
        branch = suspend.replace(co_flags=bits)
        tree = root.replace(co_consts=(first, 0, branch, 'x', last, first))
        full = [tree, first, nested, branch, hidden, last, first, nested]
        normal = [tree, first, nested, last, first, nested] if bits & 0x180 else full
        assert list(map(id, runner._sources(tree))) == list(map(id, normal))
        assert list(map(id, runner._sources(tree, all_scopes=True))) == list(map(id, full))


def test_watch_sees_duplicate_below_pruned_parent(tmp_path, monkeypatch):
    script = str(tmp_path / 'subject.py')
    root = compile('answer = sum(i+1 for i in range(256))', script, 'exec')
    gen, = [c for c in root.co_consts if type(c) is CodeType]
    hidden = root.replace(co_flags=0x80, co_consts=(gen.replace(),))
    root = root.replace(co_consts=(*root.co_consts, hidden))
    callbacks = []
    monkeypatch.setattr(atexit, 'register', callbacks.append)
    try:
        runner._watch_generators(SimpleNamespace(run_cache_build=lambda: 1), script,
                                 str(tmp_path), (runner._generator_key(gen),))
        scope = {}
        exec(root, scope)
        assert callbacks and scope['answer'] == 32896
    finally:
        for callback in callbacks:
            callback()
    assert not (tmp_path / 'rediscover').exists()


def test_watch_does_not_import_discovery(tmp_path, monkeypatch):
    script = str(tmp_path / 'subject.py')
    root = compile('answer = sum(i+1 for i in range(256))', script, 'exec')
    gen, = [c for c in root.co_consts if type(c) is CodeType]
    callbacks, attempts, snapshots = [], [], []
    monkeypatch.setattr(atexit, 'register', callbacks.append)
    original = builtins.__import__

    def guard(name, *args, **kwargs):
        if name == 'recompyler._native_discovery':
            attempts.append(name)
            raise AssertionError(name)
        return original(name, *args, **kwargs)

    def observe(adapter, script, pack, manifest, paths, policy, main, counts):
        assert id(gen) in counts
        snapshots.append(_run_feedback._snapshot(counts, 1, script, modules={}))

    monkeypatch.setattr(_run_feedback, '_promote_generators', observe)
    monkeypatch.delitem(sys.modules, 'recompyler._native_discovery', raising=False)
    monkeypatch.setattr(builtins, '__import__', guard)
    try:
        runner._watch_generators(SimpleNamespace(run_cache_build=lambda: 1), script,
                                 str(tmp_path), (runner._generator_key(gen),), (None, (), None))
        monkeypatch.setattr(runner, '_sources', None)
        monkeypatch.setattr(recompyler, '_sources', None)
        scope = {}
        exec(root, scope)
        assert scope['answer'] == 32896
    finally:
        for callback in callbacks:
            callback()
    assert not attempts and snapshots == [{}]
    assert (tmp_path / 'rediscover').is_file()


def test_layout_keeps_walker_after_arm(tmp_path, monkeypatch):
    script = str(tmp_path / 'subject.py')
    root = compile('def run(): return 17\nanswer = run()', script, 'exec')
    fn, = [c for c in root.co_consts if type(c) is CodeType]
    layout = [(runner._layout_key(root), runner._layout_key(fn))]
    (tmp_path / 'layouts').write_bytes(marshal.dumps(layout))
    seen, callbacks = [], []
    monkeypatch.setattr(atexit, 'register', callbacks.append)
    monkeypatch.setattr(_native_discovery, '_indexed_region',
                        lambda adapter, f: seen.append(f.__code__) or handle)
    monkeypatch.setattr(_native_discovery, '_indexed_producers', lambda f: ())
    handle = SimpleNamespace(close=lambda: None)
    try:
        runner._restore_layouts(None, str(tmp_path), script, use_recipes=False)
        monkeypatch.setattr(runner, '_sources', None)
        monkeypatch.setattr(recompyler, '_sources', None)
        scope = {}
        exec(root, scope)
        assert scope['answer'] == 17 and seen == [fn]
    finally:
        for callback in callbacks:
            callback()

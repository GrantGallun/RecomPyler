"""Check sparse generator discovery in isolation and on the packaged fork."""
import atexit
import ctypes
import marshal
import subprocess
import sys
from _sha2 import sha256
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import _recompyler_run as runner
from recompyler import _run_cache_worker as worker
from recompyler.ir import _adaptive


BODIES = [
    """    for i in range(256):
        if i % mod == 0:
            x = i * 3 + 4
            y = x * x - i
            yield (x ^ y) + i + y""",
    """    return ((i * i + 2 * i + 3) ^ (i * i - 1) for i in range(256) if i % mod == 0)""",
]


@pytest.fixture
def app(tmp_path, monkeypatch):
    script = tmp_path / 'subject.py'
    pending, stages, installed = [], [], []
    monkeypatch.setattr(atexit, 'register', lambda callback: pending.append(callback))
    monkeypatch.delenv('RECOMPYLER_JIT', raising=False)
    monkeypatch.delenv('RECOMPYLER_ARRAY_LOOPS', raising=False)
    session = SimpleNamespace(close=lambda: None, watch_main=lambda: installed.append(1))
    adapter = SimpleNamespace(run_cache_build=lambda: 'example', python_image=lambda: ('image',),
                              COMPILER_DIGEST='test', open_warm_cache=lambda *args: session,
                              spawn_run_compiler=lambda worker, task: stages.append(Path(task)) or True)

    def compile_child(args, **kwargs):
        task, name = args[-2:]
        assert name == '__main__'
        path = Path(task).parent / (sha256(name.encode()).hexdigest() + '.typed-module')
        path.write_bytes(b'inert')
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, 'run', compile_child)

    def run(mod, *, background=True, before_close=None):
        module = ModuleType('__main__')
        monkeypatch.setitem(sys.modules, '__main__', module)
        source = script.read_bytes()
        root = compile(source, str(script), 'exec')
        scope = vars(module)
        scope.update(mod=mod)
        try:
            runner.arm(adapter, str(script), str(tmp_path), sys.path, jit='off', background=background)
            exec(root, scope)
            if before_close is not None:
                before_close(scope)
        finally:
            while pending:
                pending.pop()()
        plain = dict(mod=mod)
        exec(compile(source, str(script), 'exec'), plain)
        assert scope['answer'] == plain['answer']
        if stages:
            task = stages.pop()
            assert not stages
            _, _, job, *_ = marshal.loads(task.read_bytes())
            worker._publish_once(str(task))
            return [(c, loc) for _, obs in job['__main__'][2].values()
                    for c, loc, *_ in obs if c.co_flags & 0x20]

    return SimpleNamespace(script=script, run=run, installed=installed, adapter=adapter)


def program(body):
    return f"""def affine(a, b):
    return ((a + b) + b) + b
def steps(mod):
{body}
result = 0
for n in range(32):
    result += affine(n, 2)
answer = result + sum(steps(mod))
"""


@pytest.mark.parametrize('body', BODIES)
def test_mixed_pack_reopens_after_dense_resume(app, body):
    app.script.write_text(program(body))
    [(code, sparse)] = app.run(1000)
    assert sparse and all(event == 4 for event, _ in sparse)
    assert not _adaptive.has_training_entry(code, sparse)
    assert app.run(1000) is None
    assert app.run(1) is None
    assert len(app.installed) == 2
    observed = app.run(1)
    assert observed, 'warm generation hid dense resumes'
    [(code, dense)] = observed
    assert any(event == 2 for event, _ in dense)
    assert _adaptive.has_training_entry(code, dense)
    assert app.run(1) is None and len(app.installed) == 3


@pytest.mark.parametrize('body', BODIES)
def test_watch_only_foreground_publication_promotes_later(app, body):
    from recompyler import _instruction_stream
    if not _instruction_stream._FAST:
        pytest.skip('requires fast decoder')
    app.script.write_text(f"""def factory(n):
    def read():
        return n + 1
    return read
def steps(mod):
{body}
answer = 0
for i in range(32):
    answer += bool(factory(i))
answer += sum(steps(mod))
""")
    assert app.run(1000) is None
    ready, = app.script.parent.rglob('ready')
    original = ready.read_bytes()
    _, generation, names, _, _, keys, route = marshal.loads(original, allow_code=False)
    assert route == 'passthrough'
    assert not names and len(keys) == 1
    marker = ready.parent / generation / 'rediscover'
    assert app.run(1000) is None and not marker.exists()
    assert app.run(1, background=False) is None and not marker.exists()
    [(code, entries)] = app.run(1)
    assert marker.is_file() and ready.read_bytes() != original
    assert runner._generator_key(code) == keys[0]
    assert entries and all(event == 2 for event, _ in entries)
    assert app.run(1) is None and len(app.installed) == 1


@pytest.mark.parametrize("body", BODIES)
@pytest.mark.parametrize("factory", [False, True])
@pytest.mark.parametrize("first", [0, 3])
def test_small_input_keeps_late_resume_without_training_cold_code(app, body, factory, first):
    from recompyler import _instruction_stream
    if factory and not _instruction_stream._FAST:
        pytest.skip('requires fast decoder for immediate publication')
    src = program(body.replace('range(256)', 'range(mod)').replace('i % mod == 0', 'i >= 0'))
    if factory:
        src = src.replace('return ((a + b) + b) + b', 'def inner(): return a + b\n    return inner')
        src = src.replace('result += affine(n, 2)', 'result += bool(affine(n, 2))')
    app.script.write_text(src)
    # No generator is submitted to the compiler on this launch.
    assert app.run(first) == (None if factory else [])
    ready, = app.script.parent.rglob('ready')
    record = marshal.loads(ready.read_bytes(), allow_code=False)
    assert len(record[5]) == 1
    marker = ready.parent / record[1] / 'rediscover'
    for size in (3, 15, 15):
        assert app.run(size) is None
        assert not marker.exists()
    if not factory:
        assert app.run(128) is None and marker.is_file()
    [(code, entries)] = app.run(128)
    assert marker.is_file()
    assert any(event == 2 for event, _ in entries)
    assert runner._generator_key(code) == record[5][0]
    assert app.run(128) is None
    assert len(app.installed) == (1 if factory else 5)


@pytest.mark.parametrize("extra", [
    "answer += sum(i*i + 3*i + i*i + 5*i for i in range(3))",
    "answer += sum(i+1 for i in range(3))",
    "created = steps(mod)",
    "answer += 0",
])
def test_unobserved_and_unrooted_generators_leave_no_watch(app, extra):
    app.script.write_text(program(BODIES[0]).replace("sum(steps(mod))", "0") + extra + "\n")
    assert app.run(3) == []
    ready, = app.script.parent.rglob('ready')
    assert len(marshal.loads(ready.read_bytes(), allow_code=False)) == 5


def test_background_disabled_does_not_request_retraining(app):
    app.script.write_text(program(BODIES[0]))
    assert app.run(1000)
    assert app.run(1, background=False) is None
    assert not list(app.script.parent.rglob('rediscover'))
    assert app.run(1) is None
    assert app.run(1)


def test_short_generator_leaves_no_watch(app):
    app.script.write_text(program('    return (x for x in range(256) if x % mod == 0)'))
    [(code, sparse)] = app.run(1000)
    assert all(event == 4 for event, _ in sparse)
    assert not _adaptive.generator_entry_eligible(code)
    ready, = app.script.parent.rglob('ready')
    assert len(marshal.loads(ready.read_bytes(), allow_code=False)) == 5
    assert app.run(1) is None and app.run(1) is None


def test_actual_heat_is_per_location_and_per_run(app):
    app.script.write_text(program(BODIES[0]))
    app.run(1000)
    # 15 resumes per call and one start. Neither reaches the threshold.
    for _ in range(3):
        assert app.run(18) is None
    assert not list(app.script.parent.rglob('rediscover'))
    assert app.run(16) is None
    marker, = app.script.parent.rglob('rediscover')
    assert marker.parent.name.isdecimal()
    assert app.run(16)


def test_repeated_generator_starts_can_promote_without_yield(app):
    app.script.write_text(program(BODIES[0].replace('i % mod == 0', 'i < 0')) +
                          '\nfor _ in range(mod):\n    answer += sum(steps(mod))\n')
    assert app.run(1)
    assert app.run(15) is None
    [(code, entries)] = app.run(15)
    assert any(event == 1 for event, _ in entries)
    assert not any(event == 2 for event, _ in entries)


def test_one_site_cannot_borrow_heat_from_another(app):
    app.script.write_text(program("""    for i in range(256):
        if i % mod == 0:
            y = i * 2 + i
            yield y ^ i
            yield y + 3"""))
    app.run(1000)
    assert app.run(32) is None  # Eight resumes at each site.
    assert not list(app.script.parent.rglob('rediscover'))
    assert app.run(16) is None
    assert app.run(16)


def test_local_probe_leaves_hot_peer_and_other_generators_unmonitored(app):
    app.script.write_text(program(BODIES[0]) + """
import sys
def other():
    for x in range(80):
        yield x ** 2
for slot in (4, 3):
    monitor = sys.monitoring
    if monitor.get_tool(slot) == 'recompyler generator discovery':
        assert monitor.get_events(slot) == 0
        assert monitor.get_local_events(slot, affine.__code__) == 0
        assert monitor.get_local_events(slot, other.__code__) == 0
        assert monitor.get_local_events(slot, steps.__code__) == monitor.events.PY_START | monitor.events.PY_RESUME
if mod == 600:
    answer += sum(other())
""")
    app.run(1000)
    assert app.run(600) is None
    assert app.run(600) is None
    assert not list(app.script.parent.rglob('rediscover'))


def test_ambiguous_code_does_not_force_discovery(tmp_path, monkeypatch):
    callbacks = []
    monkeypatch.setattr(atexit, 'register', callbacks.append)
    script = str(tmp_path / 'main.py')
    root = compile('a, b = (i+2 for i in range(20)), (i+2 for i in range(20))\nanswer = sum(b)', script, 'exec')
    first, second = [item for item in root.co_consts if type(item) is type(root)]
    key = runner._generator_key(first)
    assert key == runner._generator_key(second)
    scope = {}
    try:
        runner._watch_generators(SimpleNamespace(run_cache_build=lambda: 1), script, str(tmp_path), (key,))
        exec(root, scope)
    finally:
        for callback in callbacks:
            callback()
    assert scope['answer'] == 230
    assert not (tmp_path / 'rediscover').exists()


def test_generation_signal_is_scoped_to_validated_pack(tmp_path):
    for folder in ('123', '456'):
        (tmp_path / folder).mkdir()
    source = (7, 8, 9)
    old = source, '123', ('__main__',), (), 0, (bytes(32),)
    new = source, '456', ('__main__',), (), 0, (bytes(32),)
    (tmp_path / '123' / 'rediscover').touch()
    retrain = set()
    assert runner._validate_manifest(tmp_path, old, source, retrain=retrain) is None
    assert retrain == {'__main__'}
    assert runner._validate_manifest(tmp_path, new, source) == (('__main__',), str(tmp_path / '456'))
    for invalid in ((), [], (1,), ('text',), (b'short',)):
        assert runner._validate_manifest(tmp_path, new[:5] + (invalid,), source) is None
    assert runner._validate_manifest(tmp_path, new, (0, 0, 0)) is None


def test_jump_only_has_no_effect_without_a_peer(app):
    app.script.write_text('def steps(mod):\n' + BODIES[0] + '\nanswer = sum(steps(mod))')
    assert app.run(1000) is None
    assert not list(app.script.parent.rglob('ready'))
    assert app.run(1)
    assert app.run(1) is None and len(app.installed) == 1


@pytest.mark.parametrize('tier0', [False, True])
def test_empty_peer_publication_still_observes_resumes(app, monkeypatch, tier0):
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(a, 2))
    app.script.write_text(program(BODIES[0]))
    assert app.run(1000)
    if tier0:
        ready, = app.script.parent.rglob('ready')
        record = marshal.loads(ready.read_bytes(), allow_code=False)
        assert record[6] == 'passthrough'
        ready.write_bytes(marshal.dumps(record[:6] + ('monitor',)))
        app.adapter.install_fused_np = lambda *args: None
        assert app.run(1) is None
    assert app.run(1)
    assert not app.installed


def watch_program():
    return """def factory(n):
    def inner():
        return n
    return inner
def steps(mod):
""" + BODIES[0] + """
answer = 0
for i in range(32):
    answer += bool(factory(i))
answer += sum(steps(mod))
"""


def test_declined_spawn_leaves_rediscovery_open(app, monkeypatch):
    app.script.write_text(watch_program())
    assert app.run(1000) is None
    calls = []
    with monkeypatch.context() as patch:
        patch.setattr(app.adapter, 'spawn_run_compiler', lambda *args: calls.append(args) or False)
        assert app.run(1) is None
    assert len(calls) == 1 and not Path(calls[0][1]).exists()
    assert list(app.script.parent.rglob('rediscover'))
    assert app.run(1)


@pytest.mark.parametrize("change", ["source", "root", "generation", "dependency", "layout"])
def test_stale_watch_never_stages_old_observations(app, change):
    app.script.write_text(watch_program())
    assert app.run(1000) is None
    ready, = app.script.parent.rglob('ready')
    record = marshal.loads(ready.read_bytes())
    pack = ready.parent / record[1]
    dep = ready.parent / 'dep.py'
    if change == 'dependency':
        dep.write_text('value = 2')
        inputs = (*record[3], (str(dep), runner.file_stamp(dep)))
        ready.write_bytes(marshal.dumps(record[:3] + (inputs,) + record[4:]))
    elif change == 'layout':
        layout = pack / 'layouts'
        layout.write_bytes(marshal.dumps(()))
        inputs = (('layouts', runner.file_stamp(layout)), *record[3])
        ready.write_bytes(marshal.dumps(record[:3] + (inputs, 0, record[5], 'layouts')))

    def replace(scope):
        if change == 'source':
            app.script.write_text('answer = 7')
        elif change == 'root':
            scope.pop('steps')
        elif change == 'generation':
            (ready.parent / '456').mkdir()
            ready.write_bytes(marshal.dumps((record[0], '456', *record[2:])))
        elif change == 'layout':
            layout.write_bytes(b'')
        else:
            dep.write_text('value = 12345')

    assert app.run(1, before_close=replace) is None
    assert (pack / 'rediscover').exists()
    assert not (ready.parent / '456' / 'rediscover').exists()
    assert not list(app.script.parent.rglob('feedback'))


def test_first_hot_start_can_promote_without_resumes(app):
    app.script.write_text(watch_program().replace('i % mod == 0', 'i < 0') +
                          '\nfor _ in range(mod): answer += sum(steps(mod))\n')
    assert app.run(1) is None
    [(code, entries)] = app.run(15)
    assert code.co_name == 'steps'
    assert entries and all(event == 1 for event, _ in entries)


def test_watch_preserves_another_cold_generator(app):
    app.script.write_text(watch_program() + """
def other(mod):
""" + BODIES[0] + """
answer += sum(other(1000))
""")
    assert app.run(1000) is None
    ready, = app.script.parent.rglob('ready')
    previous = marshal.loads(ready.read_bytes())
    assert len(previous[5]) == 2
    [(code, entries)] = app.run(1)
    assert entries and code.co_name == 'steps'
    current = marshal.loads(ready.read_bytes())
    assert current[2] == ('__main__',)
    assert set(current[5]) == set(previous[5]) - {runner._generator_key(code)}


@pytest.mark.parametrize('occupied', [3, 4, None])
def test_layout_and_hot_resume_share_one_tool(app, monkeypatch, occupied):
    from recompyler import _native_discovery
    app.script.write_text(watch_program())
    assert app.run(1000) is None
    ready, = app.script.parent.rglob('ready')
    record = marshal.loads(ready.read_bytes())
    pack = ready.parent / record[1]
    root = compile(app.script.read_bytes(), str(app.script), 'exec')
    target = next(c for c in root.co_consts if type(c) is type(root) and c.co_name == 'factory')
    layout = pack / 'layouts'
    layout.write_bytes(marshal.dumps(((runner._layout_key(root), runner._layout_key(target)),)))
    inputs = (('layouts', runner.file_stamp(layout)), *record[3])
    ready.write_bytes(marshal.dumps(record[:3] + (inputs, 0, record[5], 'layouts')))
    hits = []
    def install(adapter, fn):
        hits.append(fn.__name__)
        return SimpleNamespace(close=lambda: hits.append('closed'))
    monkeypatch.setattr(_native_discovery, '_indexed_region', install)
    monkeypatch.setattr(_native_discovery, '_indexed_producers', lambda fn: ())
    monitor = sys.monitoring
    used = []
    def check(scope):
        used.append([slot for slot in (4, 3) if slot != occupied and monitor.get_tool(slot)])
    if occupied is not None:
        monitor.use_tool_id(occupied, 'another tool')
    try:
        assert app.run(1000, before_close=check) is None
        assert not (pack / 'rediscover').exists()
        hot = app.run(1, before_close=check)
        assert hits == ['factory', 'closed'] * 2
        assert hot, 'layout suppressed resume feedback'
        [(code, entries)] = hot
        assert code.co_name == 'steps' and any(event == 2 for event, _ in entries)
        assert [len(slots) for slots in used] == [1, 1]
        assert all(monitor.get_tool(i) is None for i in (3, 4) if i != occupied)
        if occupied is not None:
            assert monitor.get_tool(occupied) == 'another tool'
    finally:
        if occupied is not None:
            monitor.free_tool_id(occupied)


@pytest.mark.parametrize('starts, size, hot', [(1, 3, False), (1, 128, True), (20, 0, True)])
def test_watched_generator_also_dispatches_layout_targets(tmp_path, monkeypatch, starts, size, hot):
    from recompyler import _native_discovery
    script = str(tmp_path / 'mixed.py')
    root = compile("""def left(): return 3
def right(): return 7
def steps(callback, n):
    base = callback()
    for i in range(n):
        yield base + i
answer = 0
for _ in range(starts):
    answer += sum(steps(left, 1))
answer += sum(steps(right, size))
""", script, 'exec')
    left, right, steps = (c for c in root.co_consts if type(c) is type(root))
    edges = [(runner._layout_key(steps), runner._layout_key(c)) for c in (left, right)]
    (tmp_path / 'layouts').write_bytes(marshal.dumps(edges))
    pending, hits = [], []
    monkeypatch.setattr(atexit, 'register', pending.append)
    def install(adapter, fn):
        hits.append(fn.__name__)
        return SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(_native_discovery, '_indexed_region', install)
    monkeypatch.setattr(_native_discovery, '_indexed_producers', lambda fn: ())
    try:
        runner._restore_layouts(SimpleNamespace(run_cache_build=lambda: 1), str(tmp_path), script,
                                use_recipes=False, keys=(runner._generator_key(steps),))
        scope = dict(starts=starts, size=size)
        exec(root, scope)
        assert scope['answer'] == 3 * starts + sum(range(7, 7 + size))
        assert hits == ['left', 'right']
        monitor = sys.monitoring
        tool, = (i for i in (4, 3) if monitor.get_tool(i) == 'recompyler layouts')
        assert monitor.get_events(tool) == 0
        assert monitor.get_local_events(tool, steps) == monitor.events.PY_START | monitor.events.PY_RESUME
    finally:
        for callback in reversed(pending):
            callback()
    assert (tmp_path / 'rediscover').exists() is hot


def test_joint_watch_checks_collisions_in_pruned_scopes(tmp_path, monkeypatch):
    script = str(tmp_path / 'subject.py')
    root = compile('answer = sum(i+1 for i in range(256))', script, 'exec')
    gen, = [c for c in root.co_consts if type(c) is type(root)]
    twin = gen.replace()
    hidden = root.replace(co_flags=0x80, co_consts=(twin,), co_qualname='hidden')
    root = root.replace(co_consts=(*root.co_consts, hidden))
    edges = [(runner._layout_key(hidden), (script, 'target', 20))]
    (tmp_path / 'layouts').write_bytes(marshal.dumps(edges))
    pending = []
    monkeypatch.setattr(atexit, 'register', pending.append)
    try:
        runner._restore_layouts(SimpleNamespace(run_cache_build=lambda: 1), str(tmp_path), script,
                                use_recipes=False, keys=(runner._generator_key(gen),))
        scope = {}
        exec(root, scope)
        monitor = sys.monitoring
        tool, = (i for i in (4, 3) if monitor.get_tool(i) == 'recompyler layouts')
        assert scope['answer'] == 32896
        assert all(monitor.get_local_events(tool, code) == 0 for code in (hidden, gen, twin))
    finally:
        for callback in reversed(pending):
            callback()
    assert not (tmp_path / 'rediscover').exists()


def _active_watch(app, source, first):
    app.script.write_text(source)
    assert app.run(first) is None
    ready, = app.script.parent.rglob('ready')
    record = marshal.loads(ready.read_bytes(), allow_code=False)
    assert record[6] == 'passthrough' and len(record[5]) == 1
    ready.write_bytes(marshal.dumps(record[:6] + ('monitor',)))
    app.adapter.install_fused_np = lambda *args: None
    return ready.parent / record[1] / 'rediscover'


@pytest.mark.parametrize('occupied', [3, 4, None])
@pytest.mark.parametrize('after_return', [False, True])
def test_active_monitor_retains_watched_resumes(app, occupied, after_return):
    marker = _active_watch(app, watch_program(), 1000)
    monitor = sys.monitoring
    owners = []
    def check(scope):
        owners.append([monitor.get_tool(slot) for slot in (4, 3)
                       if slot != occupied and monitor.get_tool(slot)])
        if after_return:
            tool, = (i for i in (4, 3) if monitor.get_tool(i) == 'recompyler run')
            assert not monitor.get_events(tool)
            assert len(list(scope['steps'](1))) == 256
    if occupied is not None:
        monitor.use_tool_id(occupied, 'external observer')
    try:
        assert app.run(1, background=False) is None and not marker.exists()
        assert app.run(1000) is None and not marker.exists()
        assert app.run(1000 if after_return else 1, before_close=check) is None
        assert marker.exists(), 'dense resume was hidden by the active monitor'
        assert owners == [['recompyler run']]
        assert all(monitor.get_tool(i) is None for i in (4, 3) if i != occupied)
        if occupied is not None:
            assert monitor.get_tool(occupied) == 'external observer'
    finally:
        if occupied is not None:
            monitor.free_tool_id(occupied)
    [(code, entries)] = app.run(1)
    assert code.co_name == 'steps' and any(event == 2 for event, _ in entries)


def test_active_monitor_counts_starts_per_run(app):
    program = watch_program().replace('i % mod == 0', 'i < 0')
    marker = _active_watch(app, program + '\nfor _ in range(mod): answer += sum(steps(mod))\n', 1)
    monitor = sys.monitoring
    monitor.use_tool_id(4, 'external observer')
    try:
        for _ in range(2):
            assert app.run(14) is None and not marker.exists()
        assert app.run(15) is None and marker.exists()
    finally:
        monitor.free_tool_id(4)


def test_active_monitor_rearming_calls_preserves_distinct_resume_sites(app):
    source = watch_program().replace('def steps(mod):', '''def work(i): return 3 * i
def steps(callback, mod):''').replace('sum(steps(mod))', 'sum(steps(work, mod))')
    source = source.replace('x = i * 3 + 4', 'x = callback(i) + 4').replace(
        'yield (x ^ y) + i + y', 'yield (x ^ y) + i + y\n            yield x + 3')
    marker = _active_watch(app, source, 1000)
    monitor = sys.monitoring
    def check(scope):
        tool, = (i for i in (4, 3) if monitor.get_tool(i) == 'recompyler run')
        flags = monitor.get_local_events(tool, scope['steps'].__code__)
        required = monitor.events.PY_START | monitor.events.PY_RESUME
        assert flags & required == required
        assert not monitor.get_local_events(tool, scope['work'].__code__) & monitor.events.PY_RESUME
    assert app.run(32, before_close=check) is None and not marker.exists()
    assert app.run(16, before_close=check) is None and marker.exists()


def test_shared_count_discounts_paused_resumes(app, monkeypatch):
    from recompyler import _native_discovery
    source = watch_program().replace(BODIES[0], """    for i in range(mod):
        yield (i*i + 13*i + 1) ^ (i*i + 7)""")
    marker = _active_watch(app, source, 1)
    monitor = sys.monitoring
    samples = []
    original = _native_discovery._may_have_stencil_loop
    def screen(code, ops):
        if code.co_name == 'steps':
            samples.append(code)
        return original(code, ops)
    monkeypatch.setattr(_native_discovery, '_may_have_stencil_loop', screen)
    def check(scope):
        tool, = (i for i in (4, 3) if monitor.get_tool(i) == 'recompyler run')
        assert monitor.get_events(tool) == 0
        generator = scope['steps'](32)
        for _ in range(15):
            next(generator)
        assert not samples
        # One resume in the script, fourteen local-only, then one global.
        # The watch reaches 16 while Tier-0 screens its second real sample.
        monitor.set_events(tool, monitor.events.PY_RESUME)
        try:
            next(generator)
        finally:
            monitor.set_events(tool, 0)
        assert samples == [scope['steps'].__code__]
    assert app.run(1, before_close=check) is None and marker.exists()


@pytest.mark.parametrize('active', [True, False])
def test_reused_code_keeps_watches_across_monitor_owners(tmp_path, monkeypatch, active):
    from recompyler import _run_training
    monitor = sys.monitoring
    script = str(tmp_path / 'subject.py')
    root = compile('answer = sum(i+1 for i in range(64))', script, 'exec')
    gen, = (c for c in root.co_consts if type(c) is type(root))
    keys = (runner._generator_key(gen),)
    adapter = SimpleNamespace(run_cache_build=lambda: 1, install_fused_np=lambda *a: None)
    pending, observed = [], []
    monkeypatch.setattr(atexit, 'register', pending.append)
    def external(code, offset):
        observed.append(offset)
        return monitor.DISABLE
    monitor.use_tool_id(3, 'external observer')
    try:
        monitor.register_callback(3, monitor.events.PY_RESUME, external)
        monitor.set_local_events(3, gen, monitor.events.PY_RESUME)
        for turn in range(2):
            pack = tmp_path / str(turn)
            pack.mkdir()
            try:
                if active:
                    _run_training.arm_training(
                        adapter, script, [], str(tmp_path), None, cache_dir=None, jit_mode='off',
                        policy='auto', use_recipes=False, tier0_only=True, retrain=set(),
                        show_stats=False, array_hits=None, t_start_ns=0, generator_watch=(str(pack), keys))
                else:
                    runner._watch_generators(adapter, script, str(pack), keys)
                scope = {}
                exec(root, scope)
                assert scope['answer'] == 2080
            finally:
                while pending:
                    pending.pop()()
            assert (pack / 'rediscover').exists()
            assert monitor.get_tool(3) == 'external observer' and monitor.get_tool(4) is None
            assert monitor.get_local_events(3, gen) == monitor.events.PY_RESUME
            assert len(observed) == 1
    finally:
        monitor.clear_tool_id(3)
        monitor.free_tool_id(3)


def test_active_monitor_with_no_free_tool_leaves_cache_intact(app):
    marker = _active_watch(app, watch_program(), 1000)
    monitor = sys.monitoring
    claimed = []
    try:
        for slot in (4, 3):
            monitor.use_tool_id(slot, 'active external')
            claimed.append(slot)
        assert app.run(1) is None and not marker.exists()
        assert all(monitor.get_tool(i) == 'active external' for i in claimed)
    finally:
        for slot in claimed:
            monitor.free_tool_id(slot)
    assert app.run(1) is None and marker.exists()


def test_exhausted_monitor_slots_preserve_warm_pack(app):
    app.script.write_text(program(BODIES[0]))
    assert app.run(1000)
    monitor = sys.monitoring
    claimed = []
    try:
        for slot in (4, 3):
            if monitor.get_tool(slot) is None:
                monitor.use_tool_id(slot, 'test occupied')
                claimed.append(slot)
        assert app.run(1) is None and app.installed
        assert not list(app.script.parent.rglob('rediscover'))
        assert all(monitor.get_tool(slot) == 'test occupied' for slot in claimed)
    finally:
        for slot in claimed:
            monitor.free_tool_id(slot)


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                    reason="requires fork native frames")
@pytest.mark.parametrize('body', BODIES, ids=['function', 'expression'])
def test_cli_trained_peer_stays_native_while_resume_becomes_hot(tmp_path, monkeypatch, body):
    from test_typed_run_cli import invoke, wait_for_publication

    monkeypatch.setenv('RECOMPYLER_ENTRY_STATS', '1')
    script = tmp_path / 'mixed.py'
    script.write_text(f"""import sys
def steady(mod):
{BODIES[0]}
def steps(mod):
{body}
print(sum(steady(1)), sum(steps(int(sys.argv[1]))))
""")

    def run(mod):
        plain = invoke(tmp_path, script, mod, plain=True)
        trial = invoke(tmp_path, '--stats', script, mod)
        assert trial.returncode == plain.returncode == 0, trial.stderr
        assert trial.stdout == plain.stdout
        return [line for line in trial.stderr.splitlines()
                if b'event=resume' in line and b'attempts=256 deopts=0' in line]

    run('1000')
    first = wait_for_publication(tmp_path)
    for mod in ('1000', '1'):
        rows = run(mod)
        assert len(rows) == 1 and b"entry='steady'" in rows[0], rows
    run('1')
    wait_for_publication(tmp_path, before=first)
    rows = run('1')
    assert len(rows) == 2 and any(b"entry='steady'" in row for row in rows), rows

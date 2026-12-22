"""A fresh interpreter can install typed native bodies without running LLVM codegen."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from recompyler.ir import typed


def test_missing_optional_type_guards_have_distinct_bindings(monkeypatch):
    from recompyler.ir._typed_cache_bindings import Bindings
    from recompyler.ir.typed_loader import _RuntimeObjects

    monkeypatch.delitem(sys.modules, "array", raising=False)
    monkeypatch.delitem(sys.modules, "itertools", raising=False)
    runtime = _RuntimeObjects({}, None)
    fn = test_missing_optional_type_guards_have_distinct_bindings
    bindings = Bindings(fn, fn.__code__, (0, 0), runtime)
    addresses, keepalive = bindings.resolve_objects({
        "a": [["runtime", "array.array"]],
        "b": [["runtime", "itertools.count"]],
    }, {})
    assert len(keepalive) == 2
    assert addresses["a"] != addresses["b"]
    assert "array" not in sys.modules and "itertools" not in sys.modules


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_native_cache_across_processes(tmp_path):
    script = tmp_path / "workload.py"
    script.write_text(textwrap.dedent("""
        import sys
        from recompyler.ir import typed

        def loop(values):
            total = 0
            for i in range(len(values)):
                total += values[i]
            return total

        def literal():
            return ('an exact constant', b'with a private address')

        def attribute(obj):
            return obj.worker_g_private_attribute

        def sub(x):
            return x + 2

        def inline(x):
            return sub(x)

        def sliced(x):
            return x[1:3]

        class Attribute:
            def __getattribute__(self, name):
                assert name is attribute.__code__.co_names[0]
                return 42

        def gen():
            for i in range(3):
                yield i

        def outer():
            return (i for i in range(3))

        def float_ratio(x):
            return x.as_integer_ratio()

        class Values:
            def __init__(self):
                self.indices = []

            def __len__(self):
                return 3

            def __getitem__(self, index):
                self.indices.append(index)
                return index + 10

        warm = sys.argv[1] == 'load'
        if not warm:
            for _ in range(30):
                assert loop([1, 2, 3]) == 6
                assert inline(10) == 12
                assert sliced('abcd') == 'bc'
        else:
            def fail(*args, **kwargs):
                raise AssertionError('warm cache invoked the compiler')
            typed._emit_with_feedback = fail
            typed.Plan = fail
        for function in (loop, literal, gen, outer, float_ratio, attribute, inline, sliced):
            entries = typed.compile_typed(function, cache=sys.argv[2], cache_only=warm,
                                          generators=function in (gen, outer))
            if function is loop:
                assert {entry[0] for entry in entries} == {1, 4}
            assert typed._HANDLES[function].active
        assert loop([1, 2, 3]) == 6
        assert literal() is literal.__code__.co_consts[1]
        assert list(gen()) == [0, 1, 2]
        assert list(outer()) == [0, 1, 2]
        assert float_ratio(0.75) == (3, 4)
        assert attribute(Attribute()) == 42
        assert inline(10) == 12
        assert sliced('abcd') == 'bc'
        try:
            float_ratio(float('inf'))
        except OverflowError:
            pass
        else:
            raise AssertionError('native float guard swallowed OverflowError')

        values = Values()
        assert loop(values) == 33
        assert values.indices == [0, 1, 2]
        events = []
        def trace(frame, event, arg):
            if frame.f_code is loop.__code__:
                events.append((event, arg))
                return trace
        sys.settrace(trace)
        try:
            assert loop([1, 2, 3]) == 6
        finally:
            sys.settrace(None)
        assert events[0][0] == 'call' and events[-1] == ('return', 6)
        assert sum(event == 'line' for event, _ in events) >= 3
        assert loop([1, 2, 3]) == 6

        if warm:
            # Copying the function with the same code and a different globals
            # dict must use the new frame's scope, including rebinding range.
            import marshal
            import types
            twin_code = marshal.loads(marshal.dumps(loop.__code__))
            assert twin_code is not loop.__code__
            twin = types.FunctionType(twin_code, dict(globals(), range=lambda n: [1]))
            typed.compile_typed(twin, cache=sys.argv[2], cache_only=True)
            assert twin([1, 2, 3]) == 2

            def expect_miss(function):
                try:
                    typed.compile_typed(function, cache=sys.argv[2], cache_only=True)
                except typed.UnsupportedBytecode:
                    assert function not in typed._HANDLES
                else:
                    raise AssertionError('unsafe cache record installed')

            typed._HANDLES.pop(inline).close()
            def replacement(x):
                return x + 5
            sub.__code__ = replacement.__code__
            expect_miss(inline)
            assert inline(10) == 15

            # Files with incomplete/corrupted native objects fall back safely.
            from pathlib import Path
            for path in Path(sys.argv[2]).glob('*.native'):
                path.write_bytes(path.read_bytes()[:-1])
            typed._HANDLES.pop(literal).close()
            expect_miss(literal)
            assert literal() is literal.__code__.co_consts[1]
    """), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(Path(typed.__file__).resolve().parents[2]))
    for mode in ("compile", "load"):
        process = subprocess.run(
            [sys.executable, "-X", "faulthandler", str(script), mode, str(tmp_path / "cache")],
            env=env, capture_output=True, text=True,
        )
        assert process.returncode == 0, process.stdout + process.stderr


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_cache_does_not_publish_a_body_for_replaced_code(tmp_path, monkeypatch):
    def target():
        return "old"

    def replacement():
        return "new"

    original = target.__code__
    plan = typed.Plan

    def replace_during_planning(function):
        function.__code__ = replacement.__code__
        try:
            return plan(function)
        finally:
            function.__code__ = original

    monkeypatch.setattr(typed, "Plan", replace_during_planning)
    with pytest.raises(typed.UnsupportedBytecode):
        typed.compile_typed(target, install=False, cache=tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert target() == "old"


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_cache_key_does_not_read_arbitrary_buffers(tmp_path):
    buffer_calls = []

    class Buffer:
        def __buffer__(self, flags):
            buffer_calls.append(flags)
            return memoryview(b"ordinary constant")

    def target():
        return "ordinary constant"

    marker = Buffer()
    constants = tuple(marker if value == "ordinary constant" else value
                      for value in target.__code__.co_consts)
    target.__code__ = target.__code__.replace(co_consts=constants)
    with pytest.raises(typed.UnsupportedBytecode):
        typed.compile_typed(target, cache=tmp_path, cache_only=True)
    assert not buffer_calls
    assert target() is marker


def _snapshot_constant():
    return b'constant owned by an inlined code object'


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_cache_resolves_inlined_constants_from_one_code_snapshot(tmp_path, monkeypatch):
    import marshal
    from recompyler.ir import typed_cache

    original = _snapshot_constant.__code__
    replacement = marshal.loads(marshal.dumps(original))
    index = original.co_consts.index(b'constant owned by an inlined code object')
    assert replacement.co_consts[index] is not original.co_consts[index]
    monkeypatch.setattr(typed, "_DEOPT_TRACE", None)
    monkeypatch.setattr(typed, "_SYNC_TRACE", None)
    cache = typed._cache_for(tmp_path, _snapshot_constant, original, False)
    qualified = ("qualified", _snapshot_constant.__module__, _snapshot_constant.__qualname__, "function")
    code = ("function-code", qualified, typed_cache._code_digest(original))
    assert cache._resolve(code)[0] is original

    monkeypatch.setattr(_snapshot_constant, "__code__", replacement)
    assert cache._resolve(("constant", code, (index,)))[0] is original.co_consts[index]

@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_lazy_module_cache_across_processes(tmp_path):
    from hashlib import sha256
    import marshal

    script = tmp_path / "lazy_workload.py"
    script.write_text(textwrap.dedent("""
        import sys

        def called():
            return b'a source-owned constant for worker H'

        def unused():
            return 'never entered'

        def stale():
            return 'original'

        def generator():
            yield 6
            yield 7

        def outer():
            return (x for x in range(2))

        def ratio(x):
            return x.as_integer_ratio()

        module = sys.modules[__name__]
        directory = sys.argv[2]
        if sys.argv[1] == 'prepare':
            from recompyler.ir.typed import compile_typed
            from recompyler.ir.typed_cache import publish_module
            for function in (called, unused, stale, generator, outer, ratio):
                compile_typed(function, install=False, cache=directory,
                              generators=function in (generator, outer))
            assert publish_module(module, directory, generators=True) >= 5
        else:
            from recompyler.ir.typed_loader import install_module
            assert 'recompyler.ir.typed' not in sys.modules
            assert 'llvmlite' not in sys.modules
            with install_module(module, directory) as session:
                if sys.argv[1] == 'stale_build':
                    assert session.stats['registered'] == 0
                else:
                    assert session.stats['registered'] >= 6
                assert session.stats['loaded'] == 0
                if sys.argv[1] in ('damaged', 'stale_build'):
                    assert called() is called.__code__.co_consts[0]
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 0
                    assert session.stats['rejected'] == (sys.argv[1] == 'damaged')
                elif sys.argv[1] == 'replace':
                    from pathlib import Path
                    pack, = Path(directory).glob('*.typed-module')
                    replacement = pack.with_suffix('.incoming')
                    replacement.write_bytes(pack.read_bytes())
                    replacement.replace(pack)
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 1
                elif sys.argv[1] == 'deep':
                    def control():
                        return b'a source-owned constant for worker H'

                    def nested(depth, function):
                        if depth:
                            return nested(depth - 1, function)
                        return function()

                    sys.setrecursionlimit(90)
                    for depth in range(90):
                        try:
                            nested(depth, control)
                        except RecursionError:
                            break
                    assert nested(depth - 1, called) == control()
                    assert called() == control()
                    assert session.stats['loaded'] == 1
                elif sys.argv[1] == 'builtins':
                    import builtins
                    previous = builtins.len
                    effects = []

                    def observe_length(value):
                        effects.append(value)
                        return previous(value)

                    builtins.len = observe_length
                    try:
                        assert called() == b'a source-owned constant for worker H'
                    finally:
                        builtins.len = previous
                    assert effects == []
                    assert session.stats['loaded'] == 0
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 1
                elif sys.argv[1] == 'signal':
                    import signal
                    from recompyler.ir import typed_loader
                    link = typed_loader._ModuleImage.link

                    def interrupt(signum, frame):
                        raise TimeoutError('application signal')

                    def interrupt_during_load(image, entry, function, code):
                        signal.raise_signal(signal.SIGINT)
                        return link(image, entry, function, code)

                    signal.signal(signal.SIGINT, interrupt)
                    typed_loader._ModuleImage.link = interrupt_during_load
                    try:
                        called()
                    except TimeoutError as error:
                        assert str(error) == 'application signal'
                    else:
                        raise AssertionError('the loader swallowed the application signal')
                elif sys.argv[1] == 'audit':
                    events = []
                    sys.addaudithook(lambda event, _: events.append(event))
                    assert called() == b'a source-owned constant for worker H'
                    assert events == []
                    assert session.stats['loaded'] == 0
                else:
                    events = []
                    def trace(frame, event, arg):
                        if frame.f_code is called.__code__:
                            events.append(event)
                            return trace
                    sys.settrace(trace)
                    try:
                        assert called() is called.__code__.co_consts[0]
                    finally:
                        sys.settrace(None)
                    assert events == ['call', 'line', 'return']
                    assert session.stats['loaded'] == 0

                    assert called() is called.__code__.co_consts[0]
                    assert called() is called.__code__.co_consts[0]
                    assert session.stats['loaded'] == 1
                    assert session.stats['functions_loaded'] == 1

                    # Keep the indexed name and source line while changing code.
                    # A fresh registration must still reject it before native work.
                    session.close()
                    stale.__code__ = stale.__code__.replace(co_consts=('changed',))
                    with install_module(module, directory) as second:
                        assert stale() == 'changed'
                        assert stale() == 'changed'
                        assert second.stats['loaded'] == 0
                        assert second.stats['rejected'] == 1
                        assert list(generator()) == [6, 7]
                        assert list(outer()) == [0, 1]
                        assert ratio(0.75) == (3, 4)
                        try:
                            ratio(float('inf'))
                        except OverflowError:
                            pass
                        else:
                            raise AssertionError('cached leaf swallowed OverflowError')
                        assert second.stats['loaded'] > 0
            assert 'recompyler.ir.typed' not in sys.modules
            assert 'llvmlite' not in sys.modules
    """), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(Path(typed.__file__).resolve().parents[2]))
    directory = tmp_path / "cache"
    for mode in ("prepare", "warm", "replace", "deep", "builtins", "signal", "audit", "damaged", "stale_build"):
        if mode == "damaged":
            pack, = directory.glob("*.typed-module")
            data = pack.read_bytes()
            end = 36 + int.from_bytes(data[:4], "little")
            signature, name, size, index = marshal.loads(data[36:end], allow_code=False)
            _, groups = next(record for (qualname, _), record in index.items() if qualname == "called")
            offset, _, _ = groups[0][2][0][2]
            start = end + offset
            pack.write_bytes(data[:start] + bytes([data[start] ^ 1]) + data[start + 1:])
        elif mode == "stale_build":
            signature = (signature[0], b"wrong fork build", *signature[2:])
            header = marshal.dumps((signature, name, size, index))
            pack.write_bytes(len(header).to_bytes(4, "little") + sha256(header).digest()
                             + header + data[end:])
        process = subprocess.run(
            [sys.executable, "-X", "faulthandler", str(script), mode, str(directory)],
            env=env, capture_output=True, text=True,
        )
        assert process.returncode == 0, process.stdout + process.stderr


@pytest.mark.skipif(not typed._on_fork() or sys.platform != "win32",
                    reason="requires the Windows typed cache adapter")
def test_module_payload_checksum():
    from hashlib import sha256
    from recompyler import _source_frames_native as frames
    from recompyler.ir import _fork_entry_native as native

    assert frames.FRAME_CACHE_ABI == native.FRAME_CACHE_ABI
    cache_payload_digest = native.cache_payload_digest

    data = b"123456789"
    checksum = cache_payload_digest(data)
    assert checksum in (bytes.fromhex("839206e3"), sha256(data).digest())
    assert cache_payload_digest(b"123456788") != checksum


@pytest.mark.skipif(not typed._on_fork(), reason="typed disk cache uses fork native frames")
def test_training_run_publishes_only_hot_entries_and_guards_types(tmp_path):
    from hashlib import sha256
    import json
    import marshal
    import shutil

    module = tmp_path / "trained_target.py"
    module.write_text(textwrap.dedent("""\
        def hot(a, b):
            c = a + b
            c = c + b
            c = c + b
            return c

        def never(a, b):
            return a + b

        def untyped():
            return 'no adaptive input'

        def add_items(values):
            return values[0] + values[1]

        x, y = 0.5, 0.75

        def add_globals():
            return x + y

        def wrapper(a, b):
            return hot(a, b)

        def contains(item, choices):
            return item in choices

        def loop(n):
            total = 0
            for i in range(n):
                total += i
            return total

        def outer(x):
            def unused_gen():
                yield 6
            # Enough work per resume that training keeps the generator native.
            return (x + n + (n * n - n * n) * (n + 1) * (n + 2) for n in range(2))

        def cold_branch(a, n):
            total = a
            if n:
                for i in range(n):
                    total += i
            return total + a
    """), encoding="utf-8")
    script = tmp_path / "training_driver.py"
    script.write_text(textwrap.dedent("""\
        import os
        from decimal import Decimal
        import trained_target as target

        inputs = os.environ['TRAINING_INPUTS']
        if inputs == 'unused':
            pass
        elif inputs in ('single', 'replace'):
            if inputs == 'replace':
                from pathlib import Path
                pack, = Path('trained').glob('*.typed-module')
                replacement = pack.with_suffix('.incoming')
                replacement.write_bytes(pack.read_bytes())
                replacement.replace(pack)
            assert target.hot(0.5, 0.75) == 2.75
        elif inputs == '1':
            for _ in range(100):
                assert target.hot(0.5, 0.75) == 2.75
                assert target.untyped() == 'no adaptive input'
                assert target.contains(1, {1, 2})
                assert target.add_items([0.5, 0.75]) == 1.25
                assert target.add_globals() == 1.25
                assert target.wrapper(0.5, 0.75) == 2.75
                assert target.cold_branch(1, 0) == 2
                assert list(target.outer(0.75)) == [0.75, 1.75]
            assert target.loop(200) == 19900
        else:
            assert target.hot(0.5, 0.75) == 2.75
            assert target.hot(Decimal('0.5'), Decimal('0.75')) == Decimal('2.75')
            assert type(target.hot(Decimal('0.5'), Decimal('0.75'))) is Decimal
            assert target.hot('x', 'y') == 'xyyy'
            assert target.add_items([0.5, 0.75]) == 1.25
            assert target.add_globals() == 1.25
            target.x, target.y = 1, 2
            for result in (target.add_items([1, 2]), target.add_globals(), target.wrapper(0, 1)):
                assert type(result) is int and result == 3, repr(result)
            assert target.add_items([1, 0.75]) == 1.75
            assert target.add_items((1, 2)) == 3
            assert target.loop(90) == 4005
            assert list(target.outer(1.5)) == [1.5, 2.5]
            assert target.never(3, 4) == 7
            assert target.cold_branch(1, 10) == 47
            try:
                target.hot(1.0, 'bad')
            except TypeError as error:
                assert str(error) == "unsupported operand type(s) for +: 'float' and 'str'"
            else:
                raise AssertionError('the cached arithmetic accepted incompatible inputs')
        if os.environ['NATIVE_WARM'] == '1':
            import sys
            assert '_recompyler_fork' in sys.modules
            assert 'recompyler' not in sys.modules
            assert 'recompyler.ir' not in sys.modules
            assert 'recompyler._source_frames_native' not in sys.modules
            assert 'recompyler.ir.typed_loader' not in sys.modules
            assert 'recompyler.ir._typed_cache_bindings' not in sys.modules
            assert 'llvmlite' not in sys.modules
        os.chdir('after')
        print('exact')
    """), encoding="utf-8")
    (tmp_path / 'after').mkdir()
    source = Path(typed.__file__).resolve().parents[2]
    launcher = source.parent / "tools" / "launch_typed_cache.py"
    checkout = tmp_path / "src"
    shutil.copytree(source, checkout, ignore=shutil.ignore_patterns("__pycache__"))
    directory = tmp_path / "trained"
    env = dict(os.environ, PYTHONPATH=str(checkout), PYTHON_JIT="0")

    def run(mode, training_inputs, *, missing=False, pythonpath=None):
        targets = module.stem + (',worker_j_missing_target' if missing else '')
        result = subprocess.run(
            [sys.executable, str(launcher), mode, str(script), targets, directory.name],
            cwd=tmp_path,
            env=dict(env, PYTHONPATH=pythonpath or str(checkout), TRAINING_INPUTS=training_inputs,
                     NATIVE_WARM="1" if mode == "warm" else "0"),
            capture_output=True, text=True, timeout=90,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == ("" if mode == "prepare" else "exact\n")
        return json.loads(next(line[8:] for line in result.stderr.splitlines()
                               if line.startswith("ACCOUNT ")))

    assert run("prepare", "0")["published"] > 0
    assert run("warm", "0")["registered"] == 0

    trained = run("train", "1")
    assert trained["published"] >= 2
    pack, = directory.glob("*.typed-module")
    data = pack.read_bytes()
    end = 36 + int.from_bytes(data[:4], "little")
    signature, module_name, payload_size, index = marshal.loads(data[36:end], allow_code=False)
    records = {qualname: groups for (qualname, _), (_, groups) in index.items()}
    assert {"hot", "add_globals"} <= records.keys()
    assert "never" not in records
    assert "untyped" not in records
    assert "contains" not in records
    assert {entry[0] for group in records["loop"] for entry in group[2]} == {4}
    nested, = (group for group in records["outer"] if group[0])
    assert {entry[0] for entry in nested[2]} == {1, 2}
    if "cold_branch" in records:
        assert {entry[0] for group in records["cold_branch"] for entry in group[2]} == {1}

    warm = run("warm", "0", missing=True)
    assert warm["functions_loaded"] >= 2
    assert warm["rejected"] == 0

    unused = run("warm", "unused")
    assert unused["registered"] == warm["registered"]
    assert unused["loaded"] == unused["rejected"] == 0
    assert run("warm", "replace")["loaded"] == 1

    shadow = tmp_path / "shadow/recompyler"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("", encoding="utf-8")
    search = os.pathsep.join((str(shadow.parent), str(checkout)))
    assert run("warm", "single", pythonpath=search)["registered"] == 0

    original_source = module.read_text(encoding="utf-8")
    module.write_text(original_source.replace("c = a + b", "c = b + a", 1), encoding="utf-8")
    stale_code = run("warm", "single")
    assert stale_code["registered"] == warm["registered"]
    assert stale_code["loaded"] == 0 and stale_code["rejected"] == 1
    module.write_text(original_source, encoding="utf-8")

    offset, _, _ = records["hot"][0][2][0][2]
    start = end + offset
    pack.write_bytes(data[:start] + bytes([data[start] ^ 1]) + data[start + 1:])
    damaged = run("warm", "single")
    assert damaged["registered"] == warm["registered"]
    assert damaged["loaded"] == 0 and damaged["rejected"] == 1

    pack.write_bytes(data[:4] + bytes([data[4] ^ 1]) + data[5:])
    assert run("warm", "single")["registered"] == 0
    # Format, loaded DLL build, compiler digest, adapter build and file stamps.
    for field in (0, 1, 3, 4, 5):
        stale = (*signature[:field], b"wrong fingerprint", *signature[field + 1:])
        header = marshal.dumps((stale, module_name, payload_size, index))
        pack.write_bytes(len(header).to_bytes(4, "little") + sha256(header).digest() + header + data[end:])
        assert run("warm", "single")["registered"] == 0

    # An edit after building and training must invalidate an existing pack,
    # including a same-size edit for which the last-write time was restored.
    pack.write_bytes(data)
    compiler = checkout / "recompyler" / "ir" / "typed.py"
    original = compiler.read_bytes()
    stamp = compiler.stat()
    changed = original.replace(b"CPython", b"CPYTHON", 1)
    assert changed != original
    compiler.write_bytes(changed)
    os.utime(compiler, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert run("warm", "single")["registered"] == 0
    assert run("train", "1")["published"] == 0
    assert pack.read_bytes() == data
    compiler.write_bytes(original)

    assert run("train", "1")["published"] == trained["published"]
    assert run("warm", "single")["loaded"] == 1
    provider, = (checkout / "recompyler").glob("_source_frames_native*.pyd")
    provider_data = provider.read_bytes()
    provider.write_bytes(provider_data + b"changed provider")
    assert run("warm", "single")["registered"] == 0
    provider.write_bytes(provider_data)

    # Reuse the destination with a workload that has no repeated entries.
    script.write_text("import trained_target\nprint('exact')\n", encoding="utf-8")
    assert run("train", "1")["published"] == 0
    assert run("warm", "0")["registered"] == 0


@pytest.mark.skipif(not typed._on_fork(), reason="typed lowering uses fork native frames")
def test_float_training_does_not_convert_integer_container_elements():
    def add_items(values):
        return values[0] + values[1]

    for _ in range(100):
        assert add_items([0.5, 0.75]) == 1.25
    typed.compile_typed(add_items)
    result = add_items([1, 2])
    assert type(result) is int and result == 3
    result = add_items((1, 2))
    assert type(result) is int and result == 3
    assert add_items([1, 0.75]) == 1.75


def test_compiler_digest_ignores_line_endings(tmp_path):
    from recompyler.ir import _fork_entry_build as build

    source = Path(build.__file__).resolve().parent
    lf, crlf = tmp_path / 'lf' / 'ir', tmp_path / 'crlf' / 'ir'
    lf.mkdir(parents=True)
    crlf.mkdir(parents=True)
    for name in build._COMPILER_FILES:
        text = (source / name).read_bytes().replace(b'\r\n', b'\n')
        (lf / name).write_bytes(text)
        (crlf / name).write_bytes(text.replace(b'\n', b'\r\n'))
    provider = tmp_path / 'provider.pyd'
    provider.write_bytes(b'provider\r\nbytes')
    assert build.compiler_digest(lf, provider) == build.compiler_digest(crlf, provider)
    for module in ('_stencil_compile.py', '_element_graph.py'):
        planner = crlf.parent / module
        original = planner.read_bytes()
        planner.write_bytes(original + b'\r\n# edit\r\n')
        assert build.compiler_digest(lf, provider) != build.compiler_digest(crlf, provider)
        planner.write_bytes(original)
    (crlf / 'typed.py').write_bytes((crlf / 'typed.py').read_bytes() + b'\r\n# edit\r\n')
    assert build.compiler_digest(lf, provider) != build.compiler_digest(crlf, provider)


@pytest.mark.skipif(sys.platform != "win32" or '_recompyler_fork' not in sys.builtin_module_names,
                    reason="needs a console with the built-in warm adapter")
def test_adapter_prefers_checkout_build_unless_builtin_matches(tmp_path):
    import _imp

    source = Path(typed.__file__).resolve().parents[2]
    name = '_recompyler_fork' + _imp.extension_suffixes()[0]
    root = tmp_path / 'src'
    (root / 'recompyler').mkdir(parents=True)
    for filename in ('_recompyler_adapter.py', name):
        (root / filename).write_bytes((source / filename).read_bytes())
    probe = textwrap.dedent("""
        import sys, _imp
        if sys.argv[1] == 'stamp':
            class Spec:
                name, origin = '_recompyler_fork', 'built-in'
            builtin = _imp.create_builtin(Spec())  # before the adapter loads the file
            import _recompyler_adapter as a
            print(a._builtin_stamp(builtin, a._root()))
        else:
            import runpy
            launcher = runpy.run_path(sys.argv[2], run_name='launcher')
            chosen = launcher['warm_adapter']()  # the warm path's inlined choice
            import _recompyler_adapter as a
            assert sys.modules['_recompyler_fork'] is a.adapter is chosen
            print(getattr(a.adapter, '__file__', 'built-in'))
    """)
    launcher = source.parent / 'tools' / 'launch_typed_cache.py'
    env = dict(os.environ, PYTHONPATH=str(root), PYTHON_JIT='0')

    def run(mode):
        result = subprocess.run([sys.executable, '-c', probe, mode, str(launcher)], env=env, cwd=tmp_path,
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    stamp = root / (name + '.stamp')
    assert run('which') == str(root / name)  # no stamp: the checkout's build
    stamp.write_text('0' * 64 + ' stale\n', encoding='ascii')
    assert run('which') == str(root / name)  # built from other sources
    stamp.write_text(run('stamp') + '\n', encoding='ascii')
    assert run('which') == 'built-in'  # same sources: no DLL load


def test_training_leaves_short_generator_steps_interpreted():
    from recompyler.ir.typed_cache import _GENERATOR_MIN_STEP, _generator_step

    def best(table, hm, bm):
        return max(table[h | b] for h in hm for b in bm)

    def heavy(xs):
        for x in xs:
            y = x * 2 + 1
            z = y * y - x
            w = (z ^ y) & 255
            yield w + z + y + x

    genexpr = next(c for c in best.__code__.co_consts if hasattr(c, 'co_code'))
    assert _generator_step(genexpr) < _GENERATOR_MIN_STEP
    assert _generator_step(heavy.__code__) >= _GENERATOR_MIN_STEP
    assert _generator_step(best.__code__) is None


def test_warm_signature_tracks_every_compiler_input(tmp_path):
    """A new header must neither disable the cache nor escape validation."""
    import ctypes
    if sys.platform != "win32" or not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"):
        pytest.skip("requires the Windows native frame fork")
    from recompyler.ir import _fork_entry_build as build, _fork_entry_native as native
    from recompyler import _source_frames_native as frames
    package = tmp_path / "recompyler"
    ir = package / "ir"
    ir.mkdir(parents=True)
    files = [package / Path(frames.__file__).name, *(ir / name for name in build._COMPILER_FILES)]
    for path in files:
        path.write_bytes(b"test")
    signature = native.cache_signature(str(tmp_path))
    assert signature is not None
    for path in files:
        path.unlink()
        assert native.cache_signature(str(tmp_path)) is None, path.name
        path.write_bytes(b"replacement")
        current = native.cache_signature(str(tmp_path))
        assert current is not None and current != signature, path.name
        signature = current

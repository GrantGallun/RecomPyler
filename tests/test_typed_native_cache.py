"""A fresh interpreter can install typed native bodies without running LLVM codegen."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from recompyler.ir import typed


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
    for mode in ("prepare", "warm", "deep", "builtins", "signal", "audit", "damaged", "stale_build"):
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

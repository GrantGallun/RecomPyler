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

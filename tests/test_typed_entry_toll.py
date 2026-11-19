"""Callback-free typed starts keep CPython's real frame and observer behavior."""
import ctypes
import sys
import types
import weakref

import pytest

from recompyler.ir import typed


pytestmark = pytest.mark.skipif(
    not typed._on_fork() or not hasattr(ctypes.pythonapi, "PyUnstable_RPFunction_SetNative"),
    reason="direct native start registration required",
)


def _install(function):
    [(event, _, lowered)] = typed.compile_typed(function)
    handle = typed._HANDLES.pop(function)
    assert event == 1 and handle.active
    return handle, lowered


def test_direct_leaf_preserves_binding_identity_and_code_replacement():
    default = object()

    def select(first, /, *, selected=default):
        return selected

    original = select.__code__
    handle, lowered = _install(select)
    try:
        assert lowered.engine.get_function_address("typed_leaf_entry")
        assert select.__code__ is original
        assert select(None) is default
        marker = object()
        assert select(None, selected=marker) is marker
        with pytest.raises(TypeError):
            select()
        with pytest.raises(TypeError):
            select(first=None)
        def replacement(first, /, *, selected=default):
            return first
        select.__code__ = replacement.__code__
        assert not handle.active
        assert select(marker) is marker
        select.__code__ = original
        assert handle.active
    finally:
        handle.close()


def test_direct_leaf_hands_global_and_local_observers_to_cpython():
    def leaf(x):
        return x

    marker = object()
    handle, lowered = _install(leaf)
    try:
        assert lowered.engine.get_function_address("typed_leaf_entry")
        events = []

        def trace(frame, event, arg):
            if frame.f_code is leaf.__code__:
                events.append((event, arg))
                return trace

        previous_trace = sys.gettrace()
        try:
            sys.settrace(trace)
            assert leaf(marker) is marker
        finally:
            sys.settrace(previous_trace)
        assert events[0][0] == "call"
        assert events[-1] == ("return", marker)

        monitoring = sys.monitoring
        return_event = monitoring.events.PY_RETURN
        tool_id = next(i for i in range(6) if monitoring.get_tool(i) is None)
        returns = []
        monitoring.use_tool_id(tool_id, "typed-entry-toll")
        try:
            monitoring.register_callback(tool_id, return_event,
                                         lambda code, offset, value: returns.append((code, value)))
            monitoring.set_local_events(tool_id, leaf.__code__, return_event)
            assert leaf(marker) is marker
            assert returns == [(leaf.__code__, marker)]
            monitoring.set_local_events(tool_id, leaf.__code__, 0)
            assert leaf(marker) is marker
            assert len(returns) == 1
        finally:
            monitoring.set_local_events(tool_id, leaf.__code__, 0)
            monitoring.free_tool_id(tool_id)
    finally:
        handle.close()


def test_direct_frame_registration_checks_function_and_pins_owner_through_close():
    def target(x):
        return x

    twin = types.FunctionType(target.__code__, target.__globals__)
    entry_type = ctypes.PYFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    calls = []
    retired = []

    class Owner:
        def __del__(self):
            retired.append(True)

    owner = Owner()
    owner_ref = weakref.ref(owner)

    @entry_type
    def entry(thread, frame, event, owner, result):
        calls.append(event)
        handle.close()
        calls.append(owner_ref() is not None)
        return 0

    register = ctypes.pythonapi.PyUnstable_RPFunction_SetNative
    register.argtypes = (ctypes.py_object, ctypes.py_object, ctypes.c_void_p, ctypes.py_object)
    register.restype = ctypes.py_object
    address = ctypes.cast(entry, ctypes.c_void_p)
    with pytest.raises(ValueError, match="source code changed"):
        register(target, (lambda x: x).__code__, address, owner)
    handle = register(target, target.__code__, address, owner)
    del owner
    try:
        marker = object()
        assert twin(marker) is marker
        assert calls == []
        assert target(marker) is marker
        assert calls == [1, True]
        assert not handle.active
        assert retired == [True]
        assert target(marker) is marker
        assert calls == [1, True]
    finally:
        handle.close()


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "_PyRP_FaultNextInstruction"),
                    reason="native CALL error offsets required")
def test_direct_float_ratio_preserves_exact_results_and_fallbacks():
    import math
    import statistics
    from decimal import Decimal
    from fractions import Fraction

    calls = []

    class FloatSubclass(float):
        def as_integer_ratio(self):
            calls.append(self)
            return (7, 3)

    class Integral:
        numerator = 19
        denominator = 4

    samples = [
        0.0, -0.0, 0.1, -0.1, 17.5, -8.0,
        math.ldexp(1.0, -63), math.ldexp(1.0, -64),
        math.nextafter(1.0, 0.0), math.nextafter(1.0, math.inf),
        math.ldexp(1.0, -1022), math.ldexp(1.0, -1074),
        sys.float_info.max, -sys.float_info.max, math.inf, -math.inf, math.nan,
        2 ** 200, Decimal("0.1"), Fraction(4, 5), FloatSubclass(1.0), Integral(),
    ]
    exact_ratio = statistics._exact_ratio
    expected = [exact_ratio(x) for x in samples]
    calls.clear()

    handle, lowered = _install(exact_ratio)
    try:
        assert lowered.engine.get_function_address("typed_leaf_entry")
        for x, want in zip(samples, expected):
            got = exact_ratio(x)
            assert type(got) is tuple
            assert all(type(a) is type(b) for a, b in zip(got, want))
            if type(x) is float and not math.isfinite(x):
                assert got[0] is x and got[1] is None
            else:
                assert got == want
        assert len(calls) == 1 and calls[0] is samples[-2]
        with pytest.raises(TypeError, match="can't convert type 'object'"):
            exact_ratio(object())
    finally:
        handle.close()


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "_PyRP_FaultNextInstruction"),
                    reason="native CALL error offsets required")
def test_direct_float_ratio_preserves_traced_allocation_location():
    import tracemalloc

    def ratio(x):
        return x.as_integer_ratio()

    handle, lowered = _install(ratio)
    try:
        assert lowered.engine.get_function_address("typed_leaf_entry")
        tracemalloc.start()
        try:
            pair = ratio(0.1)
            traceback = tracemalloc.get_object_traceback(pair[0])
            assert traceback[0].lineno == ratio.__code__.co_firstlineno + 1
        finally:
            tracemalloc.stop()
    finally:
        handle.close()

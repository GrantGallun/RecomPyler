"""Direct numeric helpers may read their borrowed sequence's length."""
import ctypes
from types import FunctionType

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


def _scaled(xs, i):
    return xs[i] // len(xs)


def _sum_scaled(xs):
    s = 0
    for i in range(len(xs)):
        s += _scaled(xs, i)
    return s


def test_borrowed_helper_length(monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    cases = [[1], [11, -5, 3], [], [3, -17, 19, 200]]
    expected = [_sum_scaled(xs) for xs in cases]
    spec = st.compile_stencil(_sum_scaled, arg0=cases[0], require_loop=True)
    assert spec is not None
    handle = adapter.install_stencil(_sum_scaled, *spec)
    try:
        assert [_sum_scaled(xs) for xs in cases] == expected
        assert handle.owner.hits == len(cases)
        monkeypatch.setitem(globals(), "_scaled", lambda xs, i: 123)
        assert _sum_scaled([4, 5]) == 246
        assert handle.owner.hits == len(cases)
    finally:
        handle.close()


def _mutate(xs):
    xs[0] = 42
    return len(xs)


def _sample(xs, i):
    return xs[(i + 1) % len(xs)]


def _cycle(xs, n):
    total = 0.0
    for i in range(n):
        total += _sample(xs, i)
    return total


def test_helper_only_length_infers_view_and_checks_binding(monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    xs = [1., -2., 4.]
    expected = _cycle(xs, 20)
    spec = st.compile_stencil(_cycle, arg0=xs, require_loop=True)
    assert spec is not None
    handle = adapter.install_stencil(_cycle, *spec)
    try:
        assert _cycle(xs, 20) == expected
        with pytest.raises(ZeroDivisionError):
            _cycle([], 1)
        assert handle.owner.hits == 1
        monkeypatch.setitem(globals(), "len", lambda xs: 1)
        assert _cycle(xs, 20) == 20.
        assert handle.owner.hits == 1
    finally:
        handle.close()


def test_helper_distinct_builtins_declines(monkeypatch):
    from recompyler import _stencil_compile as st

    # A function retains the builtins mapping from construction.
    with monkeypatch.context() as patch:
        patch.setitem(globals(), "__builtins__", {"len": lambda xs: 1})
        helper = FunctionType(_sample.__code__, globals())
    monkeypatch.setitem(globals(), "_sample", helper)
    xs = [1., -2., 4.]
    assert _cycle(xs, 20) == 20.
    assert st.compile_stencil(_cycle, arg0=xs, require_loop=True) is None


def _escape(xs, i):
    return xs[i] + _mutate(xs)


def _sum_escaped(xs):
    s = 0
    for i in range(len(xs)):
        s += _escape(xs, i)
    return s


def test_borrowed_helper_nested_mutation_declines():
    from recompyler import _stencil_compile as st

    assert st.compile_stencil(_sum_escaped, arg0=[1], require_loop=True) is None


def _posonly(xs, /, i):
    return xs[i] // len(xs)


def _bad_call(xs, n):
    total = 0
    for i in range(n):
        total += _posonly(xs=xs, i=i) + xs[i]
    return total


def test_invalid_keyword_for_positional_only_helper_declines():
    from recompyler import _stencil_compile as st

    with pytest.raises(TypeError, match="positional-only"):
        _bad_call([1], 1)
    assert st.compile_stencil(_bad_call, arg0=[1], require_loop=True) is None

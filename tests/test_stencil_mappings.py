"""Dictionary construction, keyed reads and resume after committed writes."""
from contextlib import contextmanager
import ctypes
import math

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@contextmanager
def compiled(fn):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st
    spec = st.compile_stencil(fn)
    assert spec is not None
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


def test_seeded_map_order_and_overwrites():
    def compute(x, y):
        table = {x: x + 10, y: y + 20, x: x + 30}
        return len(table) * 100 + table[x] + table[y]

    cases = [(2, 7), (-12, -12), (0, -2), (2**55, 1000)]
    expected = [compute(*pair) for pair in cases]
    with compiled(compute) as owner:
        assert [compute(*pair) for pair in cases] == expected
        assert owner.hits == len(cases)


def test_seeded_map_float_and_missing():
    def lookup(key):
        table = {1: 1.25, 2: -0.0}
        return table[key]

    with compiled(lookup) as owner:
        assert lookup(1) == 1.25
        assert math.copysign(1, lookup(2)) == -1
        with pytest.raises(KeyError) as exc:
            lookup(3)
        assert exc.value.args == (3,) and owner.hits == 2


def test_seeded_map_guarded_lifetime_and_type():
    from recompyler import _stencil_compile as st

    def escape(x):
        table = {x: 2}
        return table

    def mixed(x):
        table = {1: 2, 2: 3.0}
        return table[x]

    assert st.compile_stencil(escape) is None
    assert st.compile_stencil(mixed) is None


def score(keys, counters, weights):
    result = 0.0
    for key in keys:
        if key in counters:
            counters[key] = counters[key] + 1
        else:
            counters[key] = 1
        result += weights[key]
    return result


@pytest.mark.parametrize("a,b", [("alpha", "beta"), (11, -13)])
def test_counter_and_readonly_weights(a, b):
    counters = {}
    with compiled(score) as owner:
        assert score([a, b, a], counters, {a: 1.25, b: 2.5}) == 5.0
        assert counters == {a: 2, b: 1} and owner.hits == 1


def test_resume_after_mutation():
    with compiled(score) as owner:
        counters = {}
        with pytest.raises(KeyError) as exc:
            score(["a", "b", "a"], counters, {"a": 1.25})
        assert counters == {"a": 1, "b": 1} and exc.value.args == ("b",)
        for initial in (2**63 - 1, 1.25, 2**80):
            counters = {"b": initial}
            assert score(["a", "b", "a"], counters, {"a": 2.5, "b": 1.0}) == 6.0
            assert counters == {"a": 2, "b": initial + 1}
        assert owner.hits == 0


def test_alias_and_custom_keys_decline_without_replay():
    calls = []

    class Key:
        def __hash__(self):
            calls.append(1)
            return 19

    key = Key()
    weights = {key: 2.5}
    counters = {}
    calls.clear()
    score([key], counters, weights)
    expected_calls = len(calls)
    calls.clear()
    with compiled(score) as owner:
        assert score([key], {}, weights) == 2.5
        assert len(calls) == expected_calls
        shared = {}
        assert score(["a", "a"], shared, shared) == 3.0
        assert shared == {"a": 2} and owner.hits == 0

"""Guarded loop-invariant motion for restartable Tier-0 ranges."""
from contextlib import contextmanager
import ctypes

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@contextmanager
def installed(fn):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(fn)
    assert spec is not None
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner, [op[0] for op in spec[2]], st
    finally:
        handle.close()


def test_idle_stencil_pages_validate_bytes_and_rebind_globals():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil

    def program(factor):
        scope = {}
        exec(f"""def compute(n):
    a = 0
    for k in range(n):
        a += (k * {factor}) % 97
    return a""", scope)
        fn = scope["compute"]
        return fn, compile_stencil(fn)

    def run(factor, *, shadow=False):
        fn, spec = program(factor)
        handle = adapter.install_stencil(fn, *spec)
        try:
            if shadow:
                fn.__globals__["range"] = lambda n: (5,)
            assert fn(170) == sum((k * factor) % 97 for k in ((5,) if shadow else range(170)))
            assert handle.owner.hits == int(not shadow)
        finally:
            handle.close()

    run(47)
    first = adapter.stencil_page_stats()
    run(47, shadow=True)
    run(47)
    assert adapter.stencil_page_stats()["reused"] >= first["reused"] + 2
    # Active code must stay out of the eviction queue, even with an
    # identical entry installed and released under a different binding.
    live, spec = program(47)
    handle = adapter.install_stencil(live, *spec)
    try:
        run(47, shadow=True)
        for factor in range(100, 200):
            run(factor)
        assert live(200) == sum(k * 47 % 97 for k in range(200))
        assert handle.owner.hits == 1
    finally:
        handle.close()
    stats = adapter.stencil_page_stats()
    assert 0 < stats["idle"] <= stats["capacity"]
    assert stats["evicted"] > first["evicted"]
    run(47)
    # Even byte-identical instructions must bypass the pool if lowering
    # did not certify that their constants are address-free.
    fn, spec = program(47)
    spec[5][4][1] = 0
    before = adapter.stencil_page_stats()
    adapter.install_stencil(fn, *spec).close()
    after = adapter.stencil_page_stats()
    assert after["reused"] == before["reused"]
    assert after["mapped"] == before["mapped"] + 1


def test_checked_read_only_on_nonempty_range():
    def total(xs, k, n):
        acc = 0
        for i in range(n):
            acc += xs[k]
        return acc

    with installed(total) as (owner, ops, st):
        assert ops.index(st.ST_BR_IGE) < ops.index(st.ST_ARR_LOAD) < ops.index(st.ST_RANGE_NEXT)
        assert total([], 99, -4) == total([], 99, 0) == 0
        assert total([2, 5], -1, 9) == 45
        assert owner.hits == 3
        with pytest.raises(IndexError):
            total([], 99, 3)
        assert owner.hits == 3


def test_nested_ranges_refresh_outer_index():
    def kernel(xs, ys, n):
        acc = 0
        for i in range(n):
            for j in range(n):
                acc += xs[i] * ys[j]
        return acc

    args = ([3, 7, -5], [-3, 5, 6], 3)
    expected = kernel(*args)
    with installed(kernel) as (owner, ops, st):
        assert kernel(*args) == expected
        assert kernel([], [], 0) == 0
        assert owner.hits == 2


def test_reused_temporaries_and_loop_carried_dependencies():
    def calc(n, x, y):
        acc = 0
        for i in range(n):
            acc += x * y + i
            x = y + acc
        return acc

    args = [(n, -5, 2) for n in range(10)]
    expected = [calc(*a) for a in args]
    with installed(calc) as (owner, ops, st):
        assert [calc(*a) for a in args] == expected
        assert owner.hits == len(args)


def test_array_store_blocks_hoisting():
    def update(xs, n):
        acc = 0
        for i in range(n):
            acc += xs[0]
            xs[0] = i
        return acc

    xs = [8]
    with installed(update) as (owner, ops, st):
        assert ops.index(st.ST_RANGE_NEXT) < ops.index(st.ST_ARR_LOAD)
        assert update(xs, 5) == 14
        assert xs == [4]
        assert owner.hits == 1


def test_two_ranges_preserve_skip_targets_and_division_errors():
    def calc(n, k, d):
        acc = 0
        for i in range(n):
            acc += 17 // d
        for j in range(k):
            acc += 42 % d
        return acc

    args = [(n, k, -5) for n in (0, 3) for k in (0, 4)]
    expected = [calc(*a) for a in args]
    with installed(calc) as (owner, ops, st):
        assert ops.count(st.ST_BR_IGE) == 2
        assert [calc(*a) for a in args] == expected
        assert calc(0, 0, 0) == 0
        assert owner.hits == len(args) + 1
        with pytest.raises(ZeroDivisionError):
            calc(0, 1, 0)
        with pytest.raises(ZeroDivisionError):
            calc(1, 0, 0)

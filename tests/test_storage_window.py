"""Scalar replacement in counted loops with branches and live history."""
import ctypes

import pytest

from recompyler import _stencil_compile as st

native = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                            reason="requires patched CPython")


def pair(n):
    a = [3] * n
    for i in range(n):
        a[i] = a[i-1] - a[i-2] + i
    return a[-1] + a[-2]


def branch(n):
    a = [1] * n
    for i in range(n):
        if i & 1:
            a[i] = a[i-1] + i
        else:
            a[i] = a[i-2] - i
    return a[-1]


def both(n):
    a = [1] * n
    for i in range(n):
        a[i] = i * 2
        if i & 1:
            a[i] += a[i-1]
    return a[-1]


def cond(n):
    a = [7] * n
    for i in range(n):
        p = a[i-1]
        if i & 1:
            t = p + 1
        else:
            t = i - 1
        a[i] = t
    return a[-1]


def skip(n):
    a = [7] * n
    for i in range(n):
        if i & 1:
            a[i] = a[i-1] + i
    return a[-1] + a[-2]


def four(n):
    a = [-0.0] * n
    for i in range(n):
        a[i] = a[i-4] * 0.5 - i
    return a[-4] + a[-1]


def reread(n):
    a = [2] * n
    total = 0
    for i in range(n):
        a[i] = i
        total += a[i-1]
    return total


def fixed_pair():
    a = [3] * 64
    for i in range(64):
        a[i] = a[i-2] - i
    return a[-2]


WINDOWS = (pair, branch, both, cond, skip, reread, fixed_pair)


@pytest.mark.parametrize("fn", WINDOWS)
def test_window_scalarized(fn):
    spec = st.compile_stencil(fn)
    assert spec and not spec[5][3]
    assert all(row[0] not in (st.ST_ARR_LOAD, st.ST_ARR_STORE, st.ST_INIT_FILL) for row in spec[2])


@native
@pytest.mark.parametrize("fn", WINDOWS)
def test_window_native_exits_and_short_aliases(fn):
    from _recompyler_adapter import adapter
    sizes = [()] if fn is fixed_pair else [(n,) for n in (10000, 1025, 1024, 17, 5, 4, 3, 2, 1, 0, -1)]

    def outcome(args):
        try:
            return repr(fn(*args))
        except IndexError as exc:
            return str(exc)

    expected = list(map(outcome, sizes))
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn))
    try:
        assert list(map(outcome, sizes)) == expected
        assert handle.owner.hits >= min(5, len(sizes))
    finally:
        handle.close()


def test_ambiguous_index_and_short_fixed_list_keep_storage():
    def ambiguous(n):
        a = [3] * n
        for i in range(n):
            if i & 1:
                k = i
            else:
                k = i - 1
            a[k] = i + 1
        return a[-1]

    def too_short():
        a = [3] * 1
        for i in range(1):
            a[i] = a[i-2] + 1
        return a[-1]

    for fn in ambiguous, too_short, four:
        spec = st.compile_stencil(fn)
        assert spec and spec[5][3]


HELPERS = """def step(a, i):
    return a[i-1] - a[i-2] + i
def put(a, i):
    a[i] = a[i-1] - a[i-2] + i
def helper_read(n):
    a = [3] * n
    for i in range(n):
        a[i] = step(a, i)
    return a[-1]
def helper_write(n):
    a = [3] * n
    for i in range(n):
        put(a, i)
    return a[-1]
"""


@native
@pytest.mark.parametrize("caller,helper", [("helper_read", "step"), ("helper_write", "put")])
def test_virtual_storage_through_inlined_list_helper(caller, helper):
    from _recompyler_adapter import adapter
    ns = {}
    exec(HELPERS, ns)
    fn = ns[caller]
    spec = st.compile_stencil(fn)
    assert spec and spec[3] & st.ST_GUARD_PRIVATE_LISTS and not spec[5][3]
    expected = [fn(n) for n in (2, 37, 4096)]
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert [fn(n) for n in (2, 37, 4096)] == expected
        assert handle.owner.hits == 3
        with pytest.raises(IndexError):
            fn(1)
        if helper == "step":
            ns[helper] = lambda a, i: 91
        else:
            ns[helper].__code__ = (lambda a, i: a.__setitem__(i, 91)).__code__
        assert fn(20) == 91 and handle.owner.hits == 3
    finally:
        handle.close()


@native
@pytest.mark.parametrize("fill", ["3", "-0.0", "2.25"])
@pytest.mark.parametrize("tail", ["t", "a[-1]", "t + a[-2]"])
def test_window_paths_against_python(fill, tail):
    from _recompyler_adapter import adapter
    stores = ("a[i] = i + a[i-1]", "a[i] = a[i-2] - i", "a[i] = a[i] + i",
              "a[i] = i * 2 + t * 0", "t = t + a[i-1]")
    suffixes = ("t += a[i]", "t += a[i-2]", "a[i] = a[i] + 1")
    checked = 0
    for lhs in stores:
        for rhs in stores:
            for suffix in suffixes:
                ns = {}
                exec(f"""def run(n):
    a = [{fill}] * n
    t = {fill}
    for i in range(n):
        if i & 1:
            {lhs}
        else:
            {rhs}
        {suffix}
    return {tail}
""", ns)
                fn = ns["run"]
                spec = st.compile_stencil(fn)
                if not spec or spec[5][3]:
                    continue

                def result(n):
                    try:
                        return repr(fn(n))
                    except IndexError as exc:
                        return str(exc)

                sizes = (1025, 256, 21, 10, 5, 4, 3, 2, 1, 0, -1)
                expected = list(map(result, sizes))
                handle = adapter.install_stencil(fn, *spec)
                try:
                    actual = list(map(result, sizes))
                    assert actual == expected, (lhs, rhs, suffix)
                    assert handle.owner.hits >= 7
                    checked += 1
                finally:
                    handle.close()
    assert checked == 73  # Only two programs have no store to virtualize.


@native
@pytest.mark.parametrize("lag", [3, 4, 5, 8, 15, 16, 63, 256, 511, 1024])
@pytest.mark.parametrize("seed", ["3", "-0.0"])
def test_circular_index_and_original_tail(lag, seed):
    from _recompyler_adapter import adapter
    ns = {}
    exec(f"""def run(n):
    a = [{seed}] * n
    for i in range(n):
        if i & 1:
            a[i] = a[i-{lag}] + i
        else:
            a[i] = a[i-1] - i
    return a[-{lag}] + a[-1]
""", ns)
    run = ns["run"]
    spec = st.compile_stencil(run)
    assert spec and spec[5][3]
    assert any(r[0] == st.ST_INIT_FILL for r in spec[2])
    sizes = [131072, 8193, 131071, 131073, 2 * lag + 1, lag + 1, lag]
    expected = [repr(run(n)) for n in sizes]
    handle = adapter.install_stencil(run, *spec)
    try:
        assert [repr(run(n)) for n in sizes] == expected
        assert handle.owner.hits == len(sizes)
        for n in (-1, 0, lag - 1):
            with pytest.raises(IndexError):
                run(n)
    finally:
        handle.close()


@native
def test_long_history_helper_overwrite_and_original_index():
    from _recompyler_adapter import adapter
    ns = {}
    exec("""def update(a, i):
    a[i] = i
    a[i] += a[i-8]

def calc(n):
    a = [3] * n
    for i in range(n):
        update(a, i)
    return a[-8] + a[-1]
""", ns)
    fn = ns["calc"]
    spec = st.compile_stencil(fn)
    assert spec and spec[3] & st.ST_GUARD_PRIVATE_LISTS
    assert any(row[0] == st.ST_INIT_FILL for row in spec[2])
    sizes = (8, 13, 131089, 7 + 2**18, 93)
    expected = [fn(n) for n in sizes]
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert [fn(n) for n in sizes] == expected
        assert handle.owner.hits == len(sizes)
        with pytest.raises(IndexError):
            fn(7)
    finally:
        handle.close()


def test_circular_storage_requires_all_paths_to_overwrite():
    def missing(n):
        a = [7] * n
        for i in range(n):
            if i & 1:
                a[i] = a[i-8] - i
        return a[-1]

    def current(n):
        a = [7] * n
        for i in range(n):
            a[i] = a[i] - a[i-8]
        return a[-1]

    for fn in missing, current:
        spec = st.compile_stencil(fn)
        assert spec and spec[5][3]
        assert not any(row[0] == st.ST_INIT_FILL for row in spec[2])

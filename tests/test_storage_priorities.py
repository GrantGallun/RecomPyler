"""Independent private buffers and Python list boundaries."""
import ctypes
import pytest

from recompyler import _stencil_compile as st

native = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                            reason="requires patched CPython")


def coupled(n):
    a = [1]*n
    b = [3]*n
    for i in range(n):
        a[i] = b[i-1] + i
        b[i] = (a[i] - a[i-2]) & 65535
    return a[-1] + b[-1]


def mixed(n):
    a = [1]*n
    b = [3]*n
    for i in range(n):
        a[i] = i + 2
        b[i] = a[i] + i
    return a[-1] + b[n//2]


def result(n):
    a = [0]*n
    for i in range(n):
        a[i] = i*i + 1
    return a


def numerical(n):
    a = [0.0]*n
    for i in range(n):
        a[i] = i * -0.5
    return a


def staged(n):
    a = [3]*n
    b = [0]*n
    for i in range(n):
        a[i] = a[i-1] + i
        b[i] = a[i] * 2
    return b


@pytest.mark.parametrize("fn,retained", [(coupled, 0), (mixed, 1), (result, 1), (numerical, 1), (staged, 1)])
def test_private_storage_plan(fn, retained):
    spec = st.compile_stencil(fn)
    assert spec and len(spec[5][3]) == retained


@native
@pytest.mark.parametrize("fn", [coupled, mixed, result, numerical, staged])
def test_private_storage_execution(fn):
    from _recompyler_adapter import adapter

    def outcome(n):
        try:
            return repr(fn(n))
        except IndexError as exc:
            return str(exc)

    cases = (4097, 1024, 1025, 15, 4, 3, 2, 1, 0, -1)
    refs = list(map(outcome, cases))
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn))
    try:
        assert list(map(outcome, cases)) == refs
        assert handle.owner.hits >= 6
        if fn in (result, numerical, staged):
            a, b = fn(500), fn(500)
            assert type(a) is list and a == b and a is not b
            assert a[-1] is not b[-1]
            a[0] = None
            assert b[0] is not None
    finally:
        handle.close()


def test_observable_shared_items_are_not_fresh_results():
    def repeated(n, x):
        a = [0]*n
        for i in range(n):
            a[i] = x
        return a

    def skipped(n):
        a = [0.0]*n
        for i in range(n):
            if i & 1:
                a[i] = 1.5*i
        return a

    def shifted(n):
        a = [0]*n
        for i in range(n):
            a[i-1] = i*i
        return a

    def coerced(n):
        # Storing an int in a list filled with floats must still return ints.
        a = [0.0]*n
        for i in range(n):
            a[i] = i
        return a

    for fn in repeated, skipped, shifted, coerced:
        assert st.compile_stencil(fn) is None


@native
def test_private_overflow_restarts_before_partial_list_can_escape():
    from _recompyler_adapter import adapter

    def overflow(n):
        a = [0]*n
        for i in range(n):
            a[i] = i * 2**60
        return a

    expected = overflow(20)
    handle = adapter.install_stencil(overflow, *st.compile_stencil(overflow))
    try:
        assert overflow(5) == expected[:5]
        assert handle.owner.hits == 1
        assert overflow(20) == expected and handle.owner.hits == 1
    finally:
        handle.close()


def sequential(n, m):
    a = [1]*n
    for i in range(n):
        a[i] = a[i-1] + i
    total = a[-1]
    b = [2]*m
    for j in range(m):
        b[j] = b[j-1] + j
    return total + b[-1]


def still_live(n, m):
    a = [1]*n
    for i in range(n):
        a[i] = i + 1
    b = [2]*m
    for j in range(m):
        b[j] = b[j-1] + j
    return a[-1] + b[-1]


def test_lifetime_boundaries():
    assert not st.compile_stencil(sequential)[5][3]
    assert len(st.compile_stencil(still_live)[5][3]) == 2


@native
@pytest.mark.parametrize("fn", [sequential, still_live])
def test_disjoint_loop_execution(fn):
    from _recompyler_adapter import adapter
    cases = [(7, 19), (80, 3), (1024, 1025), (140000, 5)]
    expected = [fn(*pair) for pair in cases]
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn))
    try:
        assert [fn(*pair) for pair in cases] == expected
        assert handle.owner.hits == len(cases)
        for args in ((0, 1), (2, 0), (-1, 0)):
            with pytest.raises(IndexError):
                fn(*args)
    finally:
        handle.close()


@native
@pytest.mark.parametrize("first", ["i + 1", "b[i-1] - i", "a[i-2] + i"])
@pytest.mark.parametrize("second", ["i * 3", "a[i] + 1", "a[i] - b[i-1]"])
@pytest.mark.parametrize("output", ["a[-1] + b[-1]", "b[n // 2]", "b"])
def test_two_buffer_boundaries_against_python(first, second, output):
    from _recompyler_adapter import adapter
    ns = {}
    exec(f"""def calc(n):
    a = [1] * n
    b = [7] * n
    for i in range(n):
        a[i] = {first}
        b[i] = {second}
    return {output}
""", ns)
    fn = ns["calc"]

    def outcome(n):
        try:
            return repr(fn(n))
        except IndexError as exc:
            return str(exc)

    sizes = (17, 1, 2, 7, 0, -1, 1024, 1025, 3001)
    expected = list(map(outcome, sizes))
    spec = st.compile_stencil(fn)
    assert spec
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert list(map(outcome, sizes)) == expected
        assert handle.owner.hits > 0
    finally:
        handle.close()

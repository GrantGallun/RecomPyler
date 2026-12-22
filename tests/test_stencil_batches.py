"""Integration checks for loop interchange, calls and shared writable buffers."""
from array import array
from contextlib import contextmanager
import ctypes

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


def apply(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + y[i]


def repeated(n, alpha, x, y):
    for _ in range(n):
        apply(alpha, x, y)


def nested(n, alpha, x, y):
    for _ in range(n):
        for i in range(len(x)):
            y[i] = alpha * x[i] + y[i]


def shifted(n, alpha, x, y):
    for _ in range(n):
        for i in range(len(x)):
            y[i] = alpha * x[i - 1] + y[i]


@contextmanager
def installed(fn):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(fn, require_loop=True)
    assert spec is not None
    if fn is nested:
        assert spec[3] & st.ST_GUARD_DISJOINT
    if fn is repeated:
        assert spec[3] & st.ST_GUARD_BATCH_BUFFERS
        assert spec[3] & st.ST_GUARD_DISJOINT
    if fn is shifted:
        assert not spec[3] & st.ST_GUARD_DISJOINT
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


@pytest.mark.parametrize("fn", [nested, repeated, shifted])
def test_update_matches_all_elements(fn):
    cases = [(0, 20), (7, -1), (21, 0), (7, 3), (63, 15), (16, 16), (61, 62),
             (64, 62), (200, 100)]
    def evaluate(size, count):
        x = array('d', [-0.0, 0.0, 0.125, 1.0, -1.25] * size)[:size]
        y = array('d', [-0.0, -2.5, 0.0, 1e-310] * size)[:size]
        fn(count, 0.35, x, y)
        return y.tobytes()

    expected = [evaluate(*case) for case in cases]
    with installed(fn) as owner:
        assert [evaluate(*case) for case in cases] == expected
        assert owner.hits >= len(cases) - 1


@pytest.mark.parametrize("fn", [nested, repeated])
def test_alias_and_exception_restart(fn):
    def run(shift):
        data = array('d', [1.0, -2.0] * 20)
        x = memoryview(data)[:32]
        y = memoryview(data)[shift:32 + shift]
        fn(17, 0.5, x, y)
        return data.tobytes()

    ref = [run(0), run(1)]
    with installed(fn) as owner:
        assert [run(0), run(1)] == ref
        x = array('d', [3.] * 32)
        y = array('d', [1.] * 24)
        with pytest.raises(IndexError):
            fn(22, 0.5, x, y)
        assert list(y) == [2.5] * 24
        assert owner.hits == 0


def test_rebinding_and_empty_batch(monkeypatch):
    x = array('d', [1.] * 35)
    y = array('d', [3.] * 35)
    with installed(repeated) as owner:
        before = float('1.25')
        values = [before]
        repeated(0, 0.5, values, values)
        assert values[0] is before
        visits = []
        monkeypatch.setitem(globals(), "apply", lambda *args: visits.append(1))
        repeated(18, 0.5, x, y)
        assert visits == [1] * 18 and owner.hits == 0


def combine(alpha, x, z, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + z[i]


def batch_combine(n, alpha, x, z, y):
    for _ in range(n):
        combine(alpha, x, z, y)


def test_repeated_read_alias_of_writable_view():
    buf = array("d", [1.])
    view = memoryview(buf)
    with installed(batch_combine) as owner:
        batch_combine(2, 1., view, view, buf)
        assert buf[0] == 4.
        assert owner.hits == 0
        # Preserve the ordinary non-overlapping, non-interchanged batch.
        batch_combine(2, 1., view, view, array("d", [0.]))
        assert owner.hits == 1


@pytest.mark.parametrize("fn", [nested, repeated])
def test_distinct_mappings_of_one_file(fn, tmp_path):
    import mmap

    with (tmp_path / "shared").open("w+b") as f:
        f.write(array("d", [1.] * 32))
        f.flush()
        with mmap.mmap(f.fileno(), 0) as a, mmap.mmap(f.fileno(), 0) as b:
            with memoryview(a).cast("d") as x, memoryview(b).cast("d") as y:
                with installed(fn) as owner:
                    fn(16, 1., x, y)
                    assert y[0] == 65536.
                    assert owner.hits == 0


@pytest.mark.parametrize("fn", [nested, repeated])
def test_untouched_list_identity(fn):
    before = float("1.25")
    x = array("d", [1.] * 16)
    y = [before] * 17
    with installed(fn):
        fn(0, 1., x, y)
        assert all(v is before for v in y)
        fn(16, 1., x, y)
        assert y[0] == 17.25 and y[-1] is before


def replacement(alpha, x, y):
    for i in range(len(x)):
        y[i] = -42.


def test_helper_code_changed_before_install(monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(repeated, require_loop=True)
    monkeypatch.setattr(apply, "__code__", replacement.__code__)
    try:
        handle = adapter.install_stencil(repeated, *spec)
    except ValueError as error:
        assert "stale" in str(error)
    else:
        handle.close()
        pytest.fail("accepted stale helper code")


def test_helper_code_changed_after_install(monkeypatch):
    x = array("d", [1.] * 32)
    y = array("d", [2.] * 32)
    with installed(repeated) as owner:
        monkeypatch.setattr(apply, "__code__", replacement.__code__)
        repeated(16, .5, x, y)
        assert y[0] == -42. and owner.hits == 0


@pytest.mark.parametrize("fn", [nested, repeated])
def test_disjoint_slices_of_one_owner(fn):
    data = array("d", [1.] * 128)
    with memoryview(data) as view, installed(fn) as owner:
        fn(32, .5, view[:64], view[64:])
        assert data == array("d", [1.] * 64 + [17.] * 64)
        assert owner.hits == 1


@pytest.mark.parametrize("fn", [nested, repeated])
def test_wrapper_code_changed_before_install(monkeypatch, fn):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(fn, require_loop=True)
    monkeypatch.setattr(fn, "__code__", fn.__code__.replace())
    with pytest.raises(ValueError, match="stale"):
        adapter.install_stencil(fn, *spec)


def test_old_adapter_cannot_install_unguarded_updates(monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    monkeypatch.delattr(adapter, "STENCIL_GUARDED_UPDATES")
    for fn in (nested, repeated):
        spec = st.compile_stencil(fn, require_loop=True)
        assert spec is None or not spec[3] & (st.ST_GUARD_DISJOINT | st.ST_GUARD_BATCH_BUFFERS)


def accumulate(scale, src, dst):
    for i in range(0, len(src)):
        k = i
        term = scale * src[k]
        dst[k] += term


def repeat_accumulate(dst, count, src):
    for _ in range(1, count):
        accumulate(0.375, src, dst)


def xor_elements(src, dst):
    for i in range(len(dst)):
        item = src[i]
        dst[i] ^= item


def repeat_xor(count, src, dst):
    for _ in range(count):
        xor_elements(src, dst)


@pytest.mark.parametrize("fn, fmt", [(repeat_accumulate, "d"), (repeat_xor, "q")])
def test_batch_scalar_temporaries_and_augmented_store(fn, fmt):
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(fn, require_loop=True)
    guards = st.ST_GUARD_BATCH_BUFFERS | st.ST_GUARD_RANGE | st.ST_GUARD_LEN
    assert spec is not None and spec[3] & guards == guards

    def run(count):
        src = array(fmt, [5, -7, 0, 2] * 16)
        dst = array(fmt, [3, 1, 9, -1] * 16)
        args = (dst, count, src) if fn is repeat_accumulate else (count, src, dst)
        assert fn(*args) is None
        return src.tobytes(), dst.tobytes()

    counts = (-1, 0, 1, 5, 32)
    expected = [run(count) for count in counts]
    with installed(fn) as owner:
        assert [run(count) for count in counts] == expected
        assert owner.hits == len(counts)


def test_augmented_store_restarts_on_short_destination():
    src = array("d", [2.] * 16)
    dst = array("d", [1.] * 8)
    with installed(repeat_accumulate) as owner:
        with pytest.raises(IndexError):
            repeat_accumulate(dst, 6, src)
        assert owner.hits == 0
        assert list(dst) == [1.75] * 8


@pytest.mark.parametrize("body", [
    "k = i - 1\n        dst[i] += src[k]",
    "k = i\n        k += 1\n        dst[k] = src[i]",
    "i = 0\n        dst[i] = src[i]",
    "scale += 1.0\n        dst[i] = scale * src[i]",
    "dst[i] += 1.0\n        dst[i] += src[i]",
    "print(i)\n        dst[i] += src[i]",
    "if i:\n            dst[i] += src[i]",
    "dst[i] = src",
])
def test_batch_rejects_unproven_index_or_effect(monkeypatch, body):
    from recompyler import _stencil_compile as st
    from recompyler._stencil_batch import batch_update

    namespace = {}
    exec("def step(scale, src, dst):\n    for i in range(len(src)):\n        " + body, globals(), namespace)
    monkeypatch.setitem(globals(), "accumulate", namespace["step"])
    ops = st._expand_bytecode(repeat_accumulate.__code__)[0]
    assert batch_update(repeat_accumulate, ops) is None


def alternating(dst):
    for i in range(len(dst)):
        gain = (i & 1) * 0.5
        dst[i] -= gain


def repeat_alternating(count, dst):
    for _ in range(count):
        alternating(dst)


def test_integer_index_arithmetic_with_float_elements():
    dst = array("d", [1.] * 32)
    with installed(repeat_alternating) as owner:
        repeat_alternating(5, dst)
        assert owner.hits == 1
        assert list(dst) == [1., -1.5] * 16


@pytest.mark.parametrize("body", [
    "accumulate(0.375, src, dst)\n        print(i)",
    "accumulate(0.375, src, dst)\n        accumulate(0.25, src, dst)",
    "accumulate(i, src, dst)",
    "accumulate(0.375, src, src)",
    "return accumulate(0.375, src, dst)",
])
def test_batch_requires_one_independent_call(body):
    from recompyler import _stencil_compile as st
    from recompyler._stencil_batch import batch_update

    namespace = {}
    exec("def wrapper(count, src, dst):\n    for i in range(count):\n        " + body, globals(), namespace)
    fn = namespace["wrapper"]
    assert batch_update(fn, st._expand_bytecode(fn.__code__)[0]) is None


def checked_size(n):
    if n < 0:
        raise ValueError("negative size", n)
    return n


def swap_pairs(data, n):
    for i in range(0, n - 1, 2):
        saved = data[i]
        data[i] = data[i + 1]
        data[i + 1] = saved


def scale_pairs(n, data, scale):
    size = checked_size(n)
    swap_pairs(data, size)
    for i in range(size):
        data[i] *= 2.0 * scale


def test_guarded_helper_shares_the_callers_buffer(monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(scale_pairs, require_loop=True)
    assert spec and spec[3] & st.ST_GUARD_DISJOINT
    h = st.install_numeric_variants(adapter, scale_pairs, spec)
    try:
        for factor in (1, -0.25):
            buf = array("d", [1., 2., 3.])
            scale_pairs(3, buf, factor)
            assert list(buf) == [4 * factor, 2 * factor, 6 * factor]
        assert h.owner.hits == 2
        with pytest.raises(ValueError, match="negative size"):
            scale_pairs(-1, buf, 1)
        buf = array("d", [1., 2., 3.])
        with pytest.raises(IndexError):
            scale_pairs(4, buf, 1)
        # Python must perform the successful swap exactly once on restart.
        assert list(buf) == [2., 1., 3.]
        data = [1., 2., 3.]
        scale_pairs(2, data, 1)
        assert data == [4., 2., 3.]
        assert h.owner.hits == 2

        def replacement(data, n):
            data[0] = 9.

        monkeypatch.setattr(swap_pairs, "__code__", replacement.__code__)
        scale_pairs(2, buf, 1)
        assert list(buf) == [18., 2., 3.]
        assert h.owner.hits == 2
        with pytest.raises(ValueError, match="stale"):
            adapter.install_stencil(scale_pairs, *spec)
    finally:
        h.close()


def test_module_constants_are_guarded_and_raise_branches_run_once(monkeypatch):
    import math
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    ns = {"math": math, "events": []}
    exec("""def checked(n):
    if n < 0:
        raise ValueError(events.append(n))
    total = 0.0
    for i in range(n):
        total += math.pi * i
    return total
""", ns)
    fn = ns["checked"]
    expected = fn(100)
    h = adapter.install_stencil(fn, *st.compile_stencil(fn, require_loop=True))
    try:
        assert fn(100) == expected
        assert h.owner.hits == 1
        with pytest.raises(ValueError):
            fn(-1)
        assert ns["events"] == [-1]
        monkeypatch.setattr(math, "pi", 2.0)
        assert fn(100) == 9900
        assert h.owner.hits == 1
    finally:
        h.close()

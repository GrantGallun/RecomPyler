"""Opt-in fork checks for native writes and shared list generations."""
import ctypes
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("RECOMPYLER_LIST_EPOCHS") != "1" or
    not hasattr(ctypes.pythonapi, "PyUnstable_RPListEpoch"),
    reason="requires write-watch fork with RECOMPYLER_LIST_EPOCHS=1",
)


@pytest.fixture
def epoch():
    import _recompyler_fork  # Enable through the real adapter.
    query = ctypes.pythonapi.PyUnstable_RPListEpoch
    query.argtypes = [ctypes.py_object]
    query.restype = ctypes.c_uint64
    return query


def test_storage_lifetime_and_mutation(epoch):
    class Subclass(list):
        pass

    assert not epoch(Subclass(range(5000)))
    assert not epoch(tuple(range(5000)))
    assert not epoch([0] * 200)
    values = list(range(9000))
    alias = values
    version = epoch(values)
    assert version and version == epoch(alias)
    alias.reverse()
    assert epoch(values) != version
    version = epoch(values)
    alias.sort()
    assert epoch(values) != version
    version = epoch(values)
    alias.pop()
    alias.append(-37)
    assert epoch(values) != version
    version = epoch(values)
    alias.extend(range(20000))
    assert not epoch(values)
    del alias[6000:]
    assert epoch(values) and epoch(values) != version
    version = epoch(values)
    values.clear()
    assert not epoch(values)
    values.extend(range(6000))
    assert epoch(values) and epoch(values) != version


def test_native_writes_between_independent_readers(epoch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    def fetch(seq, i):
        return seq[i]

    def weighted(a, b):
        total = 0
        for x, y in zip(a, b):
            total += x * y
        return total

    xs = list(range(8192))
    ys = xs[::-1]
    spec = st.compile_stencil(fetch, arg_kinds=(st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64))
    first = adapter.install_stencil(fetch, *spec)
    second = adapter.install_indexed_reduction(weighted)
    try:
        expected = sum(x * y for x, y in zip(xs, ys))
        for _ in range(8):
            assert fetch(xs, 0) == 0
            assert weighted(xs, ys) == expected
        for owner in (first.owner, second.owner):
            assert owner.dependency_epoch_hits > 0
            assert owner.dependency_epoch_slots == owner.dependency_epoch_hits * len(xs)
        # PyListObject on the GIL-enabled x64 fork. Swap owned pointers
        # without calling a list operation or changing the reference counts.
        items = ctypes.POINTER(ctypes.c_void_p).from_address(id(xs) + list.__basicsize__ - 16)
        assert items[0] == id(xs[0]) and items[len(xs)-1] == id(xs[-1])
        old = epoch(xs)
        items[0], items[len(xs)-1] = items[len(xs)-1], items[0]
        assert fetch(xs, 0) == len(xs) - 1
        assert epoch(xs) != old
        assert weighted(xs, ys) == expected + (len(xs) - 1)**2
        assert first.owner.dependency_invalidations == second.owner.dependency_invalidations == 1
        if _has_pages():
            for owner in (first.owner, second.owner):
                assert owner.dependency_dirty_spans == 1
                assert owner.dependency_dirty_slots == 1024
                assert owner.dependency_skipped_slots == len(xs) - 1024
        for _ in range(10):
            assert fetch(xs, 0) == xs[0]
        hits = first.owner.dependency_epoch_hits
        # Equivalent storage gets a structural match before earning a hit.
        copy = xs.copy()
        assert fetch(copy, 0) == copy[0]
        assert first.owner.dependency_epoch_hits == hits
        assert fetch(copy, 0) == copy[0]
        assert first.owner.dependency_epoch_hits == hits + 1
        copy[0] = object()
        assert fetch(copy, 0) is copy[0]
    finally:
        second.close()
        first.close()


def test_pool_exhaustion_and_recycling(epoch):
    lists = [[i] * 5000 for i in range(80)]
    versions = [epoch(v) for v in lists]
    assert 0 in versions and any(versions)
    assert len(set(versions) - {0}) == sum(map(bool, versions))
    for i, seq in enumerate(lists):
        seq[1:3] = [i+1]
        assert len(seq) == 4999 and seq[1] == i+1
    lists.clear()
    replacement = [42] * 5000
    assert epoch(replacement) not in versions


def _has_pages():
    return (hasattr(ctypes.pythonapi, "PyUnstable_RPListDirtyPages") and
            os.getenv("RECOMPYLER_LIST_DIRTY_PAGES") != "0")


@pytest.fixture
def changes(epoch):
    if not _has_pages():
        pytest.skip("requires dirty-page API and range checks")
    query = ctypes.pythonapi.PyUnstable_RPListDirtyPages
    query.argtypes = [ctypes.py_object, ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint32)]
    query.restype = ctypes.c_uint64

    def read(seq, since):
        bits = ctypes.c_uint32()
        current = query(seq, since, ctypes.byref(bits))
        return current, bits.value

    return read


def test_page_history_survives_other_readers_and_expires(epoch, changes):
    data = list(range(16384))
    initial = epoch(data)
    assert initial and changes(data, initial) == (initial, 0)
    versions = [initial]
    pages = [31, 0, 1, 15, 1, 30, 12, 10, 25, 0, 31, 20]
    for i, page in enumerate(pages):
        data[512 * page + 511] = -1 - i
        # An epoch-only reader may be first to observe the change.
        current = epoch(data) if i % 2 else changes(data, versions[-1])[0]
        assert current != versions[-1]
        for start, previous in enumerate(versions):
            expected = 0xffffffff if i + 1 - start > 8 else sum(
                1 << p for p in set(pages[start:i+1]))
            assert changes(data, previous) == (current, expected)
        versions.append(current)
    assert changes(data, 0) == (current, 0xffffffff)
    other = data.copy()
    assert changes(other, current)[1] == 0xffffffff
    assert changes(tuple(data), current) == (0, 0xffffffff)
    data.clear()
    data.extend(range(9000))
    assert changes(data, current)[1] == 0xffffffff


def test_partial_last_page_and_stale_reader_fallback(epoch, changes):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    def read(values, i):
        return values[i]

    values = list(range(8195))
    spec = st.compile_stencil(read, arg_kinds=(st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64))
    h = adapter.install_stencil(read, *spec)
    try:
        for _ in range(5):
            assert read(values, -1) == 8194
        values[511:513] = [-1, -2]
        values[-1] = -3
        assert read(values, -1) == -3
        assert read(values, 511) == -1 and read(values, 512) == -2
        assert h.owner.dependency_dirty_slots == 1027
        assert h.owner.dependency_skipped_slots == len(values) - 1027
        # Only the two full pages can supply complete vector groups.
        vector_slots = h.owner.dependency_vector_slots
        assert vector_slots in (0, 1024)
        # Restoring an object before the next observation is a clean hit.
        old = values[5]
        values[5] = 800
        values[5] = old
        assert read(values, 5) == old
        assert h.owner.dependency_dirty_spans == 2
        assert h.owner.dependency_repairs == 1
        assert h.owner.dependency_vector_slots == vector_slots + vector_slots // 2
        for i in range(9):
            values[i * 512] = -i - 200
            assert epoch(values)
        # The oldest edit is outside history. All nine must be applied.
        assert read(values, 0) == -200
        assert read(values, 4096) == -208
        assert h.owner.dependency_dirty_spans == 2
        assert h.owner.dependency_changed_slots == 12
        if vector_slots:
            assert h.owner.dependency_vector_slots == 1024 + 512 + 8192
        values[-1] = object()
        assert read(values, -1) is values[-1]
    finally:
        h.close()


def test_changed_pages_preserve_nested_alias_offsets(epoch, changes):
    from _recompyler_adapter import adapter

    def compute(rows):
        acc = 0
        for row in rows:
            acc += sum(row[1:-1])
        return acc

    shared = list(range(5000))
    other = shared.copy()
    rows = [other, (), shared, shared]
    before = 3 * sum(shared[1:-1])
    h = adapter.install_indexed_reduction(compute)
    try:
        for _ in range(6):
            assert compute(rows) == before
        shared[1024] += 10
        other[2048] -= 50
        assert compute(rows) == before - 30
        assert h.owner.dependency_changed_slots == 3
        assert h.owner.dependency_dirty_slots == 2 * 512
        assert h.owner.dependency_skipped_slots == 2 * (5000 - 512)
        assert h.owner.dependency_shared_slots >= 5000
        rows[2] = other
        assert compute(rows) == before - 90
        rows[2] = shared
        shared[-3] += 97
        assert compute(rows) == before - 30 + 194
    finally:
        h.close()


def test_dirty_pages_feed_unordered_window_repairs(epoch, changes):
    from random import Random
    from _recompyler_adapter import adapter

    def total(values, offsets):
        acc = 0
        for i in offsets:
            acc += sum(values[i:i+29])
        return acc

    data = list(range(16384))
    starts = list(range(len(data)))
    Random(262).shuffle(starts)
    assert epoch(data) and epoch(starts)
    original = starts.copy()
    plain = type(total)(total.__code__.replace(), total.__globals__)
    handle = adapter.install_indexed_reduction(total)
    try:
        stats = handle.owner
        for _ in range(12):
            data[12000] += 1
            assert total(data, starts) == plain(data, starts)
        assert starts == original
        assert stats.indexed_windows == len(starts)
        checked, dirty = stats.repair_windows, stats.dependency_dirty_slots
        for pos in (0, 511, 512, 16383):
            data[pos] -= 42
        assert total(data, starts) == plain(data, starts)
        assert stats.dependency_dirty_slots - dirty == 3 * 512
        assert stats.repair_windows - checked == 1 + 30 + 29
        starts[1024] = 0
        data[0] += 1
        assert total(data, starts) == plain(data, starts)
        assert stats.repair_windows - checked == 60
    finally:
        handle.close()

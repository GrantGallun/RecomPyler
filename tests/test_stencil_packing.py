"""Input packing must observe each call and reject non-exact numeric types."""
from contextlib import contextmanager
import ctypes
import sys

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@contextmanager
def installed(fn, **kwargs):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    spec = st.compile_stencil(fn, **kwargs)
    assert spec is not None
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


@pytest.mark.parametrize("nested", [False, True])
def test_integer_pack_mutation_and_exactness(nested):
    from recompyler import _stencil_compile as st

    def flat(values, i):
        return values[i]

    def row(values, i):
        last = values[-1]
        return last[i]

    class Int(int):
        pass

    fn = row if nested else flat
    data = [0]
    values = ([], (), data) if nested else data
    kind = st.ST_ARG_I64_ROWS if nested else st.ST_ARG_I64_SEQ_RO
    with installed(fn, arg_kinds=(kind, st.ST_ARG_I64)) as owner:
        for v in (-1, 0, 1, 2**30 - 1, 2**30, -2**30, 2**62, -2**63, 2**63 - 1):
            data[0] = v
            assert fn(values, 0) == v
        data.append(-51)
        assert fn(values, -1) == -51
        assert owner.hits == 10
        for v in (2**63, -2**63 - 1, Int(23), True, 4.125):
            data[0] = v
            assert fn(values, 0) is v
        assert owner.hits == 10


def test_tuple_pack_reuse_eviction_and_release():
    from recompyler import _stencil_compile as st

    def read(xs, i):
        return xs[i]

    a = tuple(range(128))
    b = tuple(range(200, 328))
    ra, rb = sys.getrefcount(a), sys.getrefcount(b)
    with installed(read, arg_kinds=(st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64)) as owner:
        assert read(a, 2) == 2 and read(a, -1) == 127
        assert owner.pack_hits == 1 and sys.getrefcount(a) == ra + 1
        assert read(b, 2) == 202
        assert owner.pack_hits == 1 and sys.getrefcount(a) == ra
        assert sys.getrefcount(b) == rb + 1
        # A decline after borrowing the pack must release the snapshot.
        with pytest.raises(IndexError):
            read(b, 1000)
        assert owner.pack_hits == 2 and sys.getrefcount(b) == rb
        assert read(a, 0) == 0 and owner.pack_hits == 2
    del owner
    assert sys.getrefcount(a) == ra


def test_float_tuple_replaces_list_snapshot_and_releases_on_decline():
    from recompyler import _stencil_compile as st

    def read(xs, i):
        return xs[i]

    class Float(float):
        pass

    values = [float(i) for i in range(128)]
    values[-1] = -0.0
    frozen = tuple(values)
    refs, item_refs = sys.getrefcount(frozen), sys.getrefcount(values[2])
    with installed(read, arg_kinds=(st.ST_ARG_F64_SEQ_RO, st.ST_ARG_I64)) as owner:
        for _ in range(3):
            assert read(values, 0) == 0.0
        assert owner.dependency_hits == 1
        assert sys.getrefcount(values[2]) == item_refs + 1
        for _ in range(3):
            assert read(frozen, -1).hex() == (-0.0).hex()
        assert owner.pack_hits == 2 and owner.dependency_hits == 1
        assert sys.getrefcount(frozen) == refs + 1
        assert sys.getrefcount(values[2]) == item_refs
        values[-1] = 0.0
        replacement = tuple(values)
        assert replacement == frozen
        assert read(replacement, -1).hex() == (0.0).hex()
        assert owner.pack_hits == 2 and sys.getrefcount(frozen) == refs
        bad = frozen[:-1] + (Float(4.0),)
        hits = owner.hits
        assert read(bad, -1) is bad[-1] and owner.hits == hits
        refs = sys.getrefcount(replacement)
        with pytest.raises(IndexError):
            read(replacement, 128)
        assert owner.pack_hits == 3 and sys.getrefcount(replacement) == refs - 1


def test_numeric_tuple_packs_only_exact_conversions():
    def weighted(xs):
        total = 0
        for x in xs:
            total += x * 0.75
        return total

    mixed = tuple([3, 2.5, -0.0, -2] * 32)
    expected = weighted(mixed)
    uncached = [(1.5,) * 63, (1.5,) * 16385, mixed[:-1] + (2**53 + 1,)]
    results = [weighted(xs) for xs in uncached]
    refs = sys.getrefcount(mixed)
    with installed(weighted, arg0=[2, -5]) as owner:
        assert weighted(mixed) == weighted(mixed) == expected
        assert owner.pack_hits == 1 and sys.getrefcount(mixed) == refs + 1
        for other, value in zip(uncached, results):
            assert weighted(other) == weighted(other) == value
            assert owner.pack_hits == 1
        assert owner.hits == 8
    del owner
    assert sys.getrefcount(mixed) == refs


def test_float_tuple_aliases_share_one_owner_and_split_safely():
    from concurrent.futures import ThreadPoolExecutor
    from recompyler import _stencil_compile as st

    def pair(a, b, i):
        return a[i] + b[i]

    a = tuple(map(float, range(128)))
    b = tuple(map(float, range(200, 328)))
    refs = sys.getrefcount(a)
    kinds = (st.ST_ARG_F64_SEQ_RO,) * 2 + (st.ST_ARG_I64,)
    with installed(pair, arg_kinds=kinds) as owner:
        assert pair(a, a, 3) == pair(a, a, 3) == 6.0
        assert owner.pack_hits == 1 and sys.getrefcount(a) == refs + 1
        assert pair(a, b, 3) == 206.0
        jobs = [(a, b), (a, a), (b, b), (b, a)] * 16
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(lambda args: pair(*args, 3), jobs)) == [206., 6., 406., 206.] * 16
        assert owner.hits == len(jobs) + 3


def test_widening_cannot_publish_a_strict_float_tuple_pack():
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    def compute(a, b, c):
        result = 0
        for x, y, z in zip(a, b, c):
            result += (x - y) * z
        return result

    mixed = tuple([0.5, 2, 3, 1] * 32)
    # A homogeneous second column admits a regular numeric specialization.
    # Mixed values in every column force the bounded widening path.
    other = tuple([1.25, -3, 2, 5] * 32)
    columns = (mixed, other, mixed)
    expected = compute(*columns)
    spec = st.compile_stencil(compute, arg0=list(mixed))
    handle = st.install_numeric_variants(adapter, compute, spec)
    try:
        for _ in range(3):
            assert compute(*columns) == expected
        assert handle.owner.widened_hits == 3 and handle.owner.pack_hits == 0
    finally:
        handle.close()


def test_tuple_packs_require_deep_immutability_and_bounded_size():
    def read(rows, i):
        row = rows[i]
        return row[-1] + len(row)

    frozen = (tuple(range(128)), (), (-2**63,))
    nested = (list(range(128)),)
    outer = [tuple(range(128))]
    with installed(read) as owner:
        for rows in (nested, outer, ((1,),), (tuple(range(16385)),)):
            expected = rows[0][-1] + len(rows[0])
            assert read(rows, 0) == read(rows, 0) == expected
        nested[0][-1] = 200
        outer[0] = (-37, -91)
        assert read(nested, 0) == 328 and read(outer, 0) == -89
        assert owner.hits == 10 and owner.pack_hits == 0
        assert read(frozen, 0) == 255
        assert read(frozen, -1) == -2**63 + 1
        assert owner.pack_hits == 1
        invalid = (tuple(range(128)), (2**70,))
        assert read(invalid, 1) == 2**70 + 1
        assert owner.hits == 12 and owner.pack_hits == 1


def test_tuple_pack_limits_and_overlapping_calls():
    from concurrent.futures import ThreadPoolExecutor
    from recompyler import _stencil_compile as st

    def scan(a, b, c):
        total = 0
        for i in range(len(a)):
            total += a[i] + b[i] + c[i]
        return total

    values = [tuple(range(start, start + 4096)) for start in range(4)]
    jobs = [(values[i % 4], values[1], values[2]) for i in range(64)]
    expected = [scan(*args) for args in jobs]
    with installed(scan, arg_kinds=(st.ST_ARG_I64_SEQ_RO,) * 3) as owner:
        assert scan(*jobs[0]) == scan(*jobs[0]) == expected[0]
        assert owner.pack_hits == 2
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(lambda args: scan(*args), jobs)) == expected


@pytest.mark.parametrize("floats", [False, True])
def test_mutable_pack_snapshots_guard_each_identity(floats):
    import struct
    from recompyler import _stencil_compile as st

    def read(xs, i):
        return xs[i]

    kind = st.ST_ARG_F64_SEQ_RO if floats else st.ST_ARG_I64_SEQ_RO
    values = [float(i) if floats else i + 400 for i in range(192)]
    original_refs = sys.getrefcount(values)
    alias = values
    with installed(read, arg_kinds=(kind, st.ST_ARG_I64)) as owner:
        for _ in range(3):
            assert read(values, -1) == values[-1]
        assert owner.dependency_hits == 1 and owner.dependency_slots == len(values)
        assert read(list(values), -2) == values[-2]
        assert owner.dependency_hits == 2
        alias[-1] = -0.0 if floats else -120
        result = read(values, -1)
        assert result == alias[-1] and owner.dependency_invalidations == 1
        if floats:
            assert struct.pack("d", result) == struct.pack("d", -0.0)
        assert sys.getrefcount(values) == original_refs + 1
        for _ in range(12):
            assert read(values, -1) == alias[-1]
        assert owner.dependency_hits > 2
        alias.reverse()
        assert read(values, 0) == values[0]
        assert owner.dependency_invalidations == 2
        alias.append(33.0 if floats else 33)
        assert read(values, -1) == 33
        for _ in range(12):
            assert read(values, -1) == 33
        alias[-1] = object()
        assert read(values, -1) is alias[-1]
        assert owner.dependency_invalidations == 3


def test_nested_dependencies_check_shape_even_when_flat_values_match():
    def read(rows, i):
        row = rows[i]
        return len(row) + row[0]

    first, second = list(range(128)), list(range(200, 302))
    rows = (first, second)
    with installed(read) as owner:
        for _ in range(4):
            assert read(rows, 0) == 128
        assert owner.dependency_hits == 2
        second.insert(0, first.pop())
        assert read(rows, 1) == 230
        assert owner.dependency_invalidations == 1
        for _ in range(12):
            assert read(rows, 0) == 127
        first[0] = 77
        assert read(rows, 0) == 204
        assert owner.dependency_invalidations == 2
        with pytest.raises(IndexError):
            read(rows, 8)


def test_mutable_pack_decline_releases_pins_and_concurrent_borrowers():
    from concurrent.futures import ThreadPoolExecutor
    from recompyler import _stencil_compile as st

    def read(xs, i):
        return xs[i]

    values = list(range(10001, 11001))
    token = values[-1]
    refs = sys.getrefcount(token)
    with installed(read, arg_kinds=(st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64)) as owner:
        for _ in range(4):
            assert read(values, 0) == 10001
        assert sys.getrefcount(token) == refs + 1
        with pytest.raises(IndexError):
            read(values, 1100)
        assert sys.getrefcount(token) == refs
        batches = [list(range(i, i + 500)) for i in range(8)]
        jobs = [b for b in batches for _ in range(15)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(lambda b: read(b, 450), jobs)) == [b[450] for b in jobs]
        assert owner.dependency_invalidations > 0


def test_unaligned_nested_edits_and_late_guard_failure():
    from recompyler import _stencil_compile as st

    def read(rows, i, j):
        row = rows[i]
        return row[j]

    class Number(int):
        def __eq__(self, other):
            raise AssertionError("validation invoked equality")

    values = list(range(1100))
    rows = [[1, 2, 3], values, (), values, (4,)]
    with installed(read, arg_kinds=(st.ST_ARG_I64_ROWS, st.ST_ARG_I64, st.ST_ARG_I64)) as owner:
        for _ in range(5):
            assert read(rows, 1, -1) == 1099
        scans = owner.dependency_vector_slots
        for k in (0, 3, 7, 8, 14, 15, 16, 31, 32, 127, 128, 1023, 1024, 1087, 1088, 1099):
            values[k] += 700
        assert read(rows, 3, -1) == 1799
        assert owner.dependency_changed_slots == 32
        assert owner.dependency_repairs == 1
        if scans:
            assert owner.dependency_vector_slots - scans == 1088
        values[0] -= 500
        values[1087] = Number(9)
        assert read(rows, 1, 1087) is values[1087]
        assert owner.dependency_repairs == 1
        values[1087] = 99
        assert read(rows, 1, 0) == 200


def test_same_read_only_rows_borrow_one_pack_until_inputs_split():
    from recompyler import _stencil_compile as st

    def pair(a, b, i, j):
        return a[i][j] + b[i][j]

    a = [list(range(2000))]
    b = [a[0].copy()]
    kinds = (st.ST_ARG_I64_ROWS,) * 2 + (st.ST_ARG_I64,) * 2
    with installed(pair, arg_kinds=kinds) as owner:
        for _ in range(6):
            assert pair(a, b, 0, -1) == 3998
        before = owner.dependency_shared_slots
        b[0][-1] = -5
        a[0][-1] = 3
        assert pair(a, a, 0, -1) == 6
        assert owner.dependency_shared_slots - before == 2000
        assert pair(a, b, 0, -1) == -2
        assert pair(b, b, 0, -1) == -10
        with pytest.raises(IndexError):
            pair(b, b, 0, 2000)
        a[0][-1] = 55
        assert pair(b, a, 0, -1) == 50


def test_partial_pack_repairs_preserve_aliases_and_discard_failed_conversions():
    from recompyler import _stencil_compile as st

    def read(rows, i):
        row = rows[i]
        return row[-1] + len(row)

    data = list(range(250))
    rows = [data, (), data]
    with installed(read) as owner:
        for _ in range(4):
            assert read(rows, 0) == 499
        data[-1] = 73
        assert read(rows, 2) == read(rows, 0) == 323
        assert owner.dependency_repairs == 1
        assert owner.dependency_changed_slots == owner.dependency_recomputed == 2
        # An early valid edit followed by a failed layout conversion
        # cannot leave a partially patched pack available to future calls.
        data[0] = 78
        data[-1] = 1.25
        assert read(rows, 2) == 251.25
        data[-1] = 91
        assert read(rows, 2) == 341

    def lookup(xs, i):
        return xs[i]

    values = [float(i) for i in range(1200)]
    with installed(lookup, arg_kinds=(st.ST_ARG_F64_SEQ_RO, st.ST_ARG_I64)) as owner:
        for _ in range(6):
            assert lookup(values, 2) == 2.0
        for i in range(60):
            values[i] = -i / 3.0
            assert lookup(values, i) == values[i]
        assert owner.dependency_repairs == owner.dependency_recomputed == 60
        values[10] = 8
        assert type(lookup(values, 10)) is int
        assert owner.dependency_repairs == 60

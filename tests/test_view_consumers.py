"""Differential tests for direct consumers of temporary slices."""
import ctypes
import random
import sys

import pytest


@pytest.fixture
def attach():
    if not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"):
        pytest.skip("requires the native frame fork")
    from _recompyler_adapter import adapter

    handles = []

    def install(fn):
        handle = adapter.install_indexed_reduction(fn)
        assert handle is not None
        handles.append(handle)
        return handle.owner

    yield install
    for handle in handles:
        handle.close()


def window_fn(expr):
    ns = {}
    exec(f"def f(rows, start, stop, step):\n    for row in rows:\n        yield {expr}", ns)
    return ns["f"]


@pytest.mark.parametrize("op", ["min", "max", "len", "sum", "all", "any", "tuple", "list"])
def test_slice_results_and_exceptions(attach, op):
    fn = window_fn(f"{op}(row[start:stop:step])")
    rng = random.Random(241)
    bounds = [None, -1024, -19, -1, 0, 4, 9, 33, 127, 2**90]
    cases = []
    for _ in range(500):
        n = rng.choice([0, 1, 2, 5, 32, 65, 257])
        data = [rng.randrange(128) for _ in range(n)]
        if n and rng.randrange(3) == 0:
            data[-1] = rng.choice([True, 2**130, 1.5, None])
        rows = [tuple(range(5)), data, tuple(data), bytes(range(40)), bytearray(range(64)), range(-20, n, 2)]
        cases.append((rows, rng.choice(bounds), rng.choice(bounds), rng.choice([None, -3, -1, 0, 1, 2, 2**77])))

    def run(args):
        results = []
        try:
            for value in fn(*args):
                results.append((type(value), value, value.__sizeof__()))
        except (TypeError, ValueError, IndexError) as exc:
            results.append((type(exc), str(exc)))
        return results

    expected = [run(case) for case in cases]
    stats = attach(fn)
    assert [run(case) for case in cases] == expected
    assert stats.slice_views > 20
    assert stats.shared_views == 0


def test_two_consumers_share_only_the_same_bounds(attach):
    def same(a, starts, width):
        for i in starts:
            yield max(a[i:i+width]) - min(a[i:i+width])

    def different(a, starts, width):
        for i in starts:
            yield max(a[i:i+width]) - min(a[i+1:i+width])

    for f in (same, different):
        args = (list(range(200)), range(100), 32)
        expected = list(f(*args))
        stats = attach(f)
        assert list(f(*args)) == expected
        assert stats.hits == 99
        assert stats.shared_views == (99 if f is same else 0)
        assert stats.slice_views == stats.hits + stats.shared_views


def test_arithmetic_bounds_and_oversized_inputs(attach):
    def f(data, ix, width):
        for i in ix:
            yield sum(data[i-width:i+1:2]) + len(data[i-width:i+1:2])

    data = list(range(9000))
    cases = [(data, [5, 30, 999, 2000, 8001], n) for n in (0, 1, 5, 8000, 2**100)]
    expected = [list(f(*case)) for case in cases]
    stats = attach(f)
    assert [list(f(*case)) for case in cases] == expected
    assert 0 < stats.shared_views < 20


def test_extrema_preserve_first_object_on_ties(attach):
    for op in ("min", "max"):
        f = window_fn(f"{op}(row[:])")
        x, y = int("34567"), int("34567")
        assert x is not y
        stats = attach(f)
        got = list(f([[0], [x, y], [True, 1], [1, True]], 0, 0, 0))
        assert got[1] is x and got[2] is True and got[3] is not True
        assert stats.hits == 3


def test_full_tuple_identity_and_independent_list(attach):
    data = tuple(range(9))
    f = window_fn("tuple(row[:])")
    owner = attach(f)
    assert all(v is data for v in f([data]*4, 0, 0, 0))
    assert owner.hits == 3
    f = window_fn("list(row[:])")
    attach(f)
    a, b = f([data]*2, 0, 0, 0)
    b.append(-1)
    assert a == list(data) and b == [*data, -1]
    assert a.__sizeof__() == b.__sizeof__()


def test_fallback_after_iteration_does_not_replay(attach):
    events = []

    class Bound:
        def __index__(self):
            events.append("bound")
            return 2

    class Value:
        def __bool__(self):
            events.append("bool")
            return True

    def f(rows, stop):
        for row in rows:
            yield any(row[:stop])

    stats = attach(f)
    assert list(f([[1], [0, Value()], [True, Value()]], Bound())) == [True]*3
    assert events == ["bound", "bound", "bool", "bound"]
    events.clear()
    assert list(f([[1], [0, Value()], [True, Value()]], 2)) == [True]*3
    assert events == ["bool"]
    assert stats.hits == 1


def test_shared_guard_rechecked_after_generator_resume(attach):
    f = window_fn("sum(row[:]) + len(row[:])")
    owner = attach(f)

    def rows():
        yield [1]
        yield [2]
        f.__globals__["len"] = lambda values: 70
        yield [3]
        del f.__globals__["len"]
        yield [4]

    assert list(f(rows(), 0, 0, 0)) == [2, 3, 73, 5]
    assert owner.shared_views == 2


def test_unsupported_float_sum_and_custom_slice(attach):
    events = []

    class Subclass(list):
        def __getitem__(self, ix):
            events.append(ix)
            return [5.25]

    fn = window_fn("sum(row[:])")
    owner = attach(fn)
    assert list(fn([[1], [1e16, 1.0, -1e16], Subclass()], 0, 0, 0)) == [1, 1.0, 5.25]
    assert events == [slice(None)]
    assert owner.hits == 0


def test_inventory_counts_syntax_without_running_code(tmp_path):
    from tools.kernel_lab.slice_inventory import inventory
    (tmp_path / "sample.py").write_text("""
raise RuntimeError("must never run")
def score(rows):
    for row in rows:
        tmp = row[1:]
        if row[:] == tmp:
            print(sum(row[:4]))
        tmp[:] = tmp
        for x in row[:-1]:
            yield x
        def nested():
            return len(row[:])
""")
    (tmp_path / "invalid.py").write_text("if (")
    result = inventory(tmp_path)
    assert result["files"] == 2
    assert result["errors"] == [dict(path="invalid.py", error="SyntaxError")]
    assert [s["consumer"] for s in result["sites"]] == [
        "assignment", "comparison", "builtin", "write", "iteration", "builtin"]
    assert [s["for_loop"] for s in result["sites"]] == [4]*5 + [None]


def test_consumer_checks_detect_lost_sharing_and_unsafe_hits():
    from tools.kernel_lab.coverage_audit import consumer_checks

    def sample(n, shared):
        return dict(builds=[dict(rows=[dict(slice_views=n, shared_views=shared)])])

    steps = 768*180 - 1
    checks = consumer_checks(dict(window_span=sample(2*steps, 0),
                                  sum_length=sample(2*steps, steps),
                                  float_windows=sample(1, 0),
                                  escaping_windows=sample(0, 0)))
    assert {name for name, check in checks.items() if check["passed"]} == {"sum_length", "escaping_windows"}


def test_inventory_distinguishes_local_reads_and_direct_calls(tmp_path):
    from tools.kernel_lab.slice_inventory import inventory
    (tmp_path / "reads.py").write_text("""
def f(data):
    first = data[1:]
    for x in first:
        pass
    second = data[:-1]
    if sum(second):
        print(second)
    third = data[2:]
    print(third, third)
    fourth = data[3:]
    def nested():
        return len(fourth)
    return zip(data[:-1], data[1:])
""")
    first, second, third, fourth, left, right = inventory(tmp_path)["sites"]
    assert first["adjacent"] == dict(name="first", line=4, consumer="iteration", call=None)
    assert second["adjacent"] == dict(name="second", line=7, consumer="builtin", call="sum")
    assert third["adjacent"] is fourth["adjacent"] is None
    assert left["call"] == right["call"] == "zip"


def test_equivalent_programs_match_and_use_expected_native_paths(attach):
    from tools.kernel_lab.view_flow import matrix
    results = {}
    for name, source, expected in matrix():
        ns = {}
        body, driver = source.split("print(")
        exec(body, ns)
        expr = driver.strip()[:-1]
        original = eval(expr, ns)
        family = name.split("_")[1]
        assert results.setdefault(family, original) == original
        owner = attach(ns.get("score") or ns["project"])
        assert eval(expr, ns) == original, name
        assert {key: getattr(owner, "hits" if key == "regions" else key)
                for key in expected} == expected, name


def test_named_snapshots_survive_aliases_and_mutation(attach):
    def f(data, starts):
        saved = []
        for i in starts:
            win = data[i::2]
            s = sum(win)
            saved.append((s, win, win.__sizeof__()))
            data[i] += 20
        return saved, win is saved[-1][1], data

    expected = f(list(range(12)), range(10))
    owner = attach(f)
    assert f(list(range(12)), range(10)) == expected
    assert owner.bound_views == 9 and owner.slice_views == 0


def test_stream_empty_and_wide_int_decline(attach):
    def f(data, starts, w):
        total, x = 23, None
        for i in starts:
            win = data[i:i+w]
            for x in win:
                total -= x
        return total, x, win

    starts = [0, 1, 2, 4, 6, 8, 12, 100, -3]
    rows = [[0, 1, 2, 3, 4, 5, 2**100, 4], (2, 4, 1, 2), [], [0.25, 0.5, 2]]
    cases = [(data, starts, w) for data in rows for w in (0, 1, 4, 2**80)]
    expected = [f(*args) for args in cases]
    owner = attach(f)
    assert [f(*args) for args in cases] == expected
    assert owner.stream_steps > 0


def test_zip_truncation_overflow_and_rebinding(attach):
    def f(rows, other):
        t = 0
        a = b = None
        for row in rows:
            for a, b in zip(row[::-1], other[1:]):
                t += a * b
        return t, a, b

    m = 2**30 - 1
    cases = [([[1], [2, 3, 4], [], [0]], [2, 3, 4]),
             ([[m]*32]*3, [m]*33), ([[1], [2, 0.5]], [0, 4, 5])]
    expected = [f(*args) for args in cases]
    owner = attach(f)
    assert [f(*args) for args in cases] == expected
    assert owner.stream_steps == 3
    f.__globals__["zip"] = lambda a, b: [(7, 11)]
    try:
        assert f([[1]]*5, [0, 1]) == (385, 7, 11)
        assert owner.stream_steps == 3
    finally:
        del f.__globals__["zip"]


def test_append_observable_loop_values_and_aliases(attach):
    def project(data, starts, result):
        x = None
        for i in starts:
            window = data[i+1:]
            for x in window:
                result.append((data[i], x))
        return result, x, window

    data = list(range(12))
    expected = project(data, range(12), [])
    owner = attach(project)
    assert project(data, range(12), []) == expected
    assert owner.stream_steps == 55
    aliased = [1, 2, 3]
    assert project(aliased, [0, 1], aliased)[0] == [1, 2, 3, (1, 2), (1, 3),
                                                   (2, 3), (2, (1, 2)), (2, (1, 3))]
    assert owner.stream_steps == 55


def test_zip_pair_output_identity_and_no_duplicate_callbacks(attach):
    def pairs(rows, out):
        last = None
        for row in rows:
            for last in zip(row[:-1], row[1:]):
                out.append(last)
        return last

    owner = attach(pairs)
    out = []
    assert pairs([[1, 2, 3]]*5, out) is out[-1]
    assert out == [(1, 2), (2, 3)]*5
    assert owner.stream_steps == 8

    class Sink:
        def append(self, obj):
            out.append(obj)
            if len(out) == 4:
                raise KeyError("stop")

    out.clear()
    with pytest.raises(KeyError, match="stop"):
        pairs([[1, 2, 3]]*5, Sink())
    assert out == [(1, 2), (2, 3)]*2
    assert owner.stream_steps == 8

"""Differential tests for direct consumers of temporary slices."""
import ctypes
import os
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


def test_whole_float_sum_matches_interpreter_bits_and_declines_mixed_rows(attach):
    import struct

    def score(rows, stride):
        total = -0.0
        for row in rows:
            total += sum(row[::stride])
        return total

    rng = random.Random(452)
    rows = [[], [1e16, 1.0, -1e16], [-0.0], [1e308, 1e308], [float("inf")],
            [float("inf"), -float("inf")], [float("nan")], [5e-324, -5e-324]]
    rows.extend([rng.uniform(-1e8, 1e8) for _ in range(n)] for n in range(128))
    cases = [([row], step) for row in rows for step in (1, 2, -1)]
    cases.extend([(rows[8:], 1), ([], 1)])
    expected = [struct.pack("d", score(*args)) for args in cases]
    owner = attach(score)
    assert [struct.pack("d", score(*args)) for args in cases] == expected
    assert owner.whole_hits > 0 and owner.slice_views >= len(rows)
    before = owner.whole_hits
    assert score([[1.25], [1, 2.0]], 1) == 4.25
    with pytest.raises(ValueError):
        score([[0.0]], 0)
    assert owner.whole_hits == before


def test_pair_output_tracking_matches_build_tuple(attach):
    import gc

    def collect(rows):
        result = []
        for row in rows:
            for item in row[1:]:
                result.append((row[0], item))
        return result

    marker = []
    rows = [[1, 2, 3], [4, 5, marker], [marker, 7]]
    expected = collect(rows)
    owner = attach(collect)
    actual = collect(rows)
    assert owner.whole_hits == owner.hits == 1 and actual == expected
    assert actual[-1][0] is actual[-2][1] is marker
    assert [gc.is_tracked(x) for x in actual] == [gc.is_tracked(x) for x in expected]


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
        return dict(builds=[dict(rows=[dict(hits=int(bool(n)), slice_views=n, shared_views=shared)])])

    steps = 768*180
    checks = consumer_checks(dict(window_span=sample(2*steps, 0),
                                  sum_length=sample(2*steps, steps),
                                  float_windows=sample(1, 0),
                                  escaping_windows=sample(0, 0)))
    assert {name for name, check in checks.items() if check["passed"]} == {"sum_length"}
    n = 256 * 100
    row = dict(name="collect@2#1", hits=1, regions=0, slice_views=n, bound_views=0, stream_steps=n)
    cases = {"escaping_windows": dict(builds=[dict(rows=[row])])}
    assert consumer_checks(cases)["escaping_windows"]["passed"]
    row["bound_views"] += 1
    assert not consumer_checks(cases)["escaping_windows"]["passed"]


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
        counts = dict(hits=owner.whole_hits, regions=owner.hits - owner.whole_hits)
        assert {key: counts[key] if key in counts else getattr(owner, key)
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

def test_whole_entry_late_miss_and_generator_do_not_repeat_effects(attach):
    def score(rows):
        total = 7
        for row in rows:
            total += sum(row[1:])
        return total

    events = []

    class Late:
        def __radd__(self, other):
            events.append(other)
            return other + 17

    owner = attach(score)
    assert score([[0, 1], [1, 2], [0, 3, Late()]]) == 30
    assert events == [3] and owner.whole_hits == 0
    assert owner.slice_views == 1  # middle row only, no abandoned work
    assert score(((0, 10), (1, 9))) == 26
    assert owner.whole_hits == 1 and owner.slice_views == 3

    def stream():
        for i in range(6):
            events.append(i)
            yield [0, i]

    assert score(stream()) == 22 and events == [3, *range(6)]
    assert owner.whole_hits == 1 and owner.slice_views == 8


def test_whole_slice_guards_exceptions_and_rebinding(attach):
    def score(data, starts, width):
        total = 5
        for i in starts:
            part = data[i:i + width]
            total -= max(part) - min(part)
        return total

    owner = attach(score)
    data = [3, 8, -4, 19]
    assert score(data, [0, 1], 2) == -12
    assert owner.whole_hits == 1 and owner.shared_views == 2
    with pytest.raises(ValueError, match="max"):
        score(data, [0, 1, 55], 2)
    assert owner.whole_hits == 1
    score.__globals__["max"] = lambda part: 100
    try:
        assert score(data, [0, 1], 2) == -196
        assert owner.whole_hits == 1
    finally:
        del score.__globals__["max"]


def test_whole_inner_product_overflow_restarts_without_partial_commit(attach):
    def score(rows, weights):
        total = 0
        for row in rows:
            for a, b in zip(row[:], weights[1:]):
                total += a * b
        return total

    m = 2**30 - 1
    owner = attach(score)
    assert score([[m]*6]*3, [0]+[m]*6) == 18*m*m
    assert owner.whole_hits == 0
    assert score([[7], [], [2, 3]], [0, 5]) == 45
    assert owner.whole_hits == 1


@pytest.mark.parametrize("named", [False, True])
def test_generated_whole_slice_reductions_match_python(attach, named):
    rng = random.Random(101)
    cases = []
    for _ in range(80):
        data = [rng.randrange(-100, 101) for _ in range(rng.randrange(3, 50))]
        if rng.randrange(5) == 0:
            data[-1] = rng.choice([None, 2**90, 0.5])
        starts = [rng.randrange(-60, 70) for _ in range(rng.randrange(1, 15))]
        cases.append((data, starts, rng.randrange(-20, 60), rng.choice([-3, -1, 0, 1, 2])))
    cases.append(([10, 3, -9], [0], 3, 1))

    def observe(fn, args):
        try:
            result = fn(*args)
            return type(result), result
        except Exception as err:
            return type(err), str(err)

    source = "xs[i:i+w:s]"
    binding = f"part = {source}\n        " if named else ""
    for expression in ("sum({x})", "max({x}) - min({x})", "len({x}) + sum({x})",
                       "any({x})", "all({x})", "list({x})[1]", "tuple({x})[0]"):
        term = expression.format(x="part" if named else source)
        ns = {}
        exec(f"""
def score(xs, starts, w, s):
    total = 17
    for i in starts:
        {binding}total -= {term}
    return total
""", ns)
        fn = ns["score"]
        expected = [observe(fn, args) for args in cases]
        owner = attach(fn)
        assert [observe(fn, args) for args in cases] == expected, expression
        assert owner.whole_hits, expression

def _dot(left, right):
    total = 0
    for x, y in zip(left, right):
        total += x * y
    return total


def test_zip_resume_uses_live_lists_and_real_frame(attach):
    events = []

    class Item:
        def __mul__(self, other):
            frame = sys._getframe(1)
            events.append((frame.f_code, frame.f_locals["total"], frame.f_locals["x"] is self, other))
            left.append(6)
            right.extend([8, 9])
            left[-2] = 7
            return 11

    left, right = [2, 3, Item(), 4], [1.5, 2, 3]
    owner = attach(_dot)
    assert _dot(left, right) == 9 + 11 + 7*8 + 6*9
    assert events == [(_dot.__code__, 9.0, True, 3)]
    assert owner.hits == 1 and owner.whole_hits == 0 and owner.stream_steps == 2


def test_zip_exception_after_partial_progress(attach):
    class Bad(int):
        def __rmul__(self, value):
            raise LookupError(value)

    owner = attach(_dot)
    with pytest.raises(LookupError) as exc:
        _dot((4, 5, 6), (7, Bad(2), 3))
    assert exc.value.args == (5,)
    assert owner.stream_steps == 1 and owner.whole_hits == 0
    assert _dot([1, 2, 3], (4, 5)) == 14
    assert owner.stream_steps == 3 and owner.whole_hits == 1


def test_zip_global_and_custom_iteration(attach, monkeypatch):
    owner = attach(_dot)
    assert _dot(iter([2, 3]), [4, 5]) == 23
    monkeypatch.setitem(_dot.__globals__, "zip", lambda a, b: [(11, 17)])
    assert _dot([2, 3], [4, 5]) == 187
    assert owner.hits == 0


@pytest.mark.parametrize("op", ["+=", "-="])
def test_zip_numeric_prefix_differential(attach, op):
    import struct
    ns = {}
    exec(f"""def compute(a, b):
    value = 3
    for x, y in zip(a, b):
        value {op} x * y
    return value
""", ns)
    fn = ns["compute"]

    def evaluate(case):
        value = fn(*case)
        return type(value), struct.pack("<d", value) if type(value) is float else value

    rng = random.Random(5217)
    m = 2**30 - 1
    choices = [m, -m, 2, 1, -4, -0., 0.1, 2.**-54, 1e20, 1e-20]
    cases = [(rng.choices(choices, k=100), tuple(rng.choices(choices, k=100))) for _ in range(200)]
    cases.extend([([m]*30, [m]*30), ([1, 2**90], [4, 5]), ([2, 1e308], [3, 1e308]),
                  ([1, float("nan")], [4, float("nan")]), ([], []),
                  ([1., m, m], [0., m, m]), ([1., 1. + 2.**-27], [-1., 1. - 2.**-27])])
    oracle = list(map(evaluate, cases))
    owner = attach(fn)
    assert list(map(evaluate, cases)) == oracle
    assert owner.whole_hits >= 200 and owner.hits > owner.whole_hits


def test_snapshot_observations_are_keyed_by_row_and_column(attach):
    def collect(data, starts):
        windows = []
        for i in starts:
            windows.append(data[i:i+5:2])
        data[-1] = -5
        windows[-1][-1] = 42
        data[-1] = 91
        return data[-1], windows[0][-1], windows[-1][-1], windows[1][2], len(windows)

    rng = random.Random(314)
    cases = [([object(), 8, 9, 10, rng.randrange(500)], [0] * count)
             for count in range(2, 16)]
    expected = [collect(data.copy(), starts) for data, starts in cases]
    owner = attach(collect)
    assert [collect(data, starts) for data, starts in cases] == expected
    assert all(data[-1] == 91 for data, _ in cases)
    assert owner.whole_hits == len(cases) and not owner.bound_views
    assert owner.stream_steps == sum(len(starts) for _, starts in cases)


def test_window_guard_preserves_errors_callbacks_and_old_values(attach):
    def collect(data, starts):
        out = []
        for i in starts:
            out.append(data[i:4])
        data[0] = 27
        out[1][0] = 13
        return out[0][0], out[1][0], data[0]

    owner = attach(collect)
    events = []
    class Bound:
        def __index__(self):
            events.append(data[0])
            return 2

    data = [4, 5, 6]
    assert collect(data, [0, 0, Bound()]) == (4, 13, 27)
    assert events == [4] and not owner.whole_hits
    data = [4, 5, 6]
    with pytest.raises(IndexError):
        collect(data, [0, 12])
    assert data == [27, 5, 6] and not owner.whole_hits
    data = [0, 0, 2]
    assert collect(data, data) == (0, 13, 27)
    assert data == [27, 0, 2] and owner.whole_hits == 1


def test_materialized_windows_survive_gc_and_preserve_aliases(attach):
    import gc

    def collect(data, indexes):
        out = []
        for index in indexes:
            out.append(data[index:index+4])
        return out, index

    data = [[], 1, 2, 3, 4]
    starts = [0, 1, 2, -3, 0] * 800
    expected, last = collect(data, starts)
    owner = attach(collect)
    thresholds = gc.get_threshold()
    try:
        gc.set_threshold(60, 10, 10)
        actual, index = collect(data, starts)
    finally:
        gc.set_threshold(*thresholds)
    assert actual == expected and index == last
    assert owner.whole_hits == 0 and owner.bound_views == len(starts)-1
    assert owner.hits == owner.stream_steps == len(starts)-1
    data[1] = 100
    actual[0][1] = 101
    assert actual[4][1] == 1 and actual[4][0] is data[0]


def test_windows_resume_at_first_invalid_index(attach):
    calls = []

    class Bound:
        def __index__(self):
            calls.append("index")
            return 1

    def collect(data, indexes, out):
        for index in indexes:
            out.append(data[index:4])
        return out

    owner = attach(collect)
    data = [1, 2, 3, 4]
    assert collect(data, [0, 2, Bound(), 3], []) == [data, [3, 4], [2, 3, 4], [4]]
    assert calls == ["index"] and owner.bound_views == 1
    saved = []
    with pytest.raises(TypeError):
        collect(data, [0, 2, "bad"], saved)
    assert saved == [data, [3, 4]]

    class Custom(list):
        def append(self, row):
            calls.append(row)
    assert collect(data, [0, 1, 2], Custom()) == []
    assert calls[1:] == [data, data[1:], data[2:]]


def test_pair_hash_checks_types_and_empty_rows(attach):
    def pairs(rows):
        out = []
        for row in rows:
            for pair in zip(row[:-1], row[1:]):
                out.append(pair)
        return len(out), hash(tuple(out))

    rows = [[], [-1], [2**160, -1, -2], (4, 9, 20)]
    expected = pairs(rows)
    h = attach(pairs)
    assert pairs(rows) == expected and h.whole_hits == 1
    with pytest.raises(TypeError):
        pairs([*rows, [1, []]])
    assert h.whole_hits == 1


@pytest.mark.parametrize("container", [list, tuple, bytes, bytearray])
@pytest.mark.parametrize("step", [1, -1, 3, -2])
def test_scalar_views_follow_normalized_bounds(attach, container, step):
    def score(data, starts, width, step):
        result = 7
        for k in starts:
            result -= sum(data[k:k+width:step]) - len(data[k:k+width:step])
        return result

    rng = random.Random(573)
    data = container(rng.randrange(100) for _ in range(173))
    starts = [rng.randrange(-232, 243) for _ in range(37)] * 63
    width = 71 if step > 0 else -75
    expected = score(data, starts, width, step)
    owner = attach(score)
    assert score(data, starts, width, step) == expected
    assert owner.whole_hits == 1 and owner.reused_views > 0
    assert 0 < owner.view_reads < sum(len(data[i:i+width:step]) for i in starts)
    if container in (list, bytearray):
        data[39] = 213
        assert score(data, starts, width, step) == 7 - sum(
            sum(data[i:i+width:step]) - len(data[i:i+width:step]) for i in starts)


def test_prefix_reads_only_exact_values_and_never_calls_unused_hooks(attach):
    def score(data, starts, span):
        total = 3
        for start in starts:
            total += sum(data[start:start+span])
        return total

    calls = []

    class Hook:
        def __radd__(self, value):
            calls.append(value)
            return value + 7

    starts = [0, 4, 9, 23, 6] * 164
    data = [True, False, -1, 7] * 22 + [Hook()]
    expected = score(data, starts, 29)
    owner = attach(score)
    assert score(data, starts, 29) == expected
    assert calls == [] and owner.whole_hits == 1
    data[-1] = 21
    assert score(data, starts, 29) == expected
    assert owner.reused_views > 0
    data[-1] = Hook()
    assert score(data, starts + [88], 29) == expected + 7
    assert calls == [0] and owner.whole_hits == 2


def test_view_key_includes_source_and_normalized_extent(attach):
    def total(rows):
        result = 0
        for data in rows:
            result += max(data[1::2]) + min(data[1::2])
        return result

    rng = random.Random(411)
    data = [[rng.randrange(-431, 432) for _ in range(i)] for i in range(19, 280)]
    rows = data * 4 + data[:3] * 300
    expected = total(rows)
    owner = attach(total)
    assert total(rows) == expected and owner.whole_hits == 1
    assert owner.reused_views > 0 and owner.shared_views == len(rows)
    data[0][3] = 5000
    assert total(rows) == sum(max(row[1::2]) + min(row[1::2]) for row in rows)
    with pytest.raises(ValueError):
        total(rows + [[]])


def test_scalar_truth_keeps_short_circuit_and_drops_failed_call(attach):
    class Explodes:
        def __bool__(self):
            raise RuntimeError("observed")

    def score(rows):
        result = 0
        for r in rows:
            result += any(r[:])
        return result

    row = [None] * 20 + [True, Explodes()]
    owner = attach(score)
    assert score([row]*900) == 900
    assert owner.reused_views and owner.view_reads < 900*21
    before = owner.reused_views, owner.view_reads, owner.whole_hits
    with pytest.raises(RuntimeError, match="observed"):
        score([row]*900 + [[Explodes()]])
    assert (owner.reused_views, owner.view_reads, owner.whole_hits) == before


def _adjacent(rows):
    result = []
    for row in rows:
        for pair in zip(row[:-1], row[1:]):
            result.append(pair)
    return result


def _anchored(rows):
    result = []
    for row in rows:
        for value in row[1:]:
            result.append((row[0], value))
    return result


@pytest.mark.parametrize("producer", [_adjacent, _anchored])
def test_return_demand_direct_reads(attach, producer):
    def reads(rows):
        return (len(producer(rows)), producer(rows)[1], producer(rows)[-2][-1],
                producer(rows)[-1][0], producer(rows)[0][1])

    rng = random.Random(109)
    cases = [[[], [object(), object(), object()], (), *[
        tuple(object() for _ in range(rng.randrange(20))) for _ in range(rng.randrange(12))
    ], []] for _ in range(80)]
    expected = [reads(rows) for rows in cases]
    stats = attach(producer)
    assert [reads(rows) for rows in cases] == expected
    assert stats.projected_calls == 5 * len(cases)
    assert stats.materialized_pairs == len(cases)
    assert stats.checked_pairs == 0


def test_return_demand_no_early_exit_or_lost_errors(attach):
    def size(rows):
        return len(_adjacent(rows))

    def first(rows):
        return _adjacent(rows)[0]

    def last(rows):
        return _adjacent(rows)[-1][1]

    def invalid_field(rows):
        return _adjacent(rows)[-1][2]

    stats = attach(_adjacent)
    assert size([]) == 0
    for fn in (first, last):
        with pytest.raises(IndexError, match="list index out of range"):
            fn([[], [1]])
        with pytest.raises(TypeError):
            fn([[1, 2], None, [3, 4]])
    with pytest.raises(IndexError, match="tuple index out of range"):
        invalid_field([[1, 2]])
    assert stats.projected_calls == 2
    assert stats.materialized_pairs == 1


def test_return_demand_retains_escaping_lists_and_calls(attach):
    def collect(rows):
        return [_adjacent(rows) for _ in range(3)]

    def consume(fn, rows):
        return fn(_adjacent(rows))

    stats = attach(_adjacent)
    values = collect([[0, 1, 2]])
    assert len({id(x) for x in values}) == len({id(x[0]) for x in values}) == 3
    values[0].clear()
    assert values[1] == [(0, 1), (1, 2)]
    assert consume(lambda actual: actual, [[2, 4]]) == [(2, 4)]
    assert not stats.projected_calls and not stats.reused_calls
    assert consume(len, [[2, 4]]) == 1
    assert stats.projected_calls == 1


def test_return_demand_private_reuse_checks_every_pair(attach):
    def score(groups):
        total = 200
        for rows in groups:
            parts = _adjacent(rows)
            total -= len(parts) * parts[-1][1]
        return total

    a = [[3, 5, 7, 11]]
    b = [[3, 5, 7, 23]]
    groups = [a, a, a, b, [[0, 1]], a]
    expected = score(groups)
    stats = attach(_adjacent)
    assert score(groups) == expected
    assert stats.reused_calls == 2
    assert stats.materialized_pairs == 8
    assert stats.prefix_pairs == 2
    assert stats.checked_pairs >= 9

    def mutate():
        yield a
        a[0][-1] = 29
        yield a

    assert score(mutate()) == 200 - 3 * (11 + 29)
    assert stats.reused_calls == 2
    assert score([a] * 32) == 200 - 3 * 29 * 32
    assert stats.reused_calls > 2


def test_return_demand_packed_loads_and_late_failure(attach):
    def score(groups):
        total = 1
        for rows in groups:
            values = _adjacent(rows)
            total += values[-1][1]
        return total

    a, b = [[1, 2, 3]], [[1, 2, 4]]
    groups = [a, a] + [b, a] * 32
    expected = score(groups)
    stats = attach(_adjacent)
    assert score(groups) == expected
    assert stats.reused_calls == 1
    assert stats.checked_pairs == 2 * (len(groups) - 1)
    assert stats.prefix_pairs == len(groups) - 2
    assert stats.materialized_pairs == len(groups)


def test_return_demand_pair_tracking_and_fresh_identity(attach):
    import gc

    def first(fn, rows):
        return fn(rows)[0]

    attach(_adjacent)
    attach(_anchored)
    for fn, tracked in ((_adjacent, True), (_anchored, False)):
        rows = [(10, 20, 30)]
        value = first(fn, rows)
        assert gc.is_tracked(value) == tracked
        assert first(fn, rows) is not value
        assert gc.is_tracked(fn(rows)[0]) == tracked


def test_return_demand_monitoring_preserves_len_call(attach):
    def size(rows):
        return len(_adjacent(rows))

    stats = attach(_adjacent)
    mon = sys.monitoring
    calls = []
    tool = next(k for k in range(6) if mon.get_tool(k) is None)
    mon.use_tool_id(tool, "test return demand")
    try:
        mon.register_callback(tool, mon.events.CALL, lambda code, pos, fn, arg: calls.append(fn))
        mon.set_local_events(tool, size.__code__, mon.events.CALL)
        for _ in range(12):
            assert size([[0, 1, 2]]) == 2
        assert calls == [_adjacent, len] * 12
        assert stats.projected_calls == 0
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)


@pytest.mark.parametrize("producer", [_anchored, _adjacent])
def test_return_demand_variable_prefixes_and_shortened_lists(attach, producer):
    def score(groups):
        total = 0
        for rows in groups:
            output = _adjacent(rows)
            total += len(output) + output[-1][1] - output[0][0]
        return total

    # A function stored in a cell has a different binding contract. Use
    # an isolated globals dictionary for the direct CALL in this test.
    from types import FunctionType
    score = FunctionType(score.__code__, {"_adjacent": producer})
    rng = random.Random(617)
    batches = []
    row = list(range(40))
    for _ in range(120):
        cut = rng.randrange(2, 41)
        row[cut-1] = rng.randrange(-100, 100)
        rows = [(), tuple(row[:cut]), [2, 3, 4]]
        batches.extend((rows, rows))
    expected = score(batches)
    stats = attach(producer)
    assert score(batches) == expected
    assert stats.reused_calls >= 120
    assert stats.prefix_pairs > 0
    assert stats.stream_steps > stats.materialized_pairs + stats.prefix_pairs


def test_scalar_dependencies_track_source_indices_bounds_and_builtin(attach):
    def compute(data, indices, width):
        total = 1
        for i in indices:
            total += max(data[i:i+width]) - min(data[i:i+width])
        return total

    data = list(range(300))
    indices = [i % 170 for i in range(700)]
    alias = data
    stats = attach(compute)
    for _ in range(4):
        assert compute(data, indices, 24) == 1 + 700 * 23
    assert stats.dependency_hits == 1
    alias[0] = -200
    assert compute(data, indices, 24) == 1 + 700 * 23 + 200 * indices.count(0)
    assert stats.dependency_invalidations == 1
    for _ in range(12):
        compute(data, indices, 24)
    indices[-1] = 0
    assert compute(data, indices, 24) == 1 + 700 * 23 + 200 * indices.count(0)
    for _ in range(12):
        compute(data, indices, 24)
    assert compute(data, indices, 19) == 1 + 700 * 18 + 200 * indices.count(0)
    assert stats.dependency_invalidations == 3
    for _ in range(12):
        compute(data, indices, 19)
    hits = stats.dependency_hits
    from types import FunctionType
    shadow = FunctionType(compute.__code__, {"max": min})
    assert shadow(data, indices, 19) == 1
    assert stats.dependency_hits == hits
    indices[-1] = 5000
    with pytest.raises(ValueError):
        compute(data, indices, 19)


def test_pair_dependencies_track_aliases_and_row_boundary(attach):
    def score(groups):
        total = 0
        for rows in groups:
            parts = _anchored(rows)
            total += len(parts) + parts[-1][1]
        return total

    def inputs():
        a, b = list(range(103)), list(range(111))
        rows = [a, b]
        alias = b
        for _ in range(8):
            yield rows
        alias[-1] = -915
        for _ in range(15):
            yield rows
        a.append(b.pop(0))
        yield rows
        rows[1] = rows[0]
        yield rows

    expected = score(inputs())
    stats = attach(_anchored)
    assert score(inputs()) == expected
    assert stats.dependency_hits > 5 and stats.dependency_invalidations == 2
    assert stats.checked_pairs < stats.stream_steps // 2


def test_pair_dependency_cache_never_retains_custom_objects(attach):
    import weakref

    class Item:
        pass

    def score(groups):
        total = 0
        for rows in groups:
            pairs = _anchored(rows)
            total += len(pairs)
        return total

    stats = attach(_anchored)
    item = Item()
    ref = weakref.ref(item)
    rows = [[item, *range(200)]]
    assert score([rows] * 6) == 1200
    assert not stats.dependency_hits
    del item, rows
    assert ref() is None


def test_zip_dependencies_preserve_types_and_resume_before_custom_calls(attach):
    def weighted(a, b):
        total = 0
        for x, y in zip(a, b):
            total -= x * y
        return total

    stats = attach(weighted)
    numbers = list(range(702))
    other = list(range(5, 707))

    def check():
        expected = -sum(x * y for x, y in zip(numbers, other))
        actual = weighted(numbers, other)
        assert actual == expected and type(actual) is type(expected)

    for _ in range(5):
        check()
    assert stats.dependency_hits == 2
    numbers[201] = 201.0
    for _ in range(6):
        check()
    assert stats.dependency_invalidations == 1
    other.pop()
    check()
    assert stats.dependency_invalidations == 2
    for _ in range(4):
        check()
    calls = []

    class Product(int):
        def __mul__(self, y):
            calls.append(y)
            return 781

    numbers[600] = Product(600)
    expected = -sum(x * y for x, y in zip(numbers, other))
    calls.clear()
    assert weighted(numbers, other) == expected
    assert calls == [other[600]]
    assert stats.dependency_invalidations == 3


def test_zip_dependencies_avoid_repeated_capture_on_churn(attach):
    def weighted(a, b):
        total = 0
        for x, y in zip(a, b):
            total += x * y
        return total

    stats = attach(weighted)
    xs = list(range(300))
    other = xs
    for i in range(100):
        other[-1] = i + 50
        assert weighted(xs, other) == sum(x * x for x in xs)
    assert stats.dependency_hits == 0
    assert stats.dependency_invalidations == 0
    for _ in range(80):
        assert weighted(xs, other) == sum(x * x for x in xs)
    assert stats.dependency_hits > 0


def test_large_rows_track_each_alias_in_order(attach):
    def reduce_rows(rows):
        score = 0
        for row in rows:
            score += sum(row[1:-1])
        return score

    data = list(range(5000))
    other = data.copy()
    rows = [data, (), other, data]
    owner = attach(reduce_rows)
    before = sum(data[1:-1]) * 3
    for _ in range(8):
        assert reduce_rows(rows) == before
    assert owner.dependency_hits > 0
    if os.getenv("RECOMPYLER_LIST_EPOCHS") == "1" and hasattr(ctypes.pythonapi, "PyUnstable_RPListEpoch"):
        assert owner.dependency_epoch_slots > 0
    else:
        assert owner.dependency_epoch_slots == 0
    rows[-1][101] += 23
    assert reduce_rows(rows) == before + 46
    assert owner.dependency_invalidations == 1
    for _ in range(10):
        assert reduce_rows(rows) == before + 46
    rows[2] = tuple(data)
    assert reduce_rows(rows) == before + 69


@pytest.mark.parametrize("nested", [False, True])
def test_dependency_sharing_requires_matching_history_and_live_alias(attach, nested):
    def dot(a, b):
        acc = 0
        for x, y in zip(a, b):
            acc += x * y
        return acc

    def sums(rows):
        acc = 0
        for row in rows:
            acc += sum(row[1:])
        return acc

    a = list(range(1031))
    b = a.copy()
    owner = attach(sums if nested else dot)
    middle = [0, 13]

    def check(peer, shared):
        before = owner.dependency_shared_slots
        if nested:
            assert sums([a, (), middle, peer]) == sum(a[1:]) + 13 + sum(peer[1:])
        else:
            assert dot(a, peer) == sum(x * y for x, y in zip(a, peer))
        assert owner.dependency_shared_slots - before == (len(a) if shared else 0)

    for _ in range(8):
        check(b, False)
    b[-2] = -91
    check(b, False)
    a[-1] = 111
    check(a, False)  # Separate old contents need separate deltas on the join.
    check(a, True)
    a[3] *= 4
    check(a, True)
    check(b, False)
    check(a, False)
    check(a, True)
    # Sharing checks must still charge the edit budget per logical row.
    before = owner.dependency_invalidations
    a[:17] = [-5] * 17
    if nested:
        assert sums([a, (), middle, a]) == 2 * sum(a[1:]) + 13
        assert owner.dependency_invalidations == before + 1
    else:
        check(a, True)
        assert owner.dependency_repairs > 0


@pytest.mark.parametrize("alias", [False, True])
def test_sparse_product_edits_merge_indices_and_guard_tail(attach, alias):
    def product(a, b):
        total = 7
        for x, y in zip(a, b):
            total -= x * y
        return total

    owner = attach(product)
    a = list(range(1200))
    b = a if alias else list(range(1210))
    for _ in range(5):
        assert product(a, b) == 7 - sum(x*y for x, y in zip(a, b))
    for i in range(64):
        a[i] += 1
        b[i] -= 7
        b[-1] += 2
        assert product(a, b) == 7 - sum(x*y for x, y in zip(a, b))
    assert owner.dependency_repairs == 64
    assert owner.dependency_changed_slots == 64 * (4 if alias else 3)
    assert owner.dependency_recomputed == 64 * (2 if alias else 1)
    a.reverse()
    assert product(a, b) == 7 - sum(x*y for x, y in zip(a, b))
    assert owner.dependency_repairs == 64


def test_sparse_product_declines_overflow_and_float_promotion(attach):
    def product(a, b):
        total = 0
        for x, y in zip(a, b):
            total += x * y
        return total

    owner = attach(product)
    x = (1 << 30) - 1
    a = [x] * 8 + [0] * 1024
    b = [x] * len(a)
    for _ in range(6):
        assert product(a, b) == 8*x*x
    a[8] = x
    assert product(a, b) == 9*x*x
    assert owner.dependency_repairs == 0
    a[8] = 0
    for _ in range(10):
        assert product(a, b) == 8*x*x
    a[1] = 0.5
    expected = 0
    for u, v in zip(a, b):
        expected += u * v
    assert product(a, b) == expected
    assert owner.dependency_repairs == 0


def test_only_overlapping_strided_windows_recompute(attach):
    def reduce_windows(data, starts):
        total = 0
        for i in starts:
            total += max(data[i:i+21:2]) - min(data[i:i+21:2])
        return total

    data = list(range(900))
    starts = list(range(600))
    owner = attach(reduce_windows)
    for _ in range(6):
        assert reduce_windows(data, starts) == 12000
    data[210] = -50
    data[212] = -70
    data[-1] = 50000
    expected = sum(max(data[i:i+21:2]) - min(data[i:i+21:2]) for i in starts)
    assert reduce_windows(data, starts) == expected
    assert owner.dependency_repairs == 1
    assert owner.dependency_recomputed == 12
    assert owner.dependency_changed_slots == 3
    # The next repair can skip nonoverlapping windows. Test the stride
    # after narrowing, including a second edit in the same windows.
    checked = owner.repair_windows
    data[210] = 4000
    data[212] = -3000
    expected = sum(max(data[i:i+21:2]) - min(data[i:i+21:2]) for i in starts)
    assert reduce_windows(data, starts) == expected
    assert owner.repair_windows - checked == 23
    assert owner.dependency_recomputed == 24
    data[200] = object()
    with pytest.raises(TypeError):
        reduce_windows(data, starts)


def test_outer_indices_cannot_be_repaired_as_plain_values(attach):
    def reduce_windows(data):
        total = 0
        for i in data:
            total += sum(data[i:i+11])
        return total

    data = list(range(600))
    owner = attach(reduce_windows)
    for _ in range(6):
        assert reduce_windows(data) == sum(sum(data[i:i+11]) for i in data)
    data[280] = 12
    assert reduce_windows(data) == sum(sum(data[i:i+11]) for i in data)
    assert owner.dependency_repairs == 0


@pytest.mark.parametrize("shared", [False, True])
def test_view_admission_measures_sparse_changes_and_bounds_rescans(attach, shared):
    def add_maxima(data, starts):
        total = 0
        for i in starts:
            total += max(data[i:i+60])
        return total

    data = list(range(1400))
    starts = [0] * 500 if shared else list(range(500))
    owner = attach(add_maxima)
    for t in range(20):
        data[3] = 5000 + t
        assert add_maxima(data, starts) == sum(max(data[i:i+60]) for i in starts)
    if shared:
        assert owner.dependency_invalidations > 0
        assert owner.dependency_repairs == 0
    else:
        assert owner.dependency_repairs == 17
        assert owner.dependency_recomputed == 17 * 4


def test_reverse_row_edits_differential(attach):
    def reduce_rows(rows):
        total = 7
        for row in rows:
            total -= max(row[-2:0:-3]) - min(row[-2:0:-3])
        return total

    rng = random.Random(12873)
    rows = [list(range(i, i + 88)) for i in range(52)]
    rows[2] = rows[10]
    owner = attach(reduce_rows)
    for t in range(200):
        if t >= 5:
            for _ in range(rng.randint(1, 4)):
                row = rng.choice(rows)
                row[rng.randrange(len(row))] = rng.randrange(-1000, 1000)
        expected = 7 - sum(max(r[-2:0:-3]) - min(r[-2:0:-3]) for r in rows)
        assert reduce_rows(rows) == expected
    assert owner.dependency_repairs > 150


def test_helper_rows_aliases_switches_and_effects(attach):
    def apply(fn, rows):
        total = 7
        for row in rows:
            total += fn(row)
        return total

    def spread(row):
        return max(row[1:]) - min(row[1:])

    def add(row):
        return sum(row)

    rows = [list(range(i, i+80)) for i in range(90)]
    rows[11] = rows[5]
    stats = attach(apply)
    for _ in range(7):
        assert apply(spread, rows) == 7 + sum(map(spread, rows))
    assert stats.whole_hits >= 5
    before = stats.reused_helper_calls
    rows[5][34] += 410
    assert apply(spread, rows) == 7 + sum(map(spread, rows))
    assert stats.dependency_recomputed == 2
    assert stats.reused_helper_calls - before == len(rows) - 2
    reads = stats.view_reads
    for _ in range(6):
        assert apply(add, rows) == 7 + sum(map(add, rows))
    assert stats.view_reads > reads
    assert stats.folded_calls == len(rows) * stats.whole_hits
    seen = []

    def effect(row):
        seen.append(row)
        return sum(row)

    before = stats.folded_calls
    assert apply(effect, rows) == 7 + sum(map(add, rows))
    assert seen == rows
    assert apply(len, rows) == 7 + sum(map(len, rows))
    assert stats.folded_calls == before
    rows[5][34] = 1 << 150
    assert apply(add, rows) == 7 + sum(map(add, rows))
    assert stats.folded_calls == before
    rows[8] = []
    with pytest.raises(ValueError):
        apply(spread, rows)


def test_helper_chain_permutations_and_rebinding(attach):
    ns = {}
    exec("""
def window(data, i, width):
    return sum(data[i:i+width])

def forward(n, data, index):
    return window(data, index, n)

def proxy(index, n, data):
    return forward(n, data, index)

def reduce_ranges(data, starts, width):
    total = 3
    for i in starts:
        total -= proxy(i, width, data)
    return total
""", ns)
    run = ns["reduce_ranges"]
    stats = attach(run)
    data, starts = list(range(1100)), list(range(900))

    def check(n):
        assert run(data, starts, n) == 3 - sum(ns["proxy"](i, n, data) for i in starts)

    for _ in range(7):
        check(45)
    before = stats.reused_helper_calls
    data[112] = -13
    check(45)
    assert stats.reused_helper_calls - before == len(starts) - 45
    assert stats.dependency_recomputed == 45
    check(35)
    starts.reverse()
    check(35)
    exec("def window(data, i, width): return max(data[i:i+width])", ns)
    check(35)
    exec("def forward(n, data, index): return sum(data[index:index+n])", ns)
    check(35)
    exec("def forward(n, data, index): return window(data, index, n)", ns)
    check(35)
    assert stats.whole_hits >= 12
    before = stats.folded_calls
    ns["window"].__code__ = (lambda data, i, width: 901).__code__
    check(35)
    assert stats.folded_calls == before
    del ns["window"]
    with pytest.raises(NameError):
        run(data, starts, 35)
    assert run(data, [], 35) == 3


def test_helper_same_code_distinct_bindings_and_profile(attach):
    code = compile("def calc(row): return sum(row[::-2])", "<calc>", "exec")
    ns, other, seen = {}, {}, []
    exec(code, ns)
    exec(code, other)
    exec("""
def aggregate(rows):
    total = 0
    for item in rows:
        total += calc(item)
    return total
""", ns)
    rows = [list(range(40)) for _ in range(80)]
    run = ns["aggregate"]
    stats = attach(run)
    for _ in range(6):
        assert run(rows) == sum(sum(row[::-2]) for row in rows)
    assert stats.reused_helper_calls > 0
    before = stats.folded_calls
    other["sum"] = lambda row: seen.append(1) or 91
    ns["calc"] = other["calc"]
    assert run(rows) == 91 * len(rows)
    assert len(seen) == len(rows)
    assert stats.folded_calls == before
    del other["sum"]
    seen.clear()

    def observe(frame, event, arg):
        if event == "call" and frame.f_code is other["calc"].__code__:
            seen.append(1)

    old = sys.getprofile()
    try:
        sys.setprofile(observe)
        assert run(rows) == sum(sum(row[::-2]) for row in rows)
    finally:
        sys.setprofile(old)
    assert len(seen) == len(rows)
    assert stats.folded_calls == before


def test_unsupported_global_helper_leaves_entry_available(attach):
    from _recompyler_adapter import adapter

    ns = {}
    exec("""
def score(row):
    row.append(0)
    return sum(row)

def run(rows):
    total = 0
    for row in rows:
        total += score(row)
    return total
""", ns)
    run = ns["run"]
    assert adapter.install_indexed_reduction(run) is None
    rows = [[3]]
    assert run(rows) == 3 and rows == [[3, 0]]
    exec("def score(row): return sum(row)", ns)
    stats = attach(run)
    assert run(rows) == 3 and stats.whole_hits == 1


@pytest.mark.parametrize("op", ["len(v)", "any(v)", "all(v)", "sum(v)", "max(v)", "min(v)", "max(v) + min(v)"])
def test_helper_stride_mutations(attach, op):
    ns = {}
    expression = op.replace("v", "row[start:stop:step]")
    exec(f"""
def evaluate(start, row, stop, step):
    return {expression}

def run(rows, a, b, stride):
    total = 2
    for row in rows:
        total -= evaluate(a, row, b, stride)
    return total
""", ns)
    run = ns["run"]
    plain = type(run)(run.__code__.replace(), ns)
    stats = attach(run)
    rng = random.Random(9124)
    rows = [[rng.randrange(-2, 4) for _ in range(79)] for _ in range(67)]
    rows[3] = rows[15]
    for t in range(90):
        if t % 15 == 0:
            a, b, stride = rng.randrange(43, 77), rng.randrange(0, 40), -rng.randrange(1, 4)
        rng.choice(rows)[rng.randrange(79)] = rng.randrange(-9, 13)
        assert run(rows, a, b, stride) == plain(rows, a, b, stride)
    assert stats.folded_calls >= 80 * len(rows)
    with pytest.raises(ValueError):
        run(rows, 0, 1, 0)


def test_helper_discovery_skips_setup_loops():
    from recompyler._native_discovery import _FunctionAnalysis

    def prepare(rows, make):
        output = [None] * len(rows)
        for i in range(len(rows)):
            output[i] = make(rows[i])
        return output

    def transform(rows, make):
        output = []
        for row in rows:
            output += make(row)
        return output

    def accumulate(rows, score):
        result = 3
        for row in rows:
            result += score(row)
        return result

    for fn in (prepare, transform):
        assert not _FunctionAnalysis(fn.__code__).region_routes()[2]
    assert _FunctionAnalysis(accumulate.__code__).region_routes()[2]


@pytest.mark.parametrize("expr", [
    "sum(part)", "len(part) - sum(part)", "sum(part) + len(part)",
    "sum(part) + sum(part)", "sum(part) - sum(part)",
])
@pytest.mark.parametrize("named", [False, True])
def test_helper_linear_window_edits(attach, expr, named):
    ns = {}
    bind = "part = data[i:i+n]" if named else ""
    if not named:
        expr = expr.replace("part", "data[i:i+n]")
    exec(f"""
def band(data, i, n):
    {bind}
    return {expr}

def forward(n, values, start):
    return band(values, start, n)

def run(data, starts, width):
    result = 5
    for i in starts:
        result -= forward(width, data, i)
    return result
""", ns)
    run = ns["run"]
    plain = type(run)(run.__code__.replace(), ns)
    stats = attach(run)
    data, starts = list(range(1300)), list(range(1100))
    for _ in range(6):
        assert run(data, starts, 80) == plain(data, starts, 80)
    before = stats.reused_helper_calls, stats.view_reads
    data[500] -= 1234
    data[503] += 70
    assert run(data, starts, 80) == plain(data, starts, 80)
    assert stats.dependency_recomputed == 83
    assert stats.reused_helper_calls - before[0] == len(starts) - 83
    assert stats.view_reads - before[1] == 2 * 2 * 80
    checked = stats.repair_windows
    data[33] += 7
    data[500] += 2
    data[503] -= 1
    assert run(data, starts, 80) == plain(data, starts, 80)
    assert stats.repair_windows - checked == 34 + 83


@pytest.mark.parametrize("order", ["up", "down", "shuffle"])
def test_window_index_matches_clipping_and_stride(attach, order):
    def run(data, starts, width, step):
        result = 7
        for i in starts:
            result += sum(data[i:i+width:step])
        return result

    plain = type(run)(run.__code__.replace(), run.__globals__)
    stats = attach(run)
    rng = random.Random(112)
    data = list(range(1700))
    starts = [i for i in range(0, 1800, 3) for _ in range(2)]
    if order == "down":
        starts.reverse()
    elif order == "shuffle":
        rng.shuffle(starts)
    for width, step in [(87, 3), (-37, -2), (110, 1), (3, 1000000)]:
        for t in range(95):
            if t == 70:
                starts[3] = -17
            for _ in range(rng.randint(1, 5)):
                data[rng.randrange(len(data))] += rng.randrange(-30, 50)
            assert run(data, starts, width, step) == plain(data, starts, width, step)
    assert stats.dependency_repairs > 120
    assert stats.repair_windows > 0


@pytest.mark.parametrize("helper", [False, True])
@pytest.mark.parametrize("consumer", ["sum(part)", "max(part) - min(part)", "any(part) + all(part)"])
def test_unordered_repairs_across_call_boundaries(attach, helper, consumer):
    ns = {}
    expr = "band(i, values)" if helper else consumer.replace("part", "values[i:i-31:-3]")
    exec(f"""
def band(i, values):
    part = values[i:i-31:-3]
    return {consumer}

def total(values, starts):
    acc = 5
    for i in starts:
        acc -= {expr}
    return acc
""", ns)
    total = ns["total"]
    plain = type(total)(total.__code__.replace(), ns)
    stats = attach(total)
    rng = random.Random(3602)
    starts = list(range(100, 3900, 2)) + [931, 931, 934, 1000, 1000]
    rng.shuffle(starts)
    data = [rng.randrange(2) for _ in range(4000)]
    for _ in range(6):
        assert total(data, starts) == plain(data, starts)
    for t in range(12):
        data[930] ^= 1
        assert total(data, starts) == plain(data, starts)
        if t < 2:
            assert stats.indexed_windows == 0
    assert stats.indexed_windows == len(starts)
    for edits in ((920, 924, 931, 1000), (2, 3999), (931, 935, 2800)):
        checked, terms = stats.repair_windows, stats.dependency_recomputed
        for pos in edits:
            data[pos] ^= 1
        assert total(data, starts) == plain(data, starts)
        assert stats.repair_windows - checked == sum(
            any(i - 30 <= pos <= i for pos in edits) for i in starts)
        assert stats.dependency_recomputed - terms == sum(
            any(pos in range(i, i - 31, -3) for pos in edits) for i in starts)
    # An index change must discard the plan even if the data also changed.
    starts[15] = 931
    data[931] += 100
    assert total(data, starts) == plain(data, starts)
    assert bool(stats.folded_calls) == helper


def test_unordered_ragged_windows_and_dense_churn(attach):
    def total(data, starts, limit, step):
        result = 7
        for i in starts:
            result += sum(data[i:limit:step])
        return result

    plain = type(total)(total.__code__.replace(), total.__globals__)
    stats = attach(total)
    data = list(range(2100))
    starts = list(range(2000)) + [0, 0, 2300, 2301]
    random.Random(834).shuffle(starts)
    for _ in range(6):
        assert total(data, starts, 2000, 7) == plain(data, starts, 2000, 7)
    for _ in range(10):
        data[10] -= 1
        assert total(data, starts, 2000, 7) == plain(data, starts, 2000, 7)
    assert stats.indexed_windows == 2002
    # The final selected position cycles with the start modulo the stride.
    # A binary search on raw upper endpoints would silently miss contributions.
    for edits in ((1999,), (1994, 1997), (15, 19, 85, 1999), (2050,)):
        checked = stats.repair_windows
        for pos in edits:
            data[pos] += 73
        assert total(data, starts, 2000, 7) == plain(data, starts, 2000, 7)
        assert stats.repair_windows - checked == sum(
            any(window[0] <= pos <= window[-1] for pos in edits)
            for i in starts if (window := range(i, 2000, 7)))
    for _ in range(4):
        data[0:90] = [data[0] + 1] * 90
        assert total(data, starts, 2000, 7) == plain(data, starts, 2000, 7)
    assert stats.indexed_windows == 2002


def test_unordered_broad_edits_skip_index(attach):
    def total(values, starts):
        score = 0
        for i in starts:
            score += sum(values[i:i+600])
        return score

    data, starts = list(range(1600)), list(range(500))
    random.Random(9).shuffle(starts)
    stats = attach(total)
    for _ in range(24):
        data[550] += 3
        assert total(data, starts) == sum(sum(data[i:i+600]) for i in starts)
    assert stats.dependency_repairs > 10
    assert stats.indexed_windows == 0


@pytest.mark.parametrize("tail", range(16))
def test_delta_scan_covers_every_lane_and_tail(attach, tail):
    def weighted(a, b):
        total = 0
        for x, y in zip(a, b):
            total += x * y
        return total

    a = list(range(1024 + tail))
    b = a[::-1]
    stats = attach(weighted)
    for _ in range(6):
        assert weighted(a, b) == sum(x * y for x, y in zip(a, b))
    # Touch every lane in one batch, both sides of a block boundary,
    # the last full group and all remaining positions in separate calls.
    for positions in (range(16), range(119, 151), range(1008, len(a))):
        before = stats.dependency_changed_slots, stats.dependency_recomputed
        scans = stats.dependency_vector_slots
        for j in positions:
            a[j] -= 31
            b[j] += 12
        assert weighted(a, b) == sum(x * y for x, y in zip(a, b))
        assert stats.dependency_changed_slots - before[0] == 2 * len(positions)
        assert stats.dependency_recomputed - before[1] == len(positions)
        if scans:
            assert stats.dependency_vector_slots - scans == 2 * 1024
    # A 33rd change must discard both pending streams.
    a[-1] -= 1
    b[:33] = [-99] * 33
    assert weighted(a, b) == sum(x * y for x, y in zip(a, b))
    assert stats.dependency_repairs == 3


def test_shared_window_values_cannot_bypass_exact_bounds(attach):
    def total(values, starts):
        result = 0
        for i in starts:
            result += sum(values[i:i+19])
        return result

    data = list(range(2033))
    plain = type(total)(total.__code__.replace(), total.__globals__)
    owner = attach(total)
    for _ in range(8):
        assert total(data, data) == plain(data, data)
    assert owner.dependency_shared_slots >= len(data)
    data[125] = -11
    assert total(data, data) == plain(data, data)
    assert owner.dependency_repairs == 0
    assert owner.dependency_invalidations == 1


def test_row_sharing_survives_eviction_and_effectful_helper(attach):
    def apply(rows, fn):
        result = 0
        for row in rows:
            result += fn(row)
        return result

    def add(row):
        return sum(row[1:])

    sources = [list(range(i, i + 531)) for i in range(12)]
    rows = [sources[0], *sources, sources[0], sources[-1], sources[-1]]
    owner = attach(apply)
    for _ in range(8):
        assert apply(rows, add) == sum(map(add, rows))
    assert owner.dependency_shared_slots > 0
    for i, row in enumerate(sources):
        row[-1] -= i + 1
    assert apply(rows, add) == sum(map(add, rows))
    assert owner.dependency_changed_slots == len(rows)
    observed = []

    def change(row):
        observed.append(row[-1])
        row[-1] += 7
        return row[-1]

    before = owner.dependency_shared_slots
    result = apply(rows, change)
    assert result == sum(observed) + 7 * len(rows)
    assert len(observed) == len(rows) and observed[1] == observed[0] + 7
    assert owner.dependency_shared_slots == before
    assert apply(rows, add) == sum(map(add, rows))


def test_exact_dependency_scan_never_repairs_changed_indices(attach):
    def total(values, starts):
        result = 0
        for i in starts:
            result += sum(values[i:i+19])
        return result

    data, starts = list(range(2050)), list(range(2019))
    plain = type(total)(total.__code__.replace(), total.__globals__)
    owner = attach(total)
    for _ in range(6):
        assert total(data, starts) == plain(data, starts)
    for slot in (0, 15, 16, 2015, 2018):
        for _ in range(8):
            assert total(data, starts) == plain(data, starts)
        before = owner.dependency_vector_slots
        starts[slot] += 1
        assert total(data, starts) == plain(data, starts)
        assert owner.dependency_repairs == 0
        if before:
            assert owner.dependency_vector_slots - before == 2048 + min(2016, 16 * (slot // 16 + 1))


def test_sorted_bounds_never_reorder_visible_calls(attach):
    def fold(values, starts, op):
        result = 7
        for i in starts:
            result -= op(values, i)
        return result

    def left(values, i):
        return sum(values[i-9:i])

    def right(values, i):
        return sum(values[i:i+4])

    data = list(range(1530))
    starts = list(range(11, 1411))
    random.Random(1129).shuffle(starts)
    original = starts.copy()
    stats = attach(fold)
    for builds, fn in enumerate((left, right), start=1):
        for _ in range(15):
            data[810] -= 5
            assert fold(data, starts, fn) == 7 - sum(fn(data, i) for i in original)
        assert stats.indexed_windows == builds * len(starts)
        assert starts == original
        seen = []

        def observe(values, i):
            seen.append(i)
            if len(seen) == 27:
                raise RuntimeError("stop")
            return fn(values, i)

        hits = stats.whole_hits
        with pytest.raises(RuntimeError, match="stop"):
            fold(data, starts, observe)
        assert seen == original[:27]
        assert stats.whole_hits == hits


def test_named_helper_aliases_dense_edits_and_fallback(attach):
    def run(op, rows):
        total = 0
        for row in rows:
            total += op(row)
        return total

    def spread(row):
        part = row[::-2]
        return max(part) - min(part)

    rows = [list(range(i, i + 96)) for i in range(80)]
    rows[14] = rows[6]
    stats = attach(run)
    for _ in range(6):
        assert run(spread, rows) == sum(map(spread, rows))
    rows[6][5] += 500
    assert run(spread, rows) == sum(map(spread, rows))
    assert stats.dependency_recomputed == 2
    before = stats.reused_helper_calls
    rows[6][:] = [19] * 96
    assert run(spread, rows) == sum(map(spread, rows))
    assert stats.reused_helper_calls == before
    assert stats.whole_hits == 8

    events = []

    class Row(list):
        def __getitem__(self, key):
            events.append(key)
            return super().__getitem__(key)

    rows[30] = Row(rows[30])
    rows[32] = []
    with pytest.raises(ValueError, match="max"):
        run(spread, rows)
    assert events == [slice(None, None, -2)]
    assert stats.whole_hits == 8

    def escaping(row):
        part = row[1:]
        events.append(part)
        return sum(part)

    def keyword(row, *, required):
        return sum(row)

    assert run(escaping, rows[:1]) == sum(rows[0][1:])
    assert events[-1] == rows[0][1:] and events[-1] is not rows[0]
    with pytest.raises(TypeError, match="required"):
        run(keyword, rows[:1])
    assert stats.whole_hits == 8

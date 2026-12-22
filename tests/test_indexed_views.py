"""Slice views must preserve Python's signed positions, effects and suspension."""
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
        h = adapter.install_indexed_reduction(fn) or adapter.install_indexed_gather(fn)
        assert h is not None
        handles.append(h)
        return h.owner

    yield install
    for h in handles:
        h.close()


def project(pool, orders, start, stop, step):
    for order in orders:
        yield tuple(pool[i] for i in order[start:stop:step])


def weighted(rows, keys, start, stop, step):
    for row in rows:
        yield sum(row[i] * i for i in keys[start:stop:step])


def distinct(rows, keys, start, stop, step):
    for row in rows:
        yield len(set(row[i] + i for i in keys[start:stop:step]))


def collect(rows, keys, start, stop, step):
    for row in rows:
        yield tuple([row[i] for i in keys[start:stop:step]])


@pytest.mark.parametrize("fn", [project, weighted, distinct, collect])
def test_random_slices_match_python(attach, fn):
    rng = random.Random(1317)
    bounds = (None, -900, -8, -1, 0, 1, 4, 10, 900, 2**75, -2**90)
    cases = []
    for _ in range(700):
        size = rng.choice([0, 1, 9, 32, 128, 129, 256, 257, 800])
        keys = range(-(size // 2), (size + 1) // 2)
        if rng.randrange(3):
            keys = list(keys)
            rng.shuffle(keys)
            if keys and not rng.randrange(3):
                keys[-1] = rng.choice([1000, None, 2**70, True])
            if rng.randrange(2):
                keys = tuple(keys)
        step = rng.choice([None, -7, -2, -1, 0, 1, 3, 2**66])
        cases.append((keys, rng.choice(bounds), rng.choice(bounds), step))

    def outcome(keys, start, stop, step):
        # A valid first row lets later failures exercise the real backedge.
        row = tuple(range(-64, 64))
        if fn is project:
            it = fn(row, [[], keys, keys], start, stop, step)
        else:
            it = fn([tuple(range(1100)), row, row], keys, start, stop, step)
        result = []
        try:
            result.extend(it)
        except (TypeError, ValueError, IndexError) as exc:
            return result, type(exc), str(exc)
        return result

    expected = [outcome(*case) for case in cases]
    owner = attach(fn)
    assert [outcome(*case) for case in cases] == expected
    assert owner.slice_views > 100


@pytest.mark.parametrize("kind", [list, tuple, range])
def test_negative_positions_and_empty_views(attach, kind):
    pool = [object() for _ in range(12)]
    keys = range(-7, 5)
    if kind is not range:
        keys = kind(keys)
    owner = attach(project)
    for args in [(None, None, -1), (None, -1, -1), (4, -300, -3), (20, 20, 2)]:
        expected = [pool[i] for i in keys[slice(*args)]]
        for got in project(pool, (keys, keys, keys), *args):
            assert type(got) is tuple and len(got) == len(expected)
            assert all(x is y for x, y in zip(got, expected))
    assert owner.projections == owner.slice_views == 8


def test_indices_and_bounds_do_not_replay_user_code(attach):
    events = []

    class Bound:
        def __index__(self):
            events.append("bound")
            return 1

    class Keys(list):
        def __getitem__(self, ix):
            events.append(ix)
            return [0, -1]

    class Key:
        def __index__(self):
            events.append("key")
            return 0

    owner = attach(project)
    assert list(project([2, 7], [[0, 1]] * 3, Bound(), None, None)) == [(7,)] * 3
    assert list(project([2, 7], [[], Keys(), [Key()]], None, None, None)) == [(), (2, 7), (2,)]
    assert events == ["bound"] * 3 + [slice(None, None, None), "key"]
    assert owner.slice_views == 0


def test_cursor_and_bounds_are_read_again_after_suspension(attach):
    owner = attach(project)
    keys = [1, 2, 0]
    orders = iter([keys] * 4)
    it = project(["a", "b", "c"], orders, None, 2, None)
    assert next(it) == ("b", "c")
    keys[0] = 0
    assert next(it) == ("a", "c")
    assert owner.projections == 1
    keys[1] = 3
    with pytest.raises(IndexError):
        next(it)
    assert list(orders) == [keys]
    assert owner.projections == 1


def test_local_observer_and_builtin_replacement(attach, monkeypatch):
    owner = attach(project)
    child = next(c for c in project.__code__.co_consts if isinstance(c, type(project.__code__)))
    mon = sys.monitoring
    tool = next(i for i in range(6) if mon.get_tool(i) is None)
    seen = []
    mon.use_tool_id(tool, "projection")
    try:
        mon.register_callback(tool, mon.events.PY_YIELD, lambda code, offset, value: seen.append(value))
        mon.set_local_events(tool, child, mon.events.PY_YIELD)
        assert list(project([8, 9], [[1, 0]]*3, None, None, None)) == [(9, 8)]*3
        assert seen == [9, 8]*3
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)
    it = project([8, 9], [[0, 1]] * 2, None, None, None)
    assert next(it) == (8, 9)
    monkeypatch.setitem(project.__globals__, "tuple", lambda g: next(g))
    assert next(it) == 8
    assert owner.projections == 0


def swap_and_select(pool, order, counts, width):
    while width:
        for i in reversed(range(width)):
            counts[i] -= 1
            if counts[i] == 0:
                counts[i] = 2
            else:
                j = counts[i]
                order[i], order[-j] = order[-j], order[i]
                yield tuple(pool[k] for k in order[:width])
                break
        else:
            return


def test_resume_at_tuple_after_committed_swap(attach):
    owner = attach(swap_and_select)
    order = [0, 1, 2]
    counts = [2, 2, 2]
    it = swap_and_select([8, 9, 10], order, counts, 3)
    assert next(it) == (8, 9, 10)
    assert next(it) == (8, 10, 9)
    assert owner.projections == 1
    order[0] = 22
    # The next step swaps two different slots, then hits a bad pool key.
    counts[-1] = 3
    with pytest.raises(IndexError):
        next(it)
    assert counts == [2, 1, 2]
    assert order == [22, 1, 2]
    assert owner.projections == 1


def test_resume_on_invalid_swap(attach):
    owner = attach(swap_and_select)
    order = [0, 1, 2]
    counts = [2, 2, 2]
    it = swap_and_select([8, 9, 10], order, counts, 3)
    next(it)
    counts[-1] = 8
    with pytest.raises(IndexError):
        next(it)
    assert order == [0, 1, 2] and counts == [2, 2, 7]
    assert owner.projections == 0 and owner.scan_steps == 1


def test_view_audit_verifies_work_and_output(attach):
    from collections import Counter
    from tools.kernel_lab.coverage_audit import view_variants
    from tools.kernel_lab.bench_native_coverage import native_counts

    results = {}
    for name, source in view_variants():
        root = compile(source.replace("* 1100", "* 2").replace("* 580", "* 2"), name, "exec")
        out = []
        views, projections = Counter(), Counter()
        hits, regions, _ = native_counts(root, lambda: exec(root, {"print": out.append}),
                                         views=views, projections=projections)
        assert sum(hits.values()) == 1 and not sum(regions.values()), name
        assert len(out) == 1
        results[name] = out[0]
        reduction = name in ("view_weighted", "view_distinct", "view_list")
        assert sum(views.values()) == (0 if name == "view_direct" else 256), name
        assert sum(projections.values()) == (0 if reduction else 256), name
    assert len({results["view_" + style] for style in
                ("direct", "prefix", "middle", "reverse", "strided")}) == 1
    assert results["view_weighted"] == results["view_list"]


def test_last_reference_to_previous_order_can_mutate_pool(attach):
    pool = [5]

    class Previous(list):
        def __del__(self):
            pool[0] = 17

    owner = attach(project)
    orders = [Previous([0]), [0], [0]]
    it = project(pool, orders, None, None, None)
    assert next(it) == (5,)
    orders[0] = None
    assert pool == [5]
    assert next(it) == (17,)
    assert owner.projections == 0
    assert next(it) == (17,)
    assert owner.projections == 1

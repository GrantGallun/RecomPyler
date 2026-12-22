"""Differential checks for tuple materialization on real CPython frames."""
from collections import Counter
import ctypes
import random
import sys

import pytest


@pytest.fixture
def install():
    if not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"):
        pytest.skip("requires the patched interpreter")
    from _recompyler_adapter import adapter
    handles = []

    def attach(fn):
        h = adapter.install_indexed_gather(fn)
        if h is not None:
            handles.append(h)
        return h

    yield attach
    for h in handles:
        h.close()


def project(pool, order):
    return tuple(pool[i] for i in order)


@pytest.mark.parametrize("kind", [list, tuple, range])
def test_gather_preserves_identity_across_chunk_boundaries(install, kind):
    # Keep the intermediate store so this exercises the LIST_APPEND path.
    def project(pool, order):
        result = tuple(pool[i] for i in order)
        return result

    sizes = (0, 1, 2, 3, 4, 8, 255, 256, 257, 258, 259, 260, 514, 1025, 8192)
    pool = [object() for _ in range(max(sizes))]
    orders = [range(-1, -n-1, -1) for n in sizes]
    if kind != range:
        orders = [kind(order) for order in orders]
    expected = [project(pool, order) for order in orders]
    h = install(project)
    for order, want in zip(orders, expected):
        got = project(pool, order)
        assert type(got) is tuple and len(got) == len(want)
        assert all(a is b for a, b in zip(got, want))
    assert h.owner.hits == sum(n // 257 + (n % 257 >= 3) for n in sizes)
    assert sum(n for _, n in h.owner.fused_generators) == sum(
        n // 257 * 256 + (n % 257 - 1 if n % 257 >= 3 else 0) for n in sizes)


@pytest.mark.parametrize("kind", [list, tuple, range])
def test_direct_projection_and_chunk_fallback(install, kind):
    pool = [object() for _ in range(600)]
    h = install(project)
    for n in (0, 1, 2, 8, 256, 257, 514):
        order = range(-1, -n-1, -1)
        if kind != range:
            order = kind(order)
        assert project(pool, order) == tuple(pool[i] for i in order)
    assert h.owner.whole_hits == h.owner.projections == 5
    assert h.owner.hits == 8
    assert sum(n for _, n in h.owner.fused_generators) == 267 + 5 + 3 * 256


def test_direct_slice_guards_and_rebinding(install):
    def select(pool, order, start, stop, step):
        return tuple(pool[i] for i in order[start:stop:step])

    pool = [object(), object(), object()]
    keys = [0, 1, -1, 1, 2]
    h = install(select)
    for seq in (keys, tuple(keys), range(3)):
        for bounds in [(None, None, -1), (1, 4, 2), (3, 1, 1)]:
            assert select(pool, seq, *bounds) == tuple(pool[i] for i in seq[slice(*bounds)])
    assert h.owner.whole_hits == h.owner.slice_views == 9
    keys[1] = 50
    with pytest.raises(IndexError):
        select(pool, keys, 0, 2, 1)
    with pytest.raises(ValueError):
        select(pool, keys, None, None, 0)
    assert h.owner.whole_hits == 9


def test_direct_projection_preserves_outer_work(install):
    calls = []

    def wrapped(pool, order):
        calls.append(order)
        return tuple(pool[i] for i in order)

    h = install(wrapped)
    assert wrapped([1], [0, 0, 0]) == (1, 1, 1)
    assert calls == [[0, 0, 0]]
    assert h.owner.whole_hits == 0 and h.owner.hits == 1


def test_session_separates_direct_projections_from_tail_batches(install):
    from tools.kernel_lab.bench_native_coverage import native_counts
    root = compile("""
def select(pool, order):
    return tuple(pool[i] for i in order)

answers = [select((0, 1), [1] * n) for n in (0, 1, 2, 8, 257)]
""", "direct_projection.py", "exec")
    ns, fused = {}, Counter()
    hits, regions, _ = native_counts(root, lambda: exec(root, ns), fused=fused)
    assert ns["answers"] == [(1,) * n for n in (0, 1, 2, 8, 257)]
    key = id(ns["select"].__code__)
    assert hits[key] == 4 and regions[key] == 1
    assert sum(fused.values()) == 4 + 1 + 2 + 8 + 256


def test_custom_indices_and_iterables_are_not_replayed(install):
    events = []

    class Key:
        def __index__(self):
            events.append("index")
            return 1

    class Pool(list):
        def __getitem__(self, i):
            events.append(i)
            return 5

    def orders():
        yield 0
        yield 1
        raise RuntimeError("producer failed")

    h = install(project)
    assert project((11, 22), [0, 1, Key(), 0]) == (11, 22, 22, 11)
    assert project(Pool([1]), [0, 1, 2, 3]) == (5,) * 4
    assert events == ["index", 0, 1, 2, 3]
    with pytest.raises(RuntimeError, match="producer failed"):
        project([1, 2], orders())
    with pytest.raises(IndexError):
        project([1, 2], [0] * 615 + [5])
    assert h.owner.hits == 2


def test_late_builtin_shadow_and_iterator_alias(install):
    ns = {}
    exec("def select(row, ix):\n    return tuple(row[i] for i in ix)", ns)
    h = install(ns["select"])
    assert ns["select"]((3, 4), [0, 1, 0]) == (3, 4, 3)
    alias = iter([0, 1, 0, 0])
    assert ns["select"]((3, 4), alias) == (3, 4, 3, 3)
    assert list(alias) == []
    ns["tuple"] = lambda g: next(g)
    assert ns["select"]((3, 4), [0, 1, 20]) == 3
    assert h.owner.hits == 1


def test_local_generator_observer_gets_all_yields(install):
    h = install(project)
    child = next(c for c in project.__code__.co_consts if isinstance(c, type(project.__code__)))
    mon = sys.monitoring
    tool = next(i for i in range(6) if mon.get_tool(i) is None)
    mon.use_tool_id(tool, "observe gather")
    seen = []
    try:
        mon.register_callback(tool, mon.events.PY_YIELD, lambda c, off, v: seen.append(v))
        mon.set_local_events(tool, child, mon.events.PY_YIELD)
        assert project("abcd", range(4)) == tuple("abcd")
        assert project([4, 5, 6, 7], range(4)) == (4, 5, 6, 7)
        assert seen == list("abcd") + [4, 5, 6, 7]
        assert h.owner.hits == 0
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)


def test_random_orders_match_python(install):
    randomizer = random.Random(2241)
    pool = tuple(object() for _ in range(256))

    def outcome(order):
        try:
            return project(pool, order)
        except (TypeError, IndexError) as exc:
            return type(exc), str(exc)

    orders = []
    for _ in range(1000):
        order = [randomizer.randrange(-256, 256) for _ in range(randomizer.randrange(650))]
        if order and randomizer.randrange(3) == 0:
            order[randomizer.randrange(len(order))] = randomizer.choice([2**100, -257, True, None, 1.0])
        orders.append(order)
    expected = [outcome(order) for order in orders]
    h = install(project)
    assert [outcome(order) for order in orders] == expected
    assert h.owner.hits > 500


def test_producer_and_consumer_have_separate_counters(install):
    from tools.kernel_lab.bench_native_coverage import native_counts
    root = compile("""
def emit(pool):
    for indices in [[0, 1, 2], [2, 1, 0], [1, 0, 2]]:
        yield tuple(pool[i] for i in indices)

def consume(n):
    ix = range(n)
    for row in emit((1, 2, 3)):
        yield sum(row[i] for i in ix)
answers = list(consume(3))
""", "paired.py", "exec")
    ns, fused = {}, Counter()
    hits, regions, _ = native_counts(root, lambda: exec(root, ns), fused=fused)
    assert ns["answers"] == [6, 6, 6]
    assert not hits
    assert regions[id(ns["emit"].__code__)] == 3
    assert regions[id(ns["consume"].__code__)] == 2
    # First tuple absorbs two resumes, then two complete projections
    # avoid four entries each. The two native sums still avoid eight.
    assert sorted(fused.values()) == [8, 10]


def test_declines_expression_with_extra_work(install):
    def f(pool, ix):
        return tuple(pool[i] + i for i in ix)

    def filtered(pool, ix):
        return tuple(pool[i] for i in ix if i > 0)

    assert install(f) is None
    assert install(filtered) is None


@pytest.mark.parametrize("expr", ["hash(t)", "t[-2]", "t[1] - t[-1]", "t[0] + t[1]"])
def test_projection_fold_checks_all_keys_and_shadowing(install, expr):
    ns = {}
    exec(f'''def run(pool, orders):
    total = 7
    for order in orders:
        t = tuple(pool[i] for i in order)
        total -= {expr}
    return total''', ns)
    run = ns["run"]
    data = [-1, 0, 257, 10000, -432, 5]
    rng = random.Random(1941)
    keys = [[rng.randrange(-6, 6) for _ in range(5)] for _ in range(512)]
    expected = run(data, keys)
    handle = install(run)
    assert run(data, keys) == expected and handle.owner.whole_hits == 1
    with pytest.raises(IndexError):
        run(data, [*keys, [0, 1, 60, -1]])
    assert handle.owner.whole_hits == 1
    if expr == "hash(t)":
        events = []
        ns["hash"] = lambda t: events.append(t) or 7
        assert run(data, keys) == 7 - 7 * len(keys)
        assert len(events) == len(keys) and handle.owner.whole_hits == 1


def test_projection_subtracts_min_signed_hash(install):
    # Invert the final tuple hash rotation and multiply to hit INT64_MIN.
    pool = (21, 813337572472182083)
    assert hash(pool) == -(1 << 63)

    def run(pool, orders):
        total = 7
        for order in orders:
            t = tuple(pool[i] for i in order)
            total -= hash(t)
        return total

    h = install(run)
    for count in (1, 2, 3):
        assert run(pool, [[0, 1]] * count) == 7 + count * (1 << 63)
    assert h.owner.whole_hits == 3


def test_projection_never_replays_custom_hash(install):
    def run(pool, orders):
        total = 0
        for order in orders:
            t = tuple(pool[i] for i in order)
            total += hash(t)
        return total
    calls = []
    class Key:
        def __hash__(self):
            calls.append(1)
            return 17
    h = install(run)
    assert run([1, Key()], [[0], [1]]) == hash((1,)) + hash((17,))
    assert calls == [1] and not h.owner.whole_hits

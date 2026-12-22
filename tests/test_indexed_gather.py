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

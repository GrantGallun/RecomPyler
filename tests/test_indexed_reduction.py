"""Native regions inside ordinary functions and suspended generators."""
import ctypes
import sys

import pytest


@pytest.fixture
def install():
    if not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"):
        pytest.skip("requires the native frame fork")
    from _recompyler_adapter import adapter

    handles = []

    def attach(fn):
        h = adapter.install_indexed_reduction(fn)
        if h is not None:
            handles.append(h)
        return h

    yield attach
    for h in handles:
        h.close()


def counts(rows, indices):
    for row in rows:
        yield len(set(row[i] + i for i in indices))


def sums(rows, indices):
    out = []
    for row in rows:
        value = sum(row[i] * i for i in indices)
        out.append(value)
    return out


def matches(rows, indices, count):
    for row in rows:
        if count == len(set(row[i] - i for i in indices)):
            yield row


@pytest.mark.parametrize("expr", ["row[i]", "row[i]+i", "row[i]-i", "row[i]*i",
                                  "row[i]^i", "row[i]&i", "row[i]|i"])
@pytest.mark.parametrize("reduction", ["sum({})", "len(set({}))"])
def test_indexed_reductions(install, expr, reduction):
    expression = reduction.format(expr + " for i in positions")
    ns = {}
    exec(f"def f(rows, positions):\n    for row in rows:\n        yield {expression}", ns)
    fn = ns["f"]
    inputs = [range(0), range(9), range(8, -1, -2), range(-9, 0), range(128)]
    rows = [tuple(range(128)), [257 * i for i in range(128)], [9] * 128, [-81] * 128]
    inputs += [kind(order) for kind in (list, tuple) for order in [*inputs, [5, -1, 0, 5, -8]]]
    expected = [list(fn(rows, pos)) for pos in inputs]
    h = install(fn)
    assert [list(fn(rows, pos)) for pos in inputs] == expected
    assert h.owner.hits == len(inputs) * (len(rows) - 1)


def test_suspended_producer_is_never_replayed(install):
    events = []

    def source():
        try:
            for row in [(0, 1), (3, 3), (1.25, 2.5), (0, 1), (1, 2, 3), (1,)]:
                events.append(row)
                yield row
        finally:
            events.append("done")

    h = install(counts)
    stream = counts(source(), range(2))
    assert not events
    assert next(stream) == 2 and len(events) == 1
    assert stream.send("ignored") == 2 and len(events) == 2
    assert next(stream) == 2 and len(events) == 3
    assert next(stream) == 2 and len(events) == 4
    assert next(stream) == 2 and len(events) == 5
    with pytest.raises(IndexError):
        next(stream)
    assert len(events) == 7 and events[-1] == "done"
    assert h.owner.hits == 2


def test_generator_throw_close_and_errors(install):
    h = install(counts)
    for action in ("throw", "close"):
        rows = iter([(0, 0)] * 3)
        gen = counts(rows, range(2))
        assert next(gen) == next(gen) == 2
        if action == "throw":
            with pytest.raises(RuntimeError, match="stop"):
                gen.throw(RuntimeError("stop"))
        else:
            gen.close()
        assert len(list(rows)) == 1

    def broken():
        yield (0, 0)
        yield (1, 1)
        raise ValueError("source failed")

    with pytest.raises(ValueError, match="source failed"):
        list(counts(broken(), range(2)))
    assert h.owner.hits == h.owner.native_yields == 3
    assert not h.owner.whole_hits


def test_unsupported_rows_and_observers_fall_back(install):
    class Custom(list):
        def __getitem__(self, i):
            return 42

    rows = [[1, 2], Custom([0, 0]), [1, 2**100], [1, 1.5], [1, True], [1, 2]]
    expected = sums(rows, range(2))
    h = install(sums)
    assert sums(rows, range(2)) == expected
    assert sums([[1, 2]] * 4, [False, True]) == [2] * 4
    assert sums([[1] * 129] * 3, range(129)) == [sum(range(129))] * 3
    previous = sys.getprofile()
    try:
        sys.setprofile(lambda *args: None)
        assert sums([[1, 2]] * 4, range(2)) == [2] * 4
    finally:
        sys.setprofile(previous)
    assert h.owner.hits == 0
    assert sums([[1, 2]] * 4, [0, 1]) == [2] * 4
    assert h.owner.hits == 3


def test_recheck_builtins_after_advancing(install):
    ns = {}
    exec("def f(rows, ix):\n    for row in rows:\n        yield len(set(row[i] for i in ix))", ns)
    h = install(ns["f"])

    def source():
        yield (1, 2)
        yield (1, 2)
        ns["set"] = lambda it: []
        yield (1, 2)
        del ns["set"]
        yield (1, 2)  # shadow still existed on entry to this backedge
        yield (1, 2)

    assert list(ns["f"](source(), range(2))) == [2, 2, 0, 2, 2]
    assert h.owner.hits == 2


def test_identity_and_resume_on_filter(install):
    rows = [(1, 2), (0, 0), (3, 5), (3, 4)]
    expected = list(matches(rows, range(2), 2))
    h = install(matches)
    out = list(matches(rows, range(2), 2))
    assert out == expected and all(a is b for a, b in zip(out, expected))
    assert h.owner.hits == 3


def test_decline_partial_expression_or_side_effect(install):
    def filtered(rows, ix):
        for row in rows:
            yield sum(row[i] for i in ix if i)

    def effect(rows, ix):
        for row in rows:
            yield sum(abs(row[i]) for i in ix)

    assert install(filtered) is None
    assert install(effect) is None


def test_local_generator_monitoring_blocks_reduction(install):
    h = install(counts)
    mon = sys.monitoring
    child = next(c for c in counts.__code__.co_consts if isinstance(c, type(counts.__code__)))
    tool = next(i for i in range(6) if mon.get_tool(i) is None)
    seen = []
    mon.use_tool_id(tool, "test indexed generator events")
    try:
        mon.register_callback(tool, mon.events.PY_YIELD, lambda code, off, value: seen.append(value))
        mon.set_local_events(tool, child, mon.events.PY_YIELD)
        assert list(counts([(0, 0)] * 5, range(2))) == [2] * 5
        assert seen == [0, 1] * 5
        assert h.owner.hits == 0
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)


def test_source_failure_reaches_original_handler(install):
    def consume(rows, ix):
        try:
            for row in rows:
                yield sum(row[i] for i in ix)
        except LookupError:
            yield -1

    def source():
        yield (1, 2)
        yield (3, 4)
        raise LookupError

    handle = install(consume)
    assert list(consume(source(), range(2))) == [3, 7, -1]
    assert handle.owner.hits == 1


@pytest.mark.parametrize("iterable, whole, regions", [("rows", 1, 0), ("iter(rows)", 0, 4)])
def test_session_releases_region_and_counts_separately(install, iterable, whole, regions):
    from recompyler._session_native import start_session
    root = compile("""
def score(rows, positions):
    total = 0
    for row in rows:
        total += sum(row[i] * i for i in positions)
    return total
rows = [(1, 2, 3)] * 5
answer = score(INPUT, range(3))
""".replace("INPUT", iterable), "indexed.py", "exec")
    session = start_session(root)
    try:
        for _ in range(2):
            session.begin([])
            ns = {}
            exec(root, ns)
            session.end()
            assert ns["answer"] == 40
            assert session.hits == whole + regions
            assert session.region_hits == regions
            assert session.installed == 0 and session.regions == 1
    finally:
        session.close()


def test_fusion_accounting_excludes_interpreted_rows(install):
    from tools.kernel_lab.bench_native_coverage import native_counts
    from collections import Counter

    root = compile("""
def consume(rows, ix):
    for row in rows:
        yield sum(row[i] for i in ix)
results = list(consume([(1, 2), (3, 4), (5.0, 6.0), (7, 8), (9, 10)], range(2)))
""", "test_fusion.py", "exec")
    fused = Counter()
    ns = {}
    hits, regions, _ = native_counts(root, lambda: exec(root, ns), fused=fused)
    assert ns["results"] == [3, 7, 11., 15, 19]
    assert sum(regions.values()) == 2 and not hits
    child = next(c for c in ns["consume"].__code__.co_consts if isinstance(c, type(root)))
    assert fused == {id(child): 6}


def test_random_indexed_rows_against_python(install):
    import random

    rng = random.Random(1234)
    inputs = []
    for _ in range(1500):
        n = rng.choice((0, 1, 2, 7, 16, 24, 128, 129))
        row = tuple(rng.randrange(-2**29, 2**29) for _ in range(n))
        rows = [row, list(reversed(row)), list(row), row]
        if n and rng.randrange(3) == 0:
            rows[2][rng.randrange(n)] = rng.choice((False, 2**80, None, -1.25))
        mode = rng.randrange(5)
        positions = (range(n), range(n-1, -1, -1), range(-n, 0, 2),
                     range(n+1), range(-n-1, n))[mode]
        inputs.append((rows, positions))
        if n:
            keys = [rng.randrange(-n, n) for _ in range(rng.randrange(1, 131))]
            if rng.randrange(5) == 0:
                keys[-1] = rng.choice([2**80, -n-1, n, False, None, 1.5])
            inputs.append((rows, rng.choice((list, tuple))(keys)))

    def run(fn, rows, ix):
        try:
            return list(fn(rows, ix))
        except (TypeError, IndexError) as exc:
            return type(exc), str(exc)

    for fn in (sums, counts):
        expected = [run(fn, *args) for args in inputs]
        handle = install(fn)
        assert [run(fn, *args) for args in inputs] == expected
        assert handle.owner.hits > 100


def test_indices_can_change_during_producer_resume(install):
    order = [1]
    events = []

    class Key:
        def __index__(self):
            events.append("index")
            return 1

    def source():
        for indices in ([0], [-1, 0, -1], [0, Key()], [1, 1, 1]):
            order[:] = indices
            yield (5, 8)

    h = install(sums)
    # Use the plain lookup expression here for a key with no multiplication.
    def select(rows, ix):
        for row in rows:
            yield sum(row[i] for i in ix)

    handle = install(select)
    assert list(select(source(), order)) == [5, 21, 13, 24]
    assert events == ["index"]
    assert handle.owner.hits == 2

    class Positions(list):
        def __iter__(self):
            events.append("iter")
            return iter([-1, 0])

    assert sums([(1, 2)] * 3, Positions([0])) == [-2] * 3
    assert events == ["index", "iter", "iter", "iter"]
    assert h.owner.hits == 0


@pytest.mark.parametrize("consumer", ["sum", "distinct", "tuple"])
@pytest.mark.parametrize("kind", [range, list, tuple])
def test_inlined_comprehension_restores_locals_and_reports_regions(install, consumer, kind):
    expression = {"sum": "sum([row[i] * i for i in positions])",
                  "distinct": "len(set([row[i] + i for i in positions]))",
                  "tuple": "tuple([row[i] for i in positions])"}[consumer]
    ns = {}
    exec(f"""
def f(rows, positions, sentinel):
    i = sentinel
    for row in rows:
        answer = {expression}
        yield row, answer, i
""", ns)
    select = ns["f"]
    order = range(7, -9, -1)
    positions = order if kind is range else kind(order)
    sentinel = object()
    rows = [list(range(8)), tuple(range(2, 10)), [2] * 8, [-5] * 8]
    expected = list(select(rows, positions, sentinel))
    h = install(select)
    got = list(select(rows, positions, sentinel))
    assert got == expected
    assert all(row is original and i is sentinel for (row, _, i), original in zip(got, rows))
    assert h.owner.hits == 3
    assert h.owner.fused_generator is None


def test_inlined_comprehension_declines_mutation_shadow_and_errors(install):
    ns = {}
    exec("""
def f(rows, ix):
    i = 99
    for row in rows:
        yield tuple([row[i] for i in ix]), i
""", ns)
    h = install(ns["f"])

    def rows():
        yield [1, 2]
        yield [3, 4]
        ns["tuple"] = lambda seq: seq
        yield [5, 6]
        del ns["tuple"]
        yield [7, 8]
        yield [0]

    gen = ns["f"](rows(), [1, 0])
    assert [next(gen) for _ in range(4)] == [((2, 1), 99), ((4, 3), 99), ([6, 5], 99), ((8, 7), 99)]
    with pytest.raises(IndexError):
        next(gen)
    assert h.owner.hits == 1


def test_inlined_comprehension_declines_unproven_local_use(install):
    def filtered(rows, ix):
        for row in rows:
            yield sum([row[i] for i in ix if i])

    def same(rows):
        for row in rows:
            yield sum([row[i] for i in row])

    def custom(rows, ix, fn):
        for row in rows:
            yield sum([fn(row[i]) for i in ix])

    assert install(filtered) is None
    assert install(same) is None
    assert install(custom) is None


def test_inlined_random_orders_and_exception_cleanup(install):
    import random
    rng = random.Random(71)

    def select(rows, positions, i):
        try:
            for row in rows:
                answer = tuple([row[i] for i in positions])
                yield answer, i
        except (IndexError, TypeError) as exc:
            yield (type(exc), str(exc)), i

    def total(rows, positions, i):
        for row in rows:
            answer = sum([row[i] ^ i for i in positions])
            yield answer, i

    def unique(rows, positions, i):
        for row in rows:
            answer = len(set([row[i] - i for i in positions]))
            yield answer, i

    cases = []
    for _ in range(600):
        width = rng.choice([1, 3, 8, 32, 128, 129])
        data = [rng.randrange(-1000, 1000) for _ in range(width)]
        if rng.randrange(4) == 0:
            data[-1] = rng.choice([False, 2**100, None])
        order = [rng.randrange(-width, width) for _ in range(width)]
        if rng.randrange(3) == 0:
            order[-1] = rng.choice([None, True, 2**100, width, -width-1])
        cases.append(([tuple(range(width)), data, data[::-1], tuple(data)], rng.choice([list, tuple])(order)))

    def outcome(fn, rows, positions):
        try:
            return list(fn(rows, positions, 712))
        except (IndexError, TypeError) as exc:
            return type(exc), str(exc)

    for fn in (select, total, unique):
        expected = [outcome(fn, *case) for case in cases]
        h = install(fn)
        assert [outcome(fn, *case) for case in cases] == expected
        assert h.owner.hits > 100


def test_indexed_audit_variants_enter_native_regions(install):
    from tools.kernel_lab.coverage_audit import indexed_variants
    from tools.kernel_lab.bench_native_coverage import native_counts

    for name, source in indexed_variants():
        root = compile(source.replace("data * 600", "data * 2"), name + ".py", "exec")
        ns = {"print": lambda value: None}
        hits, regions, _ = native_counts(root, lambda: exec(root, ns))
        key = id(ns["score"].__code__)
        assert hits[key] == 1 and not regions[key], name


@pytest.mark.parametrize("expr", ["sum(row[i] * i for i in ix)", "len(set(row[i] + i for i in ix))",
                                  "sum([row[i] * i for i in ix])", "len(set([row[i] + i for i in ix]))"])
def test_whole_indexed_reduction_declines_before_observable_work(install, expr):
    ns = {}
    exec(f"""def score(rows, ix):
    total = 5
    for row in rows:
        part = {expr}
        total -= part
    return total
""", ns)
    fn = ns["score"]
    rows = [[1, 2, 3], [8, -4, 6], [0, 0, 1]]
    indices = [range(-3, 3), (-1, 0, 1, 1), [2], ()]
    expected = [fn(rows, ix) for ix in indices]
    owner = install(fn).owner
    assert [fn(rows, ix) for ix in indices] == expected
    assert owner.whole_hits == len(indices)
    if owner.fused_generator is not None:
        assert owner.fused_generator[1] == sum(len(rows)*(len(ix)+1) for ix in indices)

    events = []
    class Custom(list):
        def __getitem__(self, i):
            events.append(i)
            return super().__getitem__(i)

    assert fn(rows[:-1] + [Custom(rows[-1])], [2]) == expected[2]
    assert events == [2]
    assert fn(iter(rows), [2]) == expected[2]
    with pytest.raises(IndexError):
        fn(rows, [0, 3])
    ns["sum" if expr.startswith("sum") else "len"] = lambda values: 9
    assert fn(rows, [2]) == 5 - 9*len(rows)
    assert owner.whole_hits == len(indices)


def test_inlined_tuple_owns_duplicate_objects_and_preserves_finalizers(install):
    import weakref

    events = []

    class Item:
        def __del__(self):
            events.append("released")

    def project(rows, positions):
        for row in rows:
            yield tuple([row[i] for i in positions])

    def producer():
        yield [0]
        yield [Item()]
        yield [1]
        yield [2]

    h = install(project)
    it = project(producer(), [0, -1, 0])
    assert next(it) == (0, 0, 0)
    picked = next(it)
    ref = weakref.ref(picked[0])
    assert picked[0] is picked[1] is picked[2]
    assert h.owner.hits == 1
    assert next(it) == (1, 1, 1)
    assert h.owner.hits == 1  # The previous row could run a finalizer.
    assert ref() is picked[0] and not events
    del picked
    assert ref() is None and events == ["released"]
    assert list(it) == [(2, 2, 2)]
    assert h.owner.hits == 2


def matching(rows, n):
    keys = range(n)
    for row in rows:
        if n == len(set(row[i] - i for i in keys)) == len(set(row[i] + i for i in keys)):
            yield row


def test_filter_activations_and_handoff(install):
    rows = [(0, 1, 2), (2, 1, 0), (2, 6, 9), (8, 4, 0)]
    expected = list(matching(rows, 3))
    owner = install(matching).owner
    got = list(matching(rows, 3))
    assert got == expected and got[0] is rows[2] and got[1] is rows[3]
    assert owner.whole_hits == 3 and owner.stream_steps == 4
    assert owner.native_yields == owner.native_resumes == 2
    gen = matching(rows, 3)
    assert next(gen) is rows[2] and gen.send(False) is rows[3]
    with pytest.raises(ValueError, match="abort"):
        gen.throw(ValueError("abort"))
    assert list(gen) == []


def test_filter_custom_rows_and_short_circuit(install):
    events = []

    class Observed(list):
        def __getitem__(self, key):
            events.append(key)
            return super().__getitem__(key)

    rows = [(0, 1, 2), Observed([0, 1, 2]), Observed([2, 6, 9]), ()]
    install(matching)
    gen = matching(rows, 3)
    assert next(gen) is rows[2]
    assert events == [0, 1, 2] * 3
    with pytest.raises(IndexError):
        next(gen)


def test_filter_producer_rebind_and_error(install, monkeypatch):
    events = []

    def source(keys):
        yield (0, 1, 2)
        monkeypatch.setitem(matching.__globals__, "set", lambda it: events.append(list(it)) or {})
        yield (2, 6, 9)
        raise LookupError("end")

    def select(n):
        keys = range(n)
        for row in make_rows(keys):
            if n == len(set(row[i] + i for i in keys)):
                yield row

    monkeypatch.setitem(select.__globals__, "make_rows", source)
    install(select)
    it = select(3)
    assert next(it) == (0, 1, 2)
    with pytest.raises(LookupError, match="end"):
        next(it)
    assert events == [[2, 7, 11]]


def test_filter_differential_and_late_builtin_change(install, monkeypatch):
    import random

    rng = random.Random(378)
    cases = []
    for n in range(1, 12):
        rows = [tuple(rng.randrange(-n, 2*n) for _ in range(n)) for _ in range(120)]
        cases.append((rows, n, list(matching(rows, n))))
    owner = install(matching).owner
    for rows, n, expected in cases:
        assert list(matching(rows, n)) == expected
    assert owner.stream_steps == 1320
    rows = [(0, 5, 10), (1, 4, 8), (0, 1, 2)]
    it = matching(rows, 3)
    assert next(it) is rows[0]
    events = []

    def count(keys):
        events.append(keys)
        return 3

    monkeypatch.setitem(matching.__globals__, "len", count)
    assert list(it) == rows[1:]
    assert events == [{1, 3, 6}, {1, 5, 10}, {0}, {0, 2, 4}]

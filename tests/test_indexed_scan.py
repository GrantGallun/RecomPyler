"""Real-frame range advancement, list mutations, and partial fallback."""
import ctypes
import itertools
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
        h = adapter.install_indexed_gather(fn)
        if h is not None:
            handles.append(h)
        return h

    yield install
    for h in handles:
        h.close()


def rotate(data, order):
    for i in order:
        data[i:] = data[i + 1:] + data[i:i + 1]
    return data


def update(data, order):
    for i in order:
        data[i] += 2
    return data


def reset(data, order, width):
    for i in order:
        data[i] = width - i
    return data


def carry(digits, width, times):
    while times:
        for i in reversed(range(width)):
            digits[i] -= 1
            if digits[i] == 0:
                digits[i] = 2
            else:
                break
        times -= 1
    return digits, i


def test_rotation_preserves_aliases_identities_and_range_cursor(attach):
    pool = [object() for _ in range(291)]
    pool[-1] = pool[2]
    orders = (range(291), range(290, -1, -1), range(2, 277, 3), range(260, -5, -1))
    expected = [rotate(pool.copy(), order) for order in orders]
    h = attach(rotate)
    for order, want in zip(orders, expected):
        data = pool.copy()
        alias = iter(order)
        assert rotate(data, alias) is data
        assert list(alias) == []
        assert all(x is y for x, y in zip(data, want))
    assert h.owner.scan_steps > 450


@pytest.mark.parametrize("width", [1, 2, 31, 32, 33, 34, 255, 256, 257, 1024])
def test_advance_counts_only_committed_steps(attach, width):
    h = attach(update)
    data = [0] * width
    assert update(data, range(width)) == [2] * width
    assert h.owner.scan_steps == width - (width + 32) // 33
    assert h.owner.fused_generators == ()


def test_mid_batch_error_does_not_repeat_a_store(attach):
    h = attach(update)
    data = [1, 2, 3, None, 5]
    it = iter(range(5))
    with pytest.raises(TypeError):
        update(data, it)
    assert data == [3, 4, 5, None, 5]
    assert list(it) == [4]
    assert h.owner.scan_steps == 2


def test_declining_a_second_store_keeps_first(attach):
    def both(a, b, order):
        for i in order:
            a[i] += 1
            b[i] -= 2

    h = attach(both)
    a, b = [0] * 4, [5, 6, None, 7]
    with pytest.raises(TypeError):
        both(a, b, range(4))
    assert a == [1, 1, 1, 0] and b == [3, 4, None, 7]
    assert h.owner.scan_steps == 2
    both(a, a, range(4))
    assert a == [0, 0, 0, -1]


def test_custom_objects_and_non_range_iterators_remain_observable(attach):
    events = []

    class Data(list):
        def __setitem__(self, i, v):
            events.append(i)
            super().__setitem__(i, v)

    h = attach(update)
    assert update(Data([1, 2, 3]), range(3)) == [3, 4, 5]
    assert events == [0, 1, 2]
    assert update([1, 2, 3], iter([1, 2, 1])) == [1, 6, 5]
    assert h.owner.scan_steps == 0


def test_observer_sees_all_loop_lines(attach):
    h = attach(update)
    lines = []

    def trace(frame, event, arg):
        if event == "line" and frame.f_code is update.__code__:
            lines.append(frame.f_lineno)
        return trace

    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        assert update([0]*40, range(40)) == [2]*40
    finally:
        sys.settrace(previous)
    assert len(lines) >= 80
    assert h.owner.hits == 0


def test_reverse_carry_and_rebinding_builtins(attach, monkeypatch):
    cases = [(n, times) for n in (1, 2, 8, 32) for times in (1, 4, 70, 351)]
    want = [carry([2]*n, n, times) for n, times in cases]
    h = attach(carry)
    assert [carry([2]*n, n, times) for n, times in cases] == want
    assert h.owner.scan_steps > 2000
    events = []
    monkeypatch.setitem(carry.__globals__, "reversed", lambda order: events.append(1) or iter([0]))
    assert carry([2]*3, 3, 5) == ([1, 2, 2], 0)
    assert len(events) == 5


def test_decline_different_slices_and_overloads(attach):
    def longer(a, ix):
        for i in ix:
            a[i:] = a[i+1:] + a[i:i+2]

    def separate(a, b, ix):
        for i in ix:
            a[i:] = b[i+1:] + a[i:i+1]

    assert attach(longer) is None
    assert attach(separate) is None


def test_random_ranges_and_aliasing_against_python(attach):
    rng = random.Random(96377)
    cases = []
    for _ in range(900):
        width = rng.choice([0, 1, 3, 31, 32, 33, 67, 257, 281])
        a = [rng.randrange(-100, 100) for _ in range(width)]
        if a:
            a[rng.randrange(width)] = rng.choice([True, -1.0, 2**80, None, 4])
        stride = rng.choice([-4, -1, 1, 2])
        start, end = rng.randrange(-3, 3), width + rng.randrange(-3, 3)
        order = range(start, end, stride) if stride > 0 else range(end, start, stride)
        cases.append((a, order))

    def outcome(fn, values, order):
        a = values.copy()
        it = iter(order)
        error = None
        try:
            fn(a, it, len(a)) if fn is reset else fn(a, it)
        except (IndexError, TypeError) as exc:
            error = (type(exc), str(exc))
        return a, list(it), error

    for fn in (update, reset, rotate):
        expected = [outcome(fn, *case) for case in cases]
        h = attach(fn)
        assert [outcome(fn, *case) for case in cases] == expected
        assert h.owner.scan_steps > 500


def test_generator_state_and_partial_rotation_fallback(attach):
    def run(digits, data, n):
        while n:
            for i in reversed(range(n)):
                digits[i] -= 1
                if digits[i] == 0:
                    data[i:] = data[i+1:] + data[i:i+1]
                    digits[i] = n - i
                else:
                    yield i, tuple(data)
                    break
            else:
                return

    class Recording(list):
        def __setitem__(self, key, value):
            events.append((key.start, tuple(value)))
            return super().__setitem__(key, value)

    def execute():
        digits, data = [5, 4, 3, 2, 1], Recording(range(5))
        result = list(run(digits, data, 5))
        return result, digits, data, events[:]

    events = []
    expected = execute()
    events.clear()
    h = attach(run)
    assert execute() == expected
    assert h.owner.scan_steps > 100
    gen = run([5, 4, 3, 2, 1], list(range(5)), 5)
    assert list(itertools.islice(gen, 20)) == expected[0][:20]
    with pytest.raises(RuntimeError, match="abort"):
        gen.throw(RuntimeError("abort"))
    assert list(gen) == []


def test_projection_yield_resume_and_late_guard(attach, monkeypatch):
    def produce(pool, order, digits, n):
        while n:
            for i in reversed(range(n)):
                digits[i] -= 1
                if digits[i] == 0:
                    digits[i] = n - i
                else:
                    yield tuple(pool[j] for j in order)
                    break
            else:
                return

    h = attach(produce)
    pool, order = [11, 12, 13], [1, 2]
    digits = [4, 3, 1]
    gen = produce(pool, order, digits, 3)
    assert next(gen) == (12, 13)
    assert next(gen) == (12, 13)
    assert next(gen) == (12, 13)
    assert h.owner.native_yields >= 2 and h.owner.native_resumes >= 1
    sent = object()
    assert gen.send(sent) == (12, 13)
    order[1] = 99
    with pytest.raises(IndexError):
        next(gen)
    assert digits == [2, 2, 1]
    assert not h.owner.whole_hits
    for close in (True, False):
        gen = produce(pool, [1, 0], [4, 3, 1], 3)
        assert next(gen) == next(gen) == (12, 11)
        if close:
            gen.close()
        else:
            with pytest.raises(RuntimeError, match="stop"):
                gen.throw(RuntimeError("stop"))
        assert list(gen) == []
    gen = produce(pool, [1, 2], [4, 3, 1], 3)
    assert next(gen) == next(gen) == (12, 13)
    monkeypatch.setitem(produce.__globals__, "reversed", lambda x: iter(()))
    assert list(gen) == []


def test_scan_audit_counters_are_separate(attach):
    from collections import Counter
    from tools.kernel_lab.bench_native_coverage import native_counts
    from tools.kernel_lab.coverage_audit import scan_variants
    for name, source in scan_variants():
        source = source.replace("16001", "3").replace("24000", "3").replace("500003", "100")
        root = compile(source, name + ".py", "exec")
        ns, scans = {"print": lambda *args: None}, Counter()
        hits, regions, _ = native_counts(root, lambda: exec(root, ns), scans=scans)
        assert sum(hits.values()) == 1 and not sum(regions.values()), name
        assert sum(scans.values()) == (197 if name == "scan_carry" else
                                       96 if name.startswith("rotate_") else 384), name


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("body", ["a[i] -= 7", "a[i] = width - i", "a[i] = 13",
                                   "a[i:] = a[i+1:] + a[i:i+1]"])
def test_repeated_updates_keep_aliases_and_commit_once(attach, reverse, body):
    source = "reversed(range(width))" if reverse else "range(width)"
    ns = {}
    exec(f"def run(a, width, n):\n    for t in range(n):\n        for i in {source}:\n            {body}\n    return a", ns)
    run = ns["run"]
    rng = random.Random(714)
    cases = [(rng.randrange(1, 16), rng.randrange(1, 48)) for _ in range(50)]
    values = [object() for _ in range(17)] if "a[i:]" in body else list(range(17))
    expected = [run(values.copy(), w, n) for w, n in cases]
    h = attach(run)
    for (w, n), want in zip(cases, expected):
        data = values.copy()
        assert run(data, w, n) is data and data == want
    assert h.owner.whole_hits == len(cases)
    assert h.owner.scan_steps == sum(w*n for w,n in cases)
    ns["range"] = lambda n: range(0)
    assert run(values.copy(), 2, 4) == values
    assert h.owner.whole_hits == len(cases)


def test_scan_guard_before_any_store(attach):
    def run(data, width, count):
        for _ in range(count):
            for i in range(width):
                data[i] += 3
        return data
    h = attach(run)
    a = [2, 4, None]
    with pytest.raises(TypeError):
        run(a, 3, 10)
    assert a == [5, 7, None]
    assert h.owner.whole_hits == 0


@pytest.mark.parametrize("step,reset", [(1, 3), (2, 8), (-1, 0), (3, 1)])
def test_carry_distance_and_period(attach, step, reset):
    ns = {}
    op = f"-= {step}" if step > 0 else f"+= {-step}"
    exec(f'''def run(a, width, n):
    while n:
        for i in reversed(range(width)):
            a[i] {op}
            if a[i] == 1:
                a[i] = {reset}
            else:
                break
        n -= 1
    return a''', ns)
    run = ns["run"]
    rng = random.Random(302)
    cases = [([rng.randrange(-2, 12) for _ in range(8)], rng.randrange(1, 180)) for _ in range(80)]
    want = [run(a.copy(), len(a), n) for a, n in cases]
    h = attach(run)
    assert [run(a.copy(), len(a), n) for a, n in cases] == want
    assert h.owner.whole_hits == len(cases)


def arrangements(values, width=None):
    pool = tuple(values)
    n = len(pool)
    if width is None:
        width = n
    order = list(range(n))
    digits = list(range(n - width + 1, n + 1))[::-1]
    yield tuple(pool[j] for j in order[:width])
    while n:
        for i in reversed(range(width)):
            digits[i] -= 1
            if digits[i] == 0:
                order[i:] = order[i+1:] + order[i:i+1]
                digits[i] = n-i
            else:
                k = digits[i]
                order[i], order[-k] = order[-k], order[i]
                yield tuple(pool[j] for j in order[:width])
                break
        else:
            return


def test_setup_and_exhaustion_are_native(attach):
    owner = attach(arrangements).owner
    for n in range(2, 7):
        for width in (None, n-1):
            expected = list(itertools.permutations(range(n), width))
            before = owner.whole_hits
            assert list(arrangements(range(n), width)) == expected
            assert owner.whole_hits - before == len(expected)+1
    assert owner.native_yields == owner.native_resumes == owner.projections


def test_setup_guard_and_real_frame(attach, monkeypatch):
    owner = attach(arrangements).owner
    events = []

    def record(values):
        events.append(tuple(values))
        return [*events[-1]]

    with monkeypatch.context() as patch:
        patch.setitem(arrangements.__globals__, "list", record)
        gen = arrangements(range(3))
        assert next(gen) == (0, 1, 2)
        assert events == [(0, 1, 2), (1, 2, 3)] and not owner.whole_hits
        gen.close()
    gen = arrangements(range(3))
    assert next(gen) == (0, 1, 2)
    frame = gen.gi_frame
    assert frame.f_locals["digits"] == [3, 2, 1] and frame.f_locals["width"] == 3
    frame.f_locals["order"][0] = 2
    assert next(gen) == (2, 2, 1)
    gen.close()

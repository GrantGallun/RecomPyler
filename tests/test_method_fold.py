"""Stateful reductions, aliasing and transactional fallback on the native frame fork."""
from collections import Counter
import ctypes
import gc
import math
import random
import struct
import sys

import pytest

pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
    reason="requires native frames",
)


@pytest.fixture
def attach():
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


class Sample:
    __slots__ = ("low", "high", "total")

    def __init__(self, low, high, total):
        self.low = low
        self.high = high
        self.total = total

    def merge(self, item):
        self.total += item.total
        self.low = self.low if self.low < item.low else item.low
        self.high = self.high if self.high >= item.high else item.high
        return self


def combine(rows):
    result = rows[0]
    for row in rows[1:]:
        result = result.merge(row)
    return result


def test_preserve_winners_aliased_receiver_and_order(attach):
    owner = attach(combine)
    a = Sample(0.0, -0.0, 2.0)
    original = a.high
    b = Sample(-0.0, 0.0, 3.0)
    assert combine([a, b, a]) is a
    assert a.total == 10.0 and b.total == 3.0
    assert a.low is b.low and a.high is original
    c = Sample(float("nan"), float("nan"), 1.0)
    assert combine((a, c)) is a
    assert a.low is c.low and a.high is c.high
    assert owner.whole_hits == 2 and owner.stream_steps == 3
    assert owner.slice_views == 2


def test_ordinary_records_recheck_method_and_storage_each_call(attach, monkeypatch):
    class Record:
        __init__ = Sample.__init__
        merge = Sample.merge

    a = Record(0., -0., 2.)
    b = Record(-0., 0., 3.)
    original = a.high
    owner = attach(combine)
    assert combine([a, b, a]) is a
    assert a.total == 10.0 and a.low is b.low and a.high is original
    assert owner.whole_hits == 1 and owner.folded_calls == 2
    # A new split key invalidates any proof about method shadowing.
    a.merge = lambda other: other
    assert combine([a, b]) is b
    del a.merge
    assert combine((a, b)) is a and a.total == 13.
    assert owner.whole_hits == 2
    # A dictionary replacement on the last input must replay exactly once.
    c = Record(1., 2., 5.)
    c.__dict__ = dict(vars(c))
    assert combine([a, b, c]) is a and a.total == 21.
    assert owner.whole_hits == 2
    seen = []

    def replace(self, other):
        seen.append(other)
        return other

    monkeypatch.setattr(Record, "merge", replace)
    assert combine([a, b]) is b and seen == [b]
    assert owner.folded_calls == 3


def test_mixed_slot_and_inline_fields_check_each_row(attach):
    class Totals:
        __slots__ = ("high", "__dict__")
        __init__ = Sample.__init__
        merge = Sample.merge

    a = Totals(5., 6., 1.)
    b = Totals(2., 12., 3.)
    c = Totals(4., 8., 7.)
    owner = attach(combine)
    assert combine((a, b, c)) is a
    assert (a.low, a.high, a.total) == (2., 12., 11.)
    assert owner.folded_calls == 2
    del c.total
    with pytest.raises(AttributeError):
        combine([a, b, c])
    assert a.total == 14. and owner.folded_calls == 2


def test_ordinary_record_descriptors_see_only_real_updates(attach):
    events = []

    class Record:
        def __init__(self):
            self.x = 1.

        def merge(self, other):
            self.x += other.x
            return self

    a, b = Record(), Record()
    owner = attach(combine)
    assert combine([a, b]) is a and a.x == 2.
    assert owner.whole_hits == 1
    Record.x = property(lambda obj: vars(obj)["x"], lambda obj, v: events.append(v))
    assert combine([a, b]) is a and events == [3.]
    assert owner.whole_hits == 1


def test_arithmetic_nan_payload_and_late_fallback(attach):
    def nan(bits):
        return struct.unpack("<d", struct.pack("<Q", bits))[0]

    def run():
        a = Sample(3, 1, 2.0)
        b = Sample(2, 4, nan(0xfff8000000000003))
        c = Sample(0, 9, nan(0x7ff8000000000001))
        result = combine([a, b, c])
        return result.low, result.high, struct.pack("<d", result.total)

    expected = run()
    owner = attach(combine)
    assert run() == expected and owner.hits == 0


def test_seed_argument_and_inplace_none_return(attach):
    class State:
        __slots__ = ("x", "y")

        def step(self, item):
            self.x = self.x + item.x
            self.y -= item.y

    def loop(acc, items):
        for item in items:
            acc.step(item)
        return acc

    a, b = State(), State()
    a.x, a.y = 2.5, 9.0
    b.x, b.y = 4.0, 1.0
    owner = attach(loop)
    assert loop(a, [b, a, b]) is a
    assert (a.x, a.y) == (17., -1.)
    assert owner.whole_hits == 1 and owner.stream_steps == 3
    assert loop(a, iter([b])) is a and a.x == 21.
    assert loop(a, []) is a
    assert owner.whole_hits == 1


@pytest.mark.parametrize("cmp", ["<", ">", "<=", ">="])
def test_conditional_assignment_differential(attach, cmp):
    ns = {}
    exec(f"""class Record:
    __slots__ = ('x',)
    def merge(self, other):
        self.x = self.x if self.x {cmp} other.x else other.x
        return self
""", ns)
    rng = random.Random(752)
    records = [ns["Record"]() for _ in range(17)]
    objects = [0, -1, 1, -0.0, 0.0, float("nan"), -math.inf, math.inf, 3.5]
    cases = [[rng.choice(objects) for _ in records] for _ in range(200)]

    def run(values):
        for item, value in zip(records, values):
            item.x = value
        return combine(records).x

    expected = [run(values) for values in cases]
    owner = attach(combine)
    for values, ref in zip(cases, expected):
        assert run(values) is ref
    assert owner.whole_hits > 190


def test_late_miss_never_repeats_prior_stores(attach):
    events = []

    class Special:
        low = 1
        high = 3

        @property
        def total(self):
            events.append(a.total)
            return 4.

    a, b = Sample(0, 1, 2.), Sample(2, 3, 5.)
    owner = attach(combine)
    assert combine([a, b, Special()]) is a
    assert events == [7.] and a.total == 11.
    del b.high
    with pytest.raises(AttributeError):
        combine([a, b])
    assert a.total == 16. and owner.hits == 0
    with pytest.raises(IndexError):
        combine([])


def test_replacement_and_receiver_overrides(attach, monkeypatch):
    a = Sample(1, 2, 0.)
    b = Sample(3, 4, 1.)
    owner = attach(combine)
    combine([a, b])
    assert owner.hits == 1
    seen = []

    def replacement(self, item):
        seen.append(item)
        return item

    monkeypatch.setattr(Sample, "merge", replacement)
    assert combine([a, b]) is b and seen == [b]
    monkeypatch.undo()

    class Dynamic(Sample):
        pass

    obj = Dynamic(0, 0, 1.)
    obj.merge = lambda item: "shadow"
    assert combine([obj, b]) == "shadow"

    class Hooks(Sample):
        __slots__ = ()

        def __setattr__(self, name, value):
            seen.append(name)
            object.__setattr__(self, name, value)

    h = Hooks(0, 1, 1.)
    seen.clear()
    assert combine([h, h]) is h
    assert seen == ["total", "low", "high"]
    assert owner.hits == 1


def test_observer_gets_real_method_calls(attach):
    a = Sample(0, 0, 1.)
    owner = attach(combine)
    events = []
    previous = sys.getprofile()
    try:
        sys.setprofile(lambda f, event, arg: events.append(event) if f.f_code is Sample.merge.__code__ else None)
        assert combine([a, a, a]) is a
    finally:
        sys.setprofile(previous)
    assert events.count("call") == 2 and owner.hits == 0


def pairs(rows, stats):
    for row in rows:
        for pair in zip(row[:-1], row[1:]):
            stats[pair] += 2
    return pair


@pytest.mark.parametrize("t", [str, bytes, int])
def test_counter_matches_key_identity_and_final_local(attach, t):
    values = [t(n) for n in (1, 2, 1, 2, 1)]
    stats = Counter()
    owner = attach(pairs)
    last = pairs([values]*10, stats)
    assert last == (values[1], values[0]) and gc.is_tracked(last)
    assert all(last is not key for key in stats)
    assert list(stats.values()) == [40, 40]
    assert owner.hits == 9 and owner.stream_steps == 36 and owner.slice_views == 18


def test_pair_update_late_miss_replays_only_uncommitted_row(attach):
    stats = {(1, 2): 4, (2, 1): 9}
    owner = attach(pairs)
    with pytest.raises(KeyError) as exc:
        pairs([[1, 2], [1, 2, 1], [2, 1, 3]], stats)
    assert exc.value.args == ((1, 3),)
    assert stats == {(1, 2): 8, (2, 1): 13} and owner.hits == 1


def test_custom_mapping_methods_and_zip_override(attach, monkeypatch):
    events = []

    class Writes(Counter):
        def __setitem__(self, key, value):
            events.append(key)
            super().__setitem__(key, value)

    class Reads(Counter):
        def __getitem__(self, key):
            events.append(key)
            return super().__getitem__(key)

    owner = attach(pairs)
    for cls in (Writes, Reads):
        events.clear()
        stats = cls()
        pairs([[1, 2, 1]]*4, stats)
        assert events == [(1, 2), (2, 1)] * 4
    monkeypatch.setitem(pairs.__globals__, "zip", lambda a, b: [(1, 9)])
    assert pairs([[1, 2]]*3, Counter()) == (1, 9)
    assert owner.hits == 0


def test_live_function_code_replacement(attach, monkeypatch):
    a, b = Sample(3, 4, 1.), Sample(2, 8, 2.)
    owner = attach(combine)
    assert combine([a, b]) is a and a.total == 3.

    def replacement(self, other):
        self.total = other.total * 5
        return self

    monkeypatch.setattr(Sample.merge, "__code__", replacement.__code__)
    assert combine([a, b]) is a and a.total == 10.
    assert owner.hits == 1


def test_pair_keys_that_collide_and_custom_counts(attach):
    owner = attach(pairs)
    # -1 and -2 have the same Python hash.
    counts = Counter()
    rows = [[-1, -2, -1, -1], [-2, -1, -1, -2]]
    pairs(rows, counts)
    assert counts == {(-1, -2): 4, (-2, -1): 4, (-1, -1): 4}
    assert owner.hits == 1

    events = []
    class Number(int):
        def __iadd__(self, other):
            events.append(other)
            return Number(int(self) + other)
    counts = {(1, 2): Number(0)}
    pairs([[1, 2]] * 3, counts)
    assert events == [2, 2, 2] and counts[(1, 2)] == 6 and owner.hits == 1


def test_pair_count_differential(attach):
    rng = random.Random(3478)
    cases = []
    for n in range(80):
        width = rng.randrange(2, 60)
        keys = list(range(1 + n % 10))
        cases.append([rng.choices(keys, k=width) for _ in range(12)])

    def run(rows):
        counts = Counter()
        last = pairs(rows, counts)
        return list(counts.items()), last

    expected = [run(rows) for rows in cases]
    owner = attach(pairs)
    assert [run(rows) for rows in cases] == expected
    assert owner.hits > 100


def histogram(rows):
    stats = Counter()
    for row in rows:
        for pair in zip(row[:-1], row[1:]):
            stats[pair] += 2
    return sorted(stats.items())


@pytest.mark.parametrize("make", [str, bytes, int])
def test_private_pair_table(attach, make):
    rng = random.Random(239)
    rows = [[make(rng.randrange(1, 8)) for _ in range(rng.randrange(22))] for _ in range(40)]
    expected = histogram(rows)
    owner = attach(histogram)
    got = histogram(rows)
    assert got == expected
    for (key, _), (original, _) in zip(got, expected):
        assert all(a is b for a, b in zip(key, original))
    assert owner.whole_hits == 1
    assert owner.stream_steps == sum(max(0, len(row)-1) for row in rows)
    assert histogram([]) == []
    before = owner.whole_hits
    assert histogram([list(range(70))]) == [((i, i+1), 2) for i in range(69)]
    assert owner.whole_hits == before


@pytest.mark.parametrize("method", ["__missing__", "__init__", "update", "__getitem__",
                                    "__setitem__", "items"])
def test_private_pair_table_rechecks_live_methods(attach, monkeypatch, method):
    calls = []

    class Local(dict):
        def __missing__(self, key):
            return 0

    # Mutating inherited slots can permanently change the slot wrapper on
    # a live class, even after delattr. Use a fresh subclass for those.
    cls = Counter if method in ("__init__", "update") else Local
    monkeypatch.setitem(histogram.__globals__, "Counter", cls)
    orig = getattr(cls, method)

    def observe(self, *args, **kwargs):
        calls.append(args)
        return orig(self, *args, **kwargs)

    owner = attach(histogram)
    assert histogram([[2, 1, 2]]) == [((1, 2), 2), ((2, 1), 2)]
    assert owner.whole_hits == 1
    monkeypatch.setattr(cls, method, observe)
    assert histogram([[2, 1, 2]]) == [((1, 2), 2), ((2, 1), 2)]
    assert len(calls) == (1 if method in ("__init__", "update", "items") else 2)
    assert owner.whole_hits == 1


def test_private_pair_table_rechecks_names(attach, monkeypatch):
    class Offset(dict):
        def __missing__(self, key):
            return 7

    owner = attach(histogram)
    monkeypatch.setitem(histogram.__globals__, "Counter", Offset)
    assert histogram([[2, 1, 2]]) == [((1, 2), 9), ((2, 1), 9)]
    assert owner.whole_hits == 1
    monkeypatch.setitem(histogram.__globals__, "sorted", tuple)
    assert histogram([[2, 1, 2]]) == (((2, 1), 9), ((1, 2), 9))
    assert owner.whole_hits == 1

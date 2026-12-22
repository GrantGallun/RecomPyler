"""Exact results, guard failures and work counts on patched CPython."""
import ctypes
import decimal
import math
import random

import pytest

pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"), reason="requires patched frames"
)


@pytest.fixture
def attach():
    from _recompyler_adapter import adapter
    from _recompyler_run import _indexed_region

    handles = []

    def install(fn):
        handle = _indexed_region(adapter, fn)
        assert handle is not None
        handles.append(handle)
        return handle.owner

    yield install
    for h in handles:
        h.close()


def optional_sum(items):
    total = 0
    for x in items:
        if x is not None:
            total += x
    return total


def lookup(keys, table):
    return [table[k] for k in keys]


def test_unbounded_addition_and_single_python_replay(attach):
    cases = [[], [None], [1, 2, None, 2**90], [2**63-1, 1, -(2**63)],
             [-(2**63), -1, 2**120, -2**160], [5, 1.5, 2**73, None]]
    expected = [optional_sum(values) for values in cases]
    owner = attach(optional_sum)
    assert [optional_sum(values) for values in cases] == expected
    assert owner.whole_hits == len(cases)
    events = []

    class Add:
        def __radd__(self, value):
            events.append(value)
            return value + 4

    assert optional_sum([2**115, 1, Add(), None]) == 2**115+5
    assert events == [2**115+1] and owner.hits == len(cases)
    with pytest.raises(OverflowError):
        optional_sum([2**2000, 1.0])


def test_sparse_gather_is_bounded_and_preserves_identity(attach):
    owner = attach(lookup)
    marker = object()
    for n in (32, 8192, 70000):
        table = dict.fromkeys(range(n), marker)
        assert all(v is marker for v in lookup([0, 10, n-1], table))
    assert owner.whole_hits == 3 and owner.stream_steps == 9
    events = []

    class Key:
        def __hash__(self):
            return 0

        def __eq__(self, other):
            events.append(other)
            return False

    table = {Key(): None}
    table.update(dict.fromkeys(range(500), marker))
    events.clear()
    assert lookup([9, 0], table) == [marker, marker]
    assert events == [0] and owner.hits == 3
    events.clear()
    assert lookup([15, 16], table) == [marker, marker]
    assert events == [] and owner.hits == 4
    del table[16]
    with pytest.raises(KeyError, match="16"):
        lookup([15, 16], table)
    assert owner.hits == 4


def test_sparse_gather_distinguishes_equal_integer_hashes(attach):
    owner = attach(lookup)
    marker = object()
    table = dict.fromkeys(range(64))
    table[-1] = marker
    assert lookup([-1], table)[0] is marker
    assert owner.whole_hits == 1
    # -2 shares the hash of -1. A bucket match alone cannot prove identity.
    with pytest.raises(KeyError, match="-2"):
        lookup([-2], table)
    assert owner.whole_hits == 1


def difference(left, right):
    total = 7
    for x, y in zip(left, right):
        total -= x * y
    return total


@pytest.mark.parametrize("sign", [-1, 1])
def test_sequence_hands_off_before_signed_overflow(attach, sign):
    owner = attach(difference)
    value = (1 << 30) - 1
    # Eight compact products fit. Python must consume the ninth exactly once.
    assert difference([value] * 9, [sign * value] * 9) == 7 - sign * 9 * value**2
    assert (owner.whole_hits, owner.stream_steps) == (0, 8)


def test_product_reuses_only_exact_scalar_operands(attach):
    rng = random.Random(392)
    values = [0, 1, -2, (1 << 30)-1, 1.125, -0.0, 2.0**-750, 1.0e42]
    cases = []
    for _ in range(256):
        a = rng.choices(values, k=21)
        b = [rng.choice(values) if rng.randrange(2) else x for x in a]
        cases.append((a, b))

    def result(pair):
        x = difference(*pair)
        return (type(x), x.hex() if type(x) is float else x)

    expected = list(map(result, cases))
    owner = attach(difference)
    assert list(map(result, cases)) == expected
    assert owner.whole_hits == len(cases)
    events = []

    class Number(int):
        def __mul__(self, other):
            events.append(self is other)
            return 23

    same = [2, Number(8)]
    assert difference(same, same) == -20
    assert events == [True] and owner.whole_hits == len(cases)


def test_literal_product_rechecks_live_dispatch_before_each_call(attach):
    class Fixed(int):
        def __mul__(self, other):
            return -391

    class Reflected(Fixed):
        def __rmul__(self, other):
            return 89

    def replacement(self, other):
        return 15

    owner = attach(difference)
    x = Fixed(3)
    assert difference([2, x, 1], [4, 3.5, 4]) == 386
    assert owner.whole_hits == 1 and owner.stream_steps == 3
    Fixed.__mul__.__code__ = replacement.__code__
    assert difference([x], [0.0]) == -8
    assert type(difference([x], [1.5])) is int
    assert owner.whole_hits == 3
    assert difference([x], [Reflected(1)]) == 7 - 89
    events = []

    def effect(self, other):
        events.append(other)
        left.append(9)
        return 15

    Fixed.__mul__ = effect
    left = [1, x]
    assert difference(left, [2, 3, 4]) == 7 - 2 - 15 - 36
    assert events == [3] and owner.whole_hits == 3 and owner.stream_steps == 6


def test_sequence_update_and_partial_handoff(attach, monkeypatch):
    owner = attach(difference)
    assert difference([2, 3], (4, 5)) == -16
    assert difference((2, 3.5), [4, 5, 6]) == -18.5
    assert (owner.whole_hits, owner.stream_steps) == (2, 4)
    events = []

    class Number:
        def __mul__(self, value):
            events.append(value)
            left.append(3)
            return 11

    left = [2, Number()]
    assert difference(left, [4, 5, 6]) == -30
    assert events == [5]
    assert (owner.whole_hits, owner.stream_steps) == (2, 5)
    monkeypatch.setitem(difference.__globals__, "zip", lambda a, b: [(1, 2)])
    assert difference([9], [9]) == 5
    assert (owner.whole_hits, owner.stream_steps) == (2, 5)


def test_sequence_rejects_overwritten_accumulator():
    from _recompyler_adapter import adapter

    def overwrite(left, right):
        total = 7
        for total, y in zip(left, right):
            total -= total * y
        return total

    assert adapter.install_indexed_reduction(overwrite) is None
    assert overwrite([2, 3], [4, 5]) == -12


def divide(seq):
    n = len(seq)
    if n == 0:
        return None
    i = n // 2
    return divide(seq[:i]), seq[i], divide(seq[i+1:])


def test_split_prefix_leaves_python_in_control(attach, monkeypatch):
    inputs = [range(39, -42, -3), list("abcde"), tuple(range(21)), b"hello"]
    expected = [divide(x) for x in inputs]
    owner = attach(divide)
    assert [divide(x) for x in inputs] == expected
    assert owner.stream_steps == sum(map(len, inputs))
    assert owner.whole_hits == owner.stream_steps + len(inputs)
    count = owner.hits
    events = []

    original = len

    def length(seq):
        events.append(original(seq))
        return original(seq)

    monkeypatch.setitem(divide.__globals__, "len", length)
    assert divide([7]) == (None, 7, None)
    assert events == [1, 0, 0] and owner.hits == count


def join(left, item, right):
    return left, item, right


def balanced(seq):
    n = len(seq)
    if n == 0:
        return None
    i = n // 2
    return join(balanced(seq[:i]), seq[i], balanced(seq[i+1:]))


def test_singleton_elides_empty_children_and_resumes_join(attach, monkeypatch):
    fn = balanced
    owner = attach(fn)
    assert fn(range(10, -11, -7)) == ((None, 10, None), 3, (None, -4, None))
    assert owner.whole_hits == 0 and owner.stream_steps == 3
    calls = []

    def callback(left, value, right):
        calls.append((left, value, right))
        return value

    monkeypatch.setitem(globals(), "join", callback)
    assert fn(range(6, 7)) == 6 and calls == [(None, 6, None)]
    monkeypatch.setitem(globals(), "balanced", lambda seq: "rebound")
    assert fn(range(4, 5)) == 4
    assert calls[-1] == ("rebound", 4, "rebound")


def converge(start):
    term = decimal.Decimal(start)
    total = decimal.Decimal(0)
    previous = decimal.Decimal(-1)
    while total != previous:
        previous = total
        term = term / 3
        total += term
    return total, term


def trapped():
    x = decimal.Decimal(4)
    one = decimal.Decimal(1)
    denom = decimal.Decimal(1)
    previous = decimal.Decimal(-1)
    while previous != x:
        previous = x
        x = (x + one) / denom
        denom = denom - one
    return x


def test_decimal_context_rounding_flags_and_precision(attach):
    def run():
        results = []
        for prec in (6, 13, 41):
            for rounding in (decimal.ROUND_HALF_EVEN, decimal.ROUND_DOWN):
                with decimal.localcontext() as ctx:
                    ctx.prec, ctx.rounding = prec, rounding
                    ctx.clear_flags()
                    result = converge("2.125")
                    results.append((tuple(v.as_tuple() for v in result), dict(ctx.flags)))
        return results

    expected = run()
    owner = attach(converge)
    assert run() == expected
    assert owner.hits == 6 and owner.whole_hits == 0 and owner.stream_steps > 100


def test_decimal_trap_keeps_original_frame_and_flags(attach):
    def run():
        with decimal.localcontext() as ctx:
            ctx.traps[decimal.DivisionByZero] = True
            ctx.clear_flags()
            with pytest.raises(decimal.DivisionByZero) as err:
                trapped()
            frame = err.value.__traceback__.tb_next
            return frame.tb_lineno, frame.tb_frame.f_locals.copy(), dict(ctx.flags)
    expected = run()
    owner = attach(trapped)
    assert run() == expected
    assert owner.hits == 0


class Point:
    def __init__(self, x, y):
        self.x, self.y = x, y


SCALE = 0.625


class Branch:
    def __init__(self, p, neighbors):
        self.center = p
        self.neighbors = neighbors
        self.child = None
        self.terminal = True

    def distance(self, other):
        if len(self.neighbors) == 1 and self.neighbors[0] == other:
            return 0, 0
        dx = self.center.x - other.x
        dy = self.center.y - other.y
        r = math.sqrt(dx*dx + dy*dy)
        if self.terminal:
            if r < 0.25:
                r = 0.25
            return SCALE * dx / r, SCALE * dy / r
        return self.child.distance(other)


def test_numeric_leaf_is_exact_and_rechecks_dependencies(attach, monkeypatch):
    rng = random.Random(551)
    data = [Point(rng.uniform(-2., 2.), rng.uniform(-2., 2.)) for _ in range(400)]
    leaf = Branch(Point(0., -0.), data[:1])
    root = Branch(Point(2., 3.), data[:1])
    root.child, root.terminal = leaf, False

    def run():
        return [tuple(float(v).hex() for v in root.distance(q)) for q in data]

    expected = run()
    owner = attach(Branch.distance)
    assert run() == expected and owner.hits == len(data)-1
    monkeypatch.setitem(globals(), "SCALE", 2.0)
    assert leaf.distance(Point(1., 0.)) == (-2., 0.)
    assert owner.hits == len(data)
    called = []
    monkeypatch.setattr(math, "sqrt", lambda v: called.append(v) or 4.)
    assert leaf.distance(Point(1., 0.)) == (-0.5, 0.)
    assert called == [1.] and owner.hits == len(data)


def test_numeric_leaf_does_not_invoke_hooks_speculatively(attach):
    owner = attach(Branch.distance)
    events = []

    class Comparable(Point):
        def __eq__(self, other):
            events.append("eq")
            return True

    branch = Branch(Point(1., 2.), [Comparable(1., 2.)])
    assert branch.distance(Point(1., 2.)) == (0, 0)
    assert events == ["eq"] and owner.hits == 0
    branch.neighbors.clear()

    class Center:
        @property
        def x(self):
            events.append("property")
            raise ValueError("missing")

    branch.center = Center()
    with pytest.raises(ValueError, match="missing"):
        branch.distance(Point(1., 2.))
    assert events == ["eq", "property"] and owner.hits == 0


def test_reused_leaf_schedule_keeps_bindings_job_local():
    from _recompyler_adapter import adapter
    from _recompyler_run import _FunctionAnalysis, _indexed_region
    from types import FunctionType

    code = Branch.distance.__code__
    facts = _FunctionAnalysis(code)
    assert facts._plan is None
    branch = Branch(Point(3., 4.), [Point(1., 2.)])
    other = Point(0., 0.)
    for scale in (2., -3., 0.25):
        fn = FunctionType(code, {"SCALE": scale, "math": math})
        expected = fn(branch, other)
        handle = _indexed_region(adapter, fn, facts)
        try:
            assert fn(branch, other) == expected
            assert handle.owner.whole_hits == 1
            plan = facts.plan()
            assert plan.raw is facts.ops
            if scale == 2.:
                schedule = plan.leaf
                assert schedule is not None
            else:
                assert plan.leaf is schedule
        finally:
            handle.close()


def test_decimal_literal_entry_and_live_module_binding(attach, monkeypatch):
    def converge_literals():
        D = decimal.Decimal
        prev, total, term, factor, scale = D(1), D(0), D(7), D(2), D(3)
        while prev != total:
            prev = total
            term = (term * factor) / scale
            total += term
        return total

    def observe():
        results = []
        for prec in (4, 12, 25):
            with decimal.localcontext() as ctx:
                ctx.prec = prec
                ctx.clear_flags()
                results.append((converge_literals().as_tuple(), dict(ctx.flags)))
        return results

    want = observe()
    owner = attach(converge_literals)
    assert observe() == want and owner.whole_hits == 3
    original = decimal.Decimal
    calls = []
    monkeypatch.setattr(decimal, "Decimal", lambda n: calls.append(n) or original(n))
    assert observe() == want
    assert calls == [1, 0, 7, 2, 3]*3 and owner.whole_hits == 3

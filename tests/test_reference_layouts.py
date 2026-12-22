"""Borrowed references, identity and numeric uses within one native loop."""
import ctypes
import random
import sys

import pytest

from recompyler import _stencil_compile as st

native = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                            reason="requires patched CPython")


def count(xs, key):
    n = 0
    for x in xs:
        if x is key:
            n += 1
    return n


def valid(xs):
    n = 0
    for x in xs:
        if x is not None:
            n += 1
    return n


def pairs(xs, ys):
    n = 0
    for x, y in zip(xs, ys):
        if x is not y:
            n += 1
    return n


def at(xs, indices, key):
    n = 0
    for i in indices:
        if xs[i] is key:
            n += 1
    return n


def last(xs, default):
    result = default
    for x in xs:
        if x is not None:
            result = x
    return result


def default(xs):
    result = None
    for x in xs:
        if x is not None:
            result = x
    return result


def first(xs, missing):
    for x in xs:
        if x is not missing:
            return x
    return None


def total(xs, ys):
    n = 0
    for x, y in zip(xs, ys):
        if x is not None:
            n += y
    return n


def sum_values(xs):
    total = 0.0
    for x in xs:
        if x is not None:
            total += x
    return total


def match_sum(xs, key):
    n = 0
    for x in xs:
        n += x is key
    return n


def filter_refs(xs, skip):
    return [x for x in xs if x is not skip]


def gather(xs, order):
    return [xs[i] for i in order]


def project(xs, order):
    out = []
    for i in order:
        out.append(xs[i])
    return out


def coalesce(xs, replacement):
    return [x if x is not None else replacement for x in xs]


def masked(xs, ys):
    return [x for x, y in zip(xs, ys) if y is not None]


def replace(xs, skip, other):
    out = []
    for x in xs:
        if x is skip:
            out.append(other)
        else:
            out.append(x)
    return out


class Opaque:
    def __eq__(self, other):
        raise AssertionError("identity must not call equality")

    def __bool__(self):
        raise AssertionError("identity must not call truthiness")


@native
@pytest.mark.parametrize("fn", [count, valid, pairs, at, last, default, first, total, sum_values, match_sum])
def test_reference_inputs(fn):
    from _recompyler_adapter import adapter
    key, other = Opaque(), Opaque()
    refs = [key, None, other, None, key, [], {}, 0, False, b"hi", "text", 10**100]
    cases = []
    for data in (refs, tuple(refs), [], (None,) * 8, [other, key]):
        args = {
            count: (data, key), valid: (data,), pairs: (data, (key, other, None)),
            at: (data, [-1, 0, -2] if data else [], key),
            last: (data, key), default: (data,), first: (data, key),
            total: (data, tuple(range(len(data)))), match_sum: (data, key),
            sum_values: ([None, -0., 2, None, 0.25, 10**17],),
        }
        cases.append(args[fn])
        del args
    expected = [fn(*args) for args in cases]
    spec = st.compile_stencil(fn, arg0=refs)
    assert spec
    h = st.install_numeric_variants(adapter, fn, spec)
    try:
        before = sys.getrefcount(key)
        for _ in range(3):
            for args, ref in zip(cases, expected):
                result = fn(*args)
                if fn in (first, last, default):
                    assert result is ref
                else:
                    assert type(result) is type(ref) and result == ref
                del result, ref
        assert sys.getrefcount(key) == before
        assert h.owner.hits == 3 * len(cases)
    finally:
        h.close()


@native
@pytest.mark.parametrize("fn", [filter_refs, gather, project, masked, replace, coalesce])
def test_output_preserves_repeated_references_and_ownership(fn):
    from _recompyler_adapter import adapter

    marker = Opaque()
    data = [marker, [], None, 10**120, -0., "value", marker] * 4096
    args = {
        gather: (data, [0, 1, -1, -2] * 8192),
        project: (tuple(data), (0, 1, 1, 0) * 8192),
        filter_refs: (data, None),
        replace: (data, None, marker),
        masked: (data, data),
        coalesce: (data, marker),
    }[fn]
    expected = fn(*args)
    spec = st.compile_stencil(fn, require_loop=True)
    handle = adapter.install_stencil(fn, *spec)
    try:
        before = sys.getrefcount(marker)
        for _ in range(3):
            result = fn(*args)
            assert result is not expected and len(result) == len(expected)
            assert all(x is y for x, y in zip(result, expected))
            del result
        assert handle.owner.hits == 3
        assert sys.getrefcount(marker) == before
    finally:
        handle.close()


@native
def test_indirect_reference_reads_guard_effects_and_restart():
    from _recompyler_adapter import adapter
    events = []

    class CustomIndex:
        def __index__(self):
            events.append("index")
            return 0

    class CustomKey:
        def __hash__(self):
            events.append("hash")
            return 3

        def __eq__(self, other):
            events.append("eq")
            return other == 3

    class CustomList(list):
        def __getitem__(self, index):
            events.append(index)
            return super().__getitem__(index)

    marker = Opaque()
    spec = st.compile_stencil(gather, require_loop=True)
    handle = adapter.install_stencil(gather, *spec)
    try:
        for table, keys in (([marker], [0, -1]), ((marker,), (0, 0)),
                            ({"x": marker}, ("x", "x")),
                            ({None: marker, 3.0: marker}, [3, None])):
            assert all(item is marker for item in gather(table, keys))
        assert gather([], []) == []
        assert handle.owner.hits == 5
        # No partial result is published when a late index needs Python.
        before = sys.getrefcount(marker)
        with pytest.raises(IndexError):
            gather([marker], [0] * 4096 + [1])
        with pytest.raises(KeyError):
            gather({"ok": marker}, ["ok", "missing"])
        assert sys.getrefcount(marker) == before
        assert gather([marker], [0, CustomIndex()])[1] is marker
        assert gather(CustomList([marker]), [0])[0] is marker
        assert events == ["index", 0]
        table = {CustomKey(): marker}
        events.clear()
        assert gather(table, [3])[0] is marker
        assert events == ["eq"]
        events.clear()
        assert gather({3: marker}, [CustomKey()])[0] is marker
        assert events == ["hash", "eq"]
        assert handle.owner.hits == 5
    finally:
        handle.close()


@native
def test_only_executed_numeric_uses_need_exact_values():
    from _recompyler_adapter import adapter

    calls = []

    class Custom:
        def __radd__(self, other):
            calls.append(other)
            return 123

    spec = st.compile_stencil(total, require_loop=True)
    handle = adapter.install_stencil(total, *spec)
    try:
        assert total([None, 1], [Custom(), 7]) == 7
        assert handle.owner.hits == 1 and not calls
        assert total([1, 1], [7, Custom()]) == 123
        assert calls == [7]
        assert total([1, 1], [2**100, -5]) == 2**100 - 5
        assert total([1, 1], [2**62, 2**62]) == 2**63
        assert handle.owner.hits == 1
    finally:
        handle.close()


@native
def test_reference_view_requires_four_words_and_contiguous_iteration():
    from _recompyler_adapter import adapter
    spec = st.compile_stencil(valid, require_loop=True)
    assert spec[0][0][1] == st.ST_ARG_REF_SEQ_RO
    with pytest.raises(ValueError):
        adapter.install_stencil(valid, ((0, st.ST_ARG_REF_SEQ_RO, spec[1] - 3),), *spec[1:])
    handle = adapter.install_stencil(valid, *spec)
    try:
        assert valid({None: 1, "x": None}) == 1
        assert handle.owner.hits == 0
    finally:
        handle.close()


def test_overwriting_an_argument_can_run_a_finalizer_mid_loop():
    class Token:
        def __init__(self, data):
            self.data = data

        def __del__(self):
            self.data.clear()

    def kernel(data, temp):
        n = 0
        for temp in data:
            if temp is not None:
                n += 1
        return n

    data = [1, 2, 3]
    count = kernel(data, Token(data))  # keep the temporary out of pytest assertion rewriting
    assert count == 1 and not data
    assert st.compile_stencil(kernel, require_loop=True) is None


def test_dictionary_cannot_supply_a_direct_sequence_load():
    def through_alias(data, indices):
        alias = data
        value = None
        for x in alias:
            if x is not None:
                value = data[x]
        return value

    spec = st.compile_stencil(through_alias, require_loop=True)
    if spec is not None:
        assert spec[0][0][1] == st.ST_ARG_REF_SEQ_RO


@native
def test_generated_object_predicates_and_consumers():
    """Check every admitted combination, including restarts and aliases."""
    from _recompyler_adapter import adapter

    rng = random.Random(0)
    pool = [None, 0, 1, True, False, [], {}, object(), 2**90, 1.5, "x"]
    cases = [(rng.choice([list, tuple])(rng.choices(pool, k=rng.randrange(35))), rng.choice(pool))
             for _ in range(250)]
    predicates = ("x is None", "x is y", "x is not y", "x is not None", "x",
                  "not x", "x == y", "x != y", "x is xs")
    bodies = (
        "    return [x for x in xs if {test}]",
        "    return [x if {test} else y for x in xs]",
        "    n = 0\n    for x in xs:\n        if {test}: n += 1\n    return n",
        "    n = 0\n    for x in xs:\n        if {test}: n += x\n    return n",
        "    for x in xs:\n        if {test}: return x\n    return y",
    )

    def result(fn, args):
        try:
            return fn(*args)
        except TypeError as exc:
            return type(exc)

    hits = 0
    for test in predicates:
        for body in bodies:
            source = "def kernel(xs, y):\n" + body.format(test=test)
            namespace = {}
            exec(source, namespace)
            fn = namespace["kernel"]
            spec = st.compile_stencil(fn, require_loop=True)
            if spec is None:
                continue
            expected = [result(fn, args) for args in cases]
            handle = adapter.install_stencil(fn, *spec)
            try:
                for args, ref in zip(cases, expected):
                    actual = result(fn, args)
                    assert type(actual) is type(ref), (source, args)
                    if body == bodies[-1] or ref is TypeError:
                        assert actual is ref, (source, args)
                    elif isinstance(ref, list):
                        assert len(actual) == len(ref), (source, args)
                        assert all(x is y for x, y in zip(actual, ref)), (source, args)
                    else:
                        assert actual == ref, (source, args)
                hits += handle.owner.hits
            finally:
                handle.close()
    assert hits > 0


@pytest.mark.parametrize("fn", [gather, project])
def test_reference_gather_fuses_subscript_and_append(fn):
    spec = st.compile_stencil(fn, require_loop=True)
    helpers = [row[4] for row in spec[2] if row[0] == st.ST_CALL_HELPER]
    assert helpers == [st.ST_HELPER_BATCH_GET, st.ST_HELPER_BOX_REFS]


def test_reference_fusion_keeps_branch_targets_and_shared_values():
    from recompyler._stencil_graph import fuse_reference_appends

    load = [st.ST_CALL_HELPER, 16, 32, 48, st.ST_HELPER_REF_GET, -1]
    append = [st.ST_CALL_HELPER, 64, 48, 0, st.ST_HELPER_LOCAL_APPEND, -1]
    for consumer in ([st.ST_JMP, 0, 0, 0, 0, 2], [st.ST_RET_PYOBJ, 48, 0, 0, 0, -1]):
        original = [consumer, load, append]
        body = [row.copy() for row in original]
        fuse_reference_appends(body)
        assert body == original


@native
def test_fused_reference_gather_checks_output_span():
    from _recompyler_adapter import adapter

    args, slots, ops, *tail = st.compile_stencil(gather, require_loop=True)
    invalid = tuple((op, a, b, (slots - 1) * 8, imm, label)
                    if op == st.ST_CALL_HELPER and imm == st.ST_HELPER_BATCH_GET
                    else (op, a, b, d, imm, label)
                    for op, a, b, d, imm, label in ops)
    with pytest.raises(ValueError, match="operand out of bounds"):
        adapter.install_stencil(gather, args, slots, invalid, *tail)


class Row:
    def __init__(self, value):
        self.value = value


class SlimRow:
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value


def column(rows):
    return [row.value for row in rows]


def nested(rows):
    return [row.value.value for row in rows]


def order_fields(rows, order):
    return [rows[i].value for i in order]


def first_item(rows):
    return [row[0] for row in rows]


def field_item(rows):
    return [row.value[-1] for row in rows]


def item(rows, key):
    return [row[key] for row in rows]


def field_sum(rows):
    n = 0
    for row in rows:
        if row.value is not None:
            n += row.value
    return n


@native
@pytest.mark.parametrize("fn", [column, nested, order_fields, first_item, field_item, item, field_sum])
def test_arbitrary_fields_and_indirect_references(fn):
    from _recompyler_adapter import adapter

    key = Opaque()
    rows = [Row(key), SlimRow(None), Row([]), SlimRow(key)]
    cases = {
        column: (rows * 1024,),
        nested: ((Row(SlimRow(key)), SlimRow(Row(None))),),
        order_fields: (rows, (2, -1, 0, 0)),
        first_item: ([[key], (None, key)] * 1024,),
        field_item: ([Row([key]), SlimRow((0, None))],),
        item: ([{"key": key}, {"key": None}], "key"),
        field_sum: ([Row(12), SlimRow(None), Row(-3)],),
    }
    args = cases[fn]
    expected = fn(*args)
    spec = st.compile_stencil(fn, require_loop=True)
    h = adapter.install_stencil(fn, *spec)
    try:
        before = sys.getrefcount(key)
        result = fn(*args)
        if fn is field_sum:
            assert result == 9
        else:
            assert len(result) == len(expected)
            assert all(x is y for x, y in zip(result, expected))
        del result
        assert sys.getrefcount(key) == before
        assert h.owner.hits == 1
    finally:
        h.close()


@native
def test_field_guards_scope_offsets_to_each_invocation():
    from _recompyler_adapter import adapter

    events = []

    class Mutable(Row):
        pass

    class Custom(Row):
        def __getattribute__(self, name):
            events.append(name)
            return object.__getattribute__(self, name)

    row = Mutable(1)
    h = adapter.install_stencil(column, *st.compile_stencil(column, require_loop=True))
    try:
        assert row.value == 1  # Prime CPython's type version before native access.
        assert column([row]) == [1]
        row.value = 8
        assert column([row]) == [8]
        Mutable.value = property(lambda self: events.append("property") or 2)
        assert column([Row(0), row]) == [0, 2]
        assert events == ["property"]
        del Mutable.value
        row.value = 3
        assert column([row]) == [3]
        assert column([row, Custom(4)]) == [3, 4]
        assert events == ["property", "value"]
        other = Row(5)
        other.__dict__ = {"value": 6}
        assert column([row, other]) == [3, 6]
        del row.value
        with pytest.raises(AttributeError):
            column([Row(7), row])
        assert h.owner.hits == 3
    finally:
        h.close()


@native
def test_batch_avoids_disproportionate_key_validation():
    from _recompyler_adapter import adapter

    h = adapter.install_stencil(gather, *st.compile_stencil(gather, require_loop=True))
    try:
        table = dict.fromkeys(range(1024), None)
        assert gather(table, [1]) == [None]
        assert h.owner.hits == 0
        assert gather(table, list(range(1024))) == [None] * 1024
        assert h.owner.hits == 1
        assert gather(dict.fromkeys(map(str, range(1024))), ["1"]) == [None]
        assert h.owner.hits == 2
    finally:
        h.close()


@native
def test_reference_aliases_follow_assignments_and_branches():
    from _recompyler_adapter import adapter

    def through_alias(rows):
        n = 0
        for row in rows:
            alias = row
            if alias.value is not None:
                n += row.value
        return n

    def overwrite(rows, other):
        n = 0
        for row in rows:
            alias = row
            if alias.value is not None:
                alias = other
                n += alias.value
        return n

    rows = [Row(1), SlimRow(None), Row(2)]
    for fn, args, expected, loads in ((through_alias, (rows,), 3, 1),
                                      (overwrite, (rows, Row(10)), 20, 2)):
        spec = st.compile_stencil(fn, require_loop=True)
        assert sum(r[0] == st.ST_CALL_HELPER and r[4] == st.ST_HELPER_REF_FIELD
                   for r in spec[2]) == loads
        h = adapter.install_stencil(fn, *spec)
        try:
            assert fn(*args) == expected
            assert h.owner.hits == 1
        finally:
            h.close()


@native
def test_returned_reference_storage_survives_reuse_and_resize():
    from _recompyler_adapter import adapter

    marker = Opaque()
    spec = st.compile_stencil(replace, require_loop=True)
    handle = adapter.install_stencil(replace, *spec)
    try:
        before = sys.getrefcount(marker)
        # Exercise inline storage, exact growth and a partially filled buffer.
        sizes = (3, 32768, 32769)
        results = [replace([None] * n, None, marker) for n in sizes]
        assert handle.owner.hits == len(sizes)
        assert sys.getrefcount(marker) == before + sum(sizes)
        handle.close()
        handle = None
        for result, n in zip(results, sizes):
            assert result.__sizeof__() == ([None] * n).__sizeof__()
            assert all(item is marker for item in result)
            result.append(None)
            assert result.pop() is None
            result.clear()
        assert sys.getrefcount(marker) == before
    finally:
        if handle is not None:
            handle.close()


@native
def test_many_receiver_layouts_and_bounded_fallback():
    from _recompyler_adapter import adapter

    classes = [type(f"Receiver{i}", (), {"__slots__": tuple(
        [f"a{j}" for j in range(i % 5)] + ["value"])}) for i in range(40)]
    rows = [cls() for cls in classes]
    for i, row in enumerate(rows):
        row.value = i
    h = adapter.install_stencil(column, *st.compile_stencil(column, require_loop=True))
    try:
        assert column(rows[:32] * 100) == list(range(32)) * 100
        assert h.owner.hits == 1
        assert column(rows) == list(range(40))
        assert h.owner.hits == 1
        assert column(rows[-8:]) == list(range(32, 40))
        assert h.owner.hits == 2
    finally:
        h.close()


@native
def test_nested_lookup_restarts_without_replaying_callbacks():
    from _recompyler_adapter import adapter

    events = []

    class Key:
        def __hash__(self):
            return hash("x")

        def __eq__(self, other):
            events.append(other)
            return other == "x"

    class CustomList(list):
        def __getitem__(self, i):
            events.append(i)
            return super().__getitem__(i)

    for fn, args, event in (
        (item, ([{"x": 1}, {Key(): 2}], "x"), "x"),
        (first_item, ([(1,), CustomList([2])],), 0),
    ):
        h = adapter.install_stencil(fn, *st.compile_stencil(fn, require_loop=True))
        try:
            events.clear()
            assert fn(*args) == [1, 2]
            assert events == [event]
            assert h.owner.hits == 0
        finally:
            h.close()


def test_read_reuse_requires_a_dominating_lookup():
    from recompyler._stencil_graph import reuse_reference_reads

    # One predecessor skips the initial field read. Reusing its value
    # at the merge would skip a possible Python exception.
    body = [
        [st.ST_BR_IEQ, 8, 16, 0, 0, 2],
        [st.ST_CALL_HELPER, 8, 24, 32, st.ST_HELPER_REF_FIELD, -1],
        [st.ST_CALL_HELPER, 8, 24, 40, st.ST_HELPER_REF_FIELD, -1],
    ]
    reuse_reference_reads(body)
    assert body[2][0] == st.ST_CALL_HELPER


@native
def test_generated_field_reads_and_branches():
    from itertools import product
    from _recompyler_adapter import adapter

    class Plain:
        pass

    class Slotted:
        __slots__ = ("a", "b")

    class Descriptor:
        @property
        def a(self):
            return self.b

    def result(fn, rows):
        try:
            return fn(rows)
        except AttributeError:
            return AttributeError

    rng = random.Random(2019)
    pool = [Opaque(), (), [], {}, None, False, 2**100, 3.25, "test"]
    rows = []
    for _ in range(65):
        row = rng.choice([Plain, Slotted])()
        row.a = rng.choice(pool)
        row.b = rng.choice(pool)
        rows.append(row)
    custom = Descriptor()
    custom.b = None
    cases = [rng.choices(rows, k=rng.randint(0, 33)) for _ in range(70)]
    cases.extend([[Plain()], [rows[0], custom], [custom, rows[-1]]])
    for field, op, rhs, output in product(
            ("a", "b"), ("is", "is not"), ("None", "x.b", "x.a", "x"),
            ("x.a", "x.b", "x", "x.a if x.b is None else x.b")):
        source = f"def kernel(xs): return [{output} for x in xs if x.{field} {op} {rhs}]"
        namespace = {}
        exec(source, namespace)
        fn = namespace["kernel"]
        expected = [result(fn, xs) for xs in cases]
        spec = st.compile_stencil(fn, require_loop=True)
        assert spec, source
        h = adapter.install_stencil(fn, *spec)
        try:
            for xs, ref in zip(cases, expected):
                actual = result(fn, xs)
                if ref is AttributeError:
                    assert actual is ref, source
                else:
                    assert len(actual) == len(ref), source
                    assert all(a is b for a, b in zip(actual, ref)), source
            assert h.owner.hits >= 70, source
        finally:
            h.close()


@native
@pytest.mark.parametrize("builtin", ["any", "all"])
def test_generator_truth_guards_and_short_circuit(builtin):
    from _recompyler_adapter import adapter

    class Record:
        def __init__(self, flag):
            self.flag = flag

    calls = []

    class Hook:
        def __bool__(self):
            calls.append(1)
            raise ValueError("called")

    scope = {}
    exec(f"def decide(xs): return {builtin}(x.flag for x in xs if x)", scope)
    fn = scope["decide"]
    stop = builtin == "any"
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn, require_loop=True))
    try:
        assert fn([]) is not stop
        assert fn([None, 0, Record(not stop), Record(stop), Hook()]) is stop
        assert not calls and handle.owner.hits == 2
        for item in (Hook(), Record(Hook())):
            with pytest.raises(ValueError, match="called"):
                fn([item])
        assert calls == [1, 1] and handle.owner.hits == 2
        scope[builtin] = lambda xs: "rebound"
        assert fn([Hook()]) == "rebound"
        assert calls == [1, 1] and handle.owner.hits == 2
    finally:
        handle.close()


@native
@pytest.mark.parametrize("builtin", ["any", "all"])
def test_compound_predicates_preserve_comparison_and_evaluation_order(builtin):
    from _recompyler_adapter import adapter

    class Pair:
        def __init__(self, a, b):
            self.a, self.b = a, b

    class Trap:
        @property
        def b(self):
            raise AssertionError("read past short circuit")

    nan = float("nan")
    rows = [Pair(0, False), Pair(2**53 + 1, float(2**53)), Pair(nan, nan),
            Pair(True, 1), Pair("a", "b"), Pair(b"b", b"a")]
    cases = [[], [None], rows, *([r] for r in rows)]
    for op in ("<", "<=", "==", "!=", ">", ">="):
        scope = {}
        exec(f"def decide(xs): return {builtin}(x.a {op} x.b for x in xs if x)", scope)
        fn = scope["decide"]
        expected = [fn(xs) for xs in cases]
        handle = adapter.install_stencil(fn, *st.compile_stencil(fn, require_loop=True))
        try:
            assert [fn(xs) for xs in cases] == expected
            assert handle.owner.hits == len(cases)
        finally:
            handle.close()

    for expr in ("x.a and not x.b", "x.a and x.b > 1", "not x.a or x.b < 1.5",
                 "x.a and x.b and x.a > 0", "x.a or x.b"):
        scope = {}
        exec(f"def decide(xs): return {builtin}({expr} for x in xs if x)", scope)
        fn = scope["decide"]
        trap = Trap()
        trap.a = expr == "x.a or x.b"
        inputs = [[trap], [None, trap], *([r] for r in rows[:4]), rows[:4]]
        expected = [fn(xs) for xs in inputs]
        handle = adapter.install_stencil(fn, *st.compile_stencil(fn, require_loop=True))
        try:
            assert [fn(xs) for xs in inputs] == expected
            assert handle.owner.hits == len(inputs)
        finally:
            handle.close()


@native
def test_generated_short_circuit_expressions_against_python():
    from itertools import product
    from _recompyler_adapter import adapter

    class Record:
        def __init__(self, a, b):
            self.a, self.b = a, b

    def observe(fn, rows):
        try:
            return fn(rows)
        except TypeError as error:
            return type(error), str(error)

    rng = random.Random(1215)
    values = [-0.0, 1, 2**53 + 1, 2**150, float("nan"), None, True, False, 0, 1.25, "abc", "", b""]
    cases = [[Record(rng.choice(values), rng.choice(values)) if rng.randrange(3) else None
              for _ in range(rng.randrange(10))] for _ in range(70)]
    terms = ("r.a", "r.b", "not r.a", "r.a > 0", "r.b != r.a", "r.a is not None",
             "r.b < 0.5", "r.b == r.a")
    for a, op, b, reduce in product(terms, ("and", "or"), terms, ("any", "all")):
        ns = {}
        expr = f"{reduce}({a} {op} {b} for r in rows if r)"
        exec(f"def kernel(rows): return {expr}", ns)
        fn = ns["kernel"]
        expected = [observe(fn, rows) for rows in cases]
        spec = st.compile_stencil(fn, require_loop=True)
        assert spec, expr
        handle = adapter.install_stencil(fn, *spec)
        try:
            assert [observe(fn, rows) for rows in cases] == expected, expr
            assert handle.owner.hits, expr
        finally:
            handle.close()

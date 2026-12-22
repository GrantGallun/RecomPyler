"""Tests for generalized CPython 3.14 inline-cache attribute and method specialization."""
from dataclasses import dataclass
import types
import pytest

from recompyler.ir import fork_entry, typed


def _require_fork():
    try:
        fork_entry._require_fork()
    except RuntimeError as exc:
        pytest.skip(str(exc))


def _close_fn(fn):
    h = typed._HANDLES.pop(fn, None)
    if h is not None:
        h.close()


_TEST_HELPER_MOD = types.ModuleType("_rc_test_helper_mod")


@dataclass(slots=True)
class SlottedPoint:
    x: float
    y: float
    count: int = 0
    SCALE = 2.5

    def step(self, dx: float, dy: float) -> float:
        self.x = self.x + dx
        self.y = self.y + dy
        return self.x + self.y


class SlottedUninit:
    __slots__ = ("val",)


class RegularWithConst:
    BIAS = 1.25

    def __init__(self, x: float):
        self.x = x


class InnerScaler:
    __slots__ = ("k",)

    def __init__(self, k: float):
        self.k = k

    def scale(self, v: float) -> float:
        return v * self.k


class OuterWrapper:
    __slots__ = ("inner", "bias")

    def __init__(self, inner: InnerScaler, bias: float):
        self.inner = inner
        self.bias = bias

    def compute(self, v: float) -> float:
        return self.inner.scale(v) + self.bias


class StaticMath:
    FACTOR = 3.0

    @staticmethod
    def quad(x: float) -> float:
        return x * x + 1.0


def test_first_instance_stores_preserve_insertion_order_and_guards():
    _require_fork()
    from _recompyler_adapter import adapter

    class Record:
        def __init__(self, x, y, label):
            self.x = x
            self.y = y
            self.label = label

    # Seed shared keys in a different order from the constructor.
    seed = object.__new__(Record)
    seed.y = seed.label = seed.x = None
    for _ in range(80):
        Record(1.0, 2.0, None)
    init = Record.__init__
    assert list(typed.Plan(init).attr_ic_stores.values()) == ['STORE_ATTR_INSTANCE_VALUE'] * 3
    assert typed.compile_typed(init)
    try:
        before = adapter.runtime_stats()
        label = object()
        rows = [Record(1.5, 3.0, label) for _ in range(40)]
        partial = object.__new__(Record)
        partial.y = 9.0
        init(partial, 4.0, 5.0, label)
        del partial.x
        init(partial, 6.0, 7.0, label)
        after = adapter.runtime_stats()
        assert after['completions'] - before['completions'] == 42
        assert after['deopts'] == before['deopts']
        for row in rows:
            assert list(vars(row).items()) == [('x', 1.5), ('y', 3.0), ('label', label)]
        assert list(vars(partial).items()) == [('y', 7.0), ('label', label), ('x', 6.0)]

        # Materializing the dict and replacing a field with a descriptor
        # must each route later stores through the normal Python semantics.
        init(rows[0], 9.0, 10.0, None)
        assert vars(rows[0]) == {'x': 9.0, 'y': 10.0, 'label': None}
        seen = []
        Record.x = property(fset=lambda obj, value: seen.append(value))
        changed = Record(33.0, 44.0, None)
        assert seen == [33.0]
        assert list(vars(changed)) == ['y', 'label']
    finally:
        _close_fn(init)


def test_slotted_load_and_store_exact_and_deopt():
    _require_fork()

    def advance(pts, n):
        total = 0.0
        for _ in range(n):
            for p in pts:
                p.x = p.x + 0.5
                p.y = p.y - 0.25
                p.count = p.count + 1
                total = total + p.x + p.y + p.count
        return total

    pts_ref = [SlottedPoint(1.0, 2.0, 0), SlottedPoint(3.0, 4.0, 1)]
    # Warm up adaptive specialization before compiling.
    for _ in range(20):
        advance([SlottedPoint(1.0, 2.0, 0)], 2)

    expected = advance(pts_ref, 50)
    plan = typed.Plan(advance)
    assert any(spec.kind == "slot" for spec in plan.attr_ic_loads.values())
    assert any(fb == "STORE_ATTR_SLOT" for fb in plan.attr_ic_stores.values())

    handle = typed.compile_typed(advance, install=True)
    assert handle is not None
    try:
        pts_nat = [SlottedPoint(1.0, 2.0, 0), SlottedPoint(3.0, 4.0, 1)]
        got = advance(pts_nat, 50)
        assert got == expected
        assert [(p.x, p.y, p.count) for p in pts_nat] == [(p.x, p.y, p.count) for p in pts_ref]

        # Deopt on different object shape (regular class instead of slotted).
        class Duck:
            def __init__(self):
                self.x = 1.0
                self.y = 2.0
                self.count = 0

        d = Duck()
        res_duck = advance([d], 3)
        assert d.count == 3
        assert res_duck == pytest.approx(3 * (1.0 + 2.0) + 0.25 * (1 + 2 + 3) + (1 + 2 + 3))
    finally:
        _close_fn(advance)


def test_slotted_store_from_uninitialized_null_slot():
    _require_fork()

    def set_val(obj, v):
        obj.val = v
        return obj.val

    # Warm up STORE_ATTR_SLOT and LOAD_ATTR_SLOT.
    for _ in range(20):
        o = SlottedUninit()
        set_val(o, 1.5)
        set_val(o, 2.5)

    handle = typed.compile_typed(set_val, install=True)
    assert handle is not None
    try:
        fresh = SlottedUninit()
        assert set_val(fresh, 7.25) == 7.25
        assert fresh.val == 7.25
        assert set_val(fresh, 9.5) == 9.5
        assert fresh.val == 9.5
    finally:
        _close_fn(set_val)


def test_class_and_nondesc_attrs_and_invalidation():
    _require_fork()

    class Box:
        __slots__ = ("v",)
        MULT = 2.0

        def __init__(self, v):
            self.v = v

    def calc(b, r, n):
        acc = 0.0
        for _ in range(n):
            acc = acc + b.v * b.MULT + Box.MULT + r.x + r.BIAS + StaticMath.quad(b.v)
        return acc

    b = Box(1.5)
    r = RegularWithConst(2.0)
    for _ in range(20):
        calc(b, r, 2)

    plan = typed.Plan(calc)
    kinds = {spec.kind for spec in plan.attr_ic_loads.values()}
    assert "slot" in kinds
    assert "nondesc_no_dict" in kinds
    assert "nondesc_values" in kinds
    assert "class" in kinds

    expected_before = calc(b, r, 30)
    handle = typed.compile_typed(calc, install=True)
    assert handle is not None
    try:
        assert calc(b, r, 30) == expected_before

        # Mutate class constant -> type_version changes -> must deopt cleanly!
        Box.MULT = 5.0
        got_after = calc(b, r, 10)
        expected_after = 10 * (1.5 * 5.0 + 5.0 + 2.0 + 1.25 + (1.5 * 1.5 + 1.0))
        assert got_after == expected_after
    finally:
        Box.MULT = 2.0
        _close_fn(calc)


def test_module_attr_and_cross_module_inlining():
    _require_fork()

    _TEST_HELPER_MOD.FACTOR = 2.5

    def transform(x):
        return x * 3.0 + 1.0

    _TEST_HELPER_MOD.transform = transform

    def run_mod(n):
        acc = 0.0
        for i in range(n):
            acc = acc + _TEST_HELPER_MOD.transform(float(i)) * _TEST_HELPER_MOD.FACTOR
        return acc

    for _ in range(20):
        run_mod(5)

    plan = typed.Plan(run_mod)
    assert any(spec.kind == "module" for spec in plan.attr_ic_loads.values())
    assert any(detail[0] == "inline" and detail[3] is transform for detail in plan.calls.values())

    expected = run_mod(100)
    handle = typed.compile_typed(run_mod, install=True)
    assert handle is not None
    try:
        assert run_mod(100) == expected

        # Mutating module constant must deopt cleanly.
        _TEST_HELPER_MOD.FACTOR = 4.0
        expected2 = sum((float(i) * 3.0 + 1.0) * 4.0 for i in range(20))
        assert run_mod(20) == expected2

        # Monkey-patching the module function must deopt cleanly.
        _TEST_HELPER_MOD.transform = lambda x: x + 10.0
        expected3 = sum((float(i) + 10.0) * 4.0 for i in range(20))
        assert run_mod(20) == expected3
    finally:
        _close_fn(run_mod)


def test_nested_method_inlining_and_slotted_multi_store_method():
    _require_fork()

    def run_nested(wrapper, pt, n):
        acc = 0.0
        for i in range(n):
            acc = acc + wrapper.compute(float(i)) + pt.step(0.5, 0.25)
        return acc

    w = OuterWrapper(InnerScaler(3.0), 1.5)
    p_warm = SlottedPoint(0.0, 0.0)
    for _ in range(20):
        run_nested(w, p_warm, 3)

    plan = typed.Plan(run_nested)
    inlined_methods = [d[3] for d in plan.calls.values() if d[0] == "inline_method"]
    assert OuterWrapper.compute in inlined_methods
    assert SlottedPoint.step in inlined_methods

    p_ref = SlottedPoint(1.0, 2.0)
    expected = run_nested(w, p_ref, 40)

    handle = typed.compile_typed(run_nested, install=True)
    assert handle is not None
    try:
        p_nat = SlottedPoint(1.0, 2.0)
        got = run_nested(w, p_nat, 40)
        assert got == expected
        assert (p_nat.x, p_nat.y) == (p_ref.x, p_ref.y)

        # Monkey-patch inner method -> must deopt and reflect new behavior.
        orig_scale = InnerScaler.scale
        try:
            InnerScaler.scale = lambda self, v: v * 10.0
            p_pat = SlottedPoint(0.0, 0.0)
            got_pat = run_nested(w, p_pat, 5)
            # compute(i) = i*10 + 1.5; step adds 0.75 cumulatively per iter: 0.75*(1+2+3+4+5)
            expected_pat = sum(float(i) * 10.0 + 1.5 for i in range(5)) + 0.75 * 15
            assert got_pat == expected_pat
        finally:
            InnerScaler.scale = orig_scale
    finally:
        _close_fn(run_nested)


_GLOBAL_SCALE = 3.5


def test_generalized_c_method_dispatch_str_and_exceptions():
    _require_fork()

    def parse_lines(lines):
        hits = 0
        total_pos = 0
        for raw in lines:
            s = raw.strip()
            if s.startswith("key:"):
                low = s.lower()
                idx = low.find("val")
                if idx >= 0:
                    hits = hits + low.count("a")
                    total_pos = total_pos + idx
                    parts = low.replace(":", "=").split("=")
                    if len(parts) > 1 and parts[1].isdigit():
                        hits = hits + 10
        return hits, total_pos

    sample = [
        "  key:val=123  ",
        "  KEY:AlphaVal=456 ",
        "other:line",
        "key:val=abc",
        "  key:val=999",
    ] * 10

    for _ in range(20):
        parse_lines(sample[:5])

    plan = typed.Plan(parse_lines)
    c_methods = [d[2] for d in plan.calls.values() if d[0] == "c_method"]
    vstr_methods = [d[2] for d in plan.calls.values() if d[0] in ("vstr_op", "vstr_pred", "vstr_scan")]
    assert "strip" in vstr_methods
    assert "startswith" in vstr_methods
    assert "lower" in vstr_methods
    assert "find" in vstr_methods
    assert "count" in vstr_methods
    assert str.replace in c_methods
    assert str.split in c_methods
    assert str.isdigit in c_methods

    expected = parse_lines(sample)
    handle = typed.compile_typed(parse_lines, install=True)
    assert handle is not None
    try:
        assert parse_lines(sample) == expected

        # Deopt on custom duck-typed object instead of exact str.
        class FakeStr:
            def strip(self): return "key:val=7"
        assert parse_lines([FakeStr()]) == (1, 4)
    finally:
        _close_fn(parse_lines)

    # Verify exact CPython exception propagation from C method (str.index -> ValueError).
    def find_exact(s, sub):
        return s.index(sub)

    for _ in range(20):
        find_exact("abcdef", "cd")

    h2 = typed.compile_typed(find_exact, install=True)
    assert h2 is not None
    try:
        assert find_exact("abcdef", "ef") == 4
        with pytest.raises(ValueError):
            find_exact("abcdef", "zzz")
    finally:
        _close_fn(find_exact)


def test_global_load_ic_and_mutation_fallback():
    _require_fork()
    global _GLOBAL_SCALE

    def sum_scaled(xs):
        acc = 0.0
        n = len(xs)
        for i in range(n):
            acc = acc + xs[i] * _GLOBAL_SCALE
        return acc

    data = [float(i) for i in range(20)]
    for _ in range(20):
        sum_scaled(data)

    expected1 = sum_scaled(data)
    handle = typed.compile_typed(sum_scaled, install=True)
    assert handle is not None
    try:
        assert sum_scaled(data) == expected1

        # Mutate module global -> dk_version changes -> must fall back cleanly!
        _GLOBAL_SCALE = 7.0
        expected2 = sum(x * 7.0 for x in data)
        assert sum_scaled(data) == expected2
    finally:
        _GLOBAL_SCALE = 3.5
        _close_fn(sum_scaled)


def test_generalized_to_bool_and_custom_deopt():
    _require_fork()

    def count_truthy(items):
        c = 0
        for x in items:
            if x:
                c = c + 1
        return c

    sample = [
        None, False, True, "", "a", [], [1], (), (1,), {}, {"a": 1},
        set(), {1}, b"", b"x", 0, 1, -5, 10**30,
    ]
    for _ in range(20):
        count_truthy(sample)

    plan = typed.Plan(count_truthy)
    assert not plan.generic  # zero generic syncs for to_bool!

    expected = count_truthy(sample)
    handle = typed.compile_typed(count_truthy, install=True)
    assert handle is not None
    try:
        assert count_truthy(sample) == expected

        # Deopt on custom __bool__ object.
        class CustomTruth:
            def __init__(self, v): self.v = v
            def __bool__(self): return self.v

        assert count_truthy([CustomTruth(True), CustomTruth(False), "ok", ""]) == 2
    finally:
        _close_fn(count_truthy)


def test_str_concat_and_non_numeric_dict_store():
    _require_fork()

    def build_index(pairs):
        out = {}
        for k, v in pairs:
            tag = k + ":" + v
            out[k] = tag
        return out

    pairs = [(f"k{i}", f"v{i}") for i in range(40)]
    for _ in range(20):
        build_index(pairs[:10])

    plan = typed.Plan(build_index)
    assert not plan.generic  # str + str and dict[str] = str both native!

    expected = build_index(pairs)
    handle = typed.compile_typed(build_index, install=True)
    assert handle is not None
    try:
        assert build_index(pairs) == expected
        # Update existing keys as well as inserting new ones.
        pairs2 = [("k0", "new0"), ("k1", "new1"), ("fresh", "val")]
        assert build_index(pairs2) == {"k0": "k0:new0", "k1": "k1:new1", "fresh": "fresh:val"}
    finally:
        _close_fn(build_index)


def test_sync_ratio_cost_gate_skips_sync_dominated_trained_code():
    _require_fork()

    def mostly_generic(items, fn):
        acc = 0
        for x in items:
            if fn(x):
                acc = acc + 1
        return acc

    for _ in range(20):
        mostly_generic([1, 2, 3], lambda v: v > 1)

    # With selected (trained warm cache mode), sync-dominated loops/starts are skipped.
    selected = {(1, None)}
    entries = typed._compile_ordinary_entries(
        typed.Plan(mostly_generic), None, selected, True
    )
    assert entries == []


def test_native_build_tuple_list_type_isinstance_and_safe_builtins():
    _require_fork()

    class Base:
        pass

    class Child(Base):
        pass

    def classify_and_pack(items):
        out = []
        ints = 0
        for x in items:
            if isinstance(x, Base):
                out.append((type(x), "base"))
            elif isinstance(x, str):
                out.append((int(x), chr(65 + (int(x) % 26))))
                ints = ints + 1
            elif isinstance(x, int):
                out.append([x, str(x)])
        return out, ints

    sample = [Child(), Base(), "12", "3", 7, 99, 1.5]
    for _ in range(20):
        classify_and_pack(sample)

    plan = typed.Plan(classify_and_pack)
    generic_names = {
        op.name for blk in plan.graph.blocks.values() for op in blk.operations
        if op.offset in plan.generic
    }
    assert "build_tuple" not in generic_names
    assert "build_list" not in generic_names
    call_kinds = {d[0] for d in plan.calls.values()}
    assert {"type1", "isinstance", "safe_builtin"} <= call_kinds

    expected = classify_and_pack(sample)
    handle = typed.compile_typed(classify_and_pack, install=True)
    assert handle is not None
    try:
        assert classify_and_pack(sample) == expected
        # Exception propagation on invalid int("bad") must match CPython exactly.
        with pytest.raises(ValueError):
            classify_and_pack(["bad"])
    finally:
        _close_fn(classify_and_pack)


def test_virtual_ascii_string_views_and_unicode_deopt():
    _require_fork()

    def scan_logs(lines):
        hits = 0
        total_pos = 0
        total_len = 0
        for raw in lines:
            s = raw.strip()
            if s and s.startswith("key:"):
                low = s.lower()
                idx = low.find("val")
                if idx >= 0 and low.endswith("9"):
                    hits = hits + low.count("a")
                    total_pos = total_pos + idx
                    total_len = total_len + len(low)
        return hits, total_pos, total_len

    sample = [
        "  key:val=999  ",
        "\tkey:AlphaVal=9\n",
        "   ",
        "other:val=9",
        "key:VAL=0",
        "\x1c key:aAaVal=9 \x1f",
    ] * 10
    for _ in range(20):
        scan_logs(sample[:6])

    plan = typed.Plan(scan_logs)
    call_kinds = {d[0] for d in plan.calls.values()}
    assert {"vstr_op", "vstr_pred", "vstr_scan"} <= call_kinds
    assert any(k == typed.VSTR for k in plan.locals.values())

    expected = scan_logs(sample)
    handle = typed.compile_typed(scan_logs, install=True)
    assert handle is not None
    try:
        assert scan_logs(sample) == expected
        # Non-ASCII Unicode string must deopt cleanly and materialize exact CPython result.
        mixed_unicode = ["  key:val=9  ", "  key:caféVal=9  ", "  key:ßval=9  "]
        assert scan_logs(mixed_unicode) == (4, 17, 32)
    finally:
        _close_fn(scan_logs)


def test_vstr_slicing_equality_contains_and_bytes():
    _require_fork()

    def parse_str_slices(lines):
        hits = 0
        for raw in lines:
            s = raw.strip()
            if s.startswith("HDR:") and "ok" in s.lower():
                body = s[4:-1]
                if body.lower() == "data":
                    hits = hits + 1
                elif body != "skip" and "x" not in body:
                    hits = hits + 10
        return hits

    s_lines = [
        "  HDR:Data!  ",
        "HDR:OK_val!",
        "  HDR:OK_x! ",
        "HDR:skip!",
        "NOPE:ok!",
    ] * 10
    for _ in range(20):
        parse_str_slices(s_lines[:5])

    plan = typed.Plan(parse_str_slices)
    assert any(k == typed.VSTR for k in plan.locals.values())

    expected_s = parse_str_slices(s_lines)
    h1 = typed.compile_typed(parse_str_slices, install=True)
    assert h1 is not None
    try:
        assert parse_str_slices(s_lines) == expected_s
    finally:
        _close_fn(parse_str_slices)

    def parse_bytes(chunks):
        hits = 0
        for raw in chunks:
            b = raw.strip()
            if b.startswith(b"GET ") and b"http" in b.lower():
                path = b[4:-9]
                if path == b"/api":
                    hits = hits + 1
                else:
                    hits = hits + path.count(b"/")
        return hits

    b_chunks = [
        b"  GET /api HTTP/1.1\r\n",
        b"GET /a/b/c HTTP/1.1\n",
        b"POST /api HTTP/1.1",
    ] * 10
    for _ in range(20):
        parse_bytes(b_chunks[:3])

    plan_b = typed.Plan(parse_bytes)
    assert any(k == typed.VSTR for k in plan_b.locals.values())

    expected_b = parse_bytes(b_chunks)
    h2 = typed.compile_typed(parse_bytes, install=True)
    assert h2 is not None
    try:
        assert parse_bytes(b_chunks) == expected_b
    finally:
        _close_fn(parse_bytes)


def test_unboxed_vcomplex_arithmetic_and_return():
    _require_fork()

    def complex_work(n):
        acc = complex(0.0, 0.0)
        c = 0.25 - 0.5j
        for i in range(n):
            z = complex(float(i) * 0.01, -0.1)
            z = z * z + c - (-c)
            if z and z != 0j:
                acc = acc + z
        return acc.real + acc.imag, acc

    for _ in range(20):
        complex_work(10)

    plan = typed.Plan(complex_work)
    assert any(k == typed.VCOMPLEX for k in plan.locals.values())

    expected = complex_work(200)
    handle = typed.compile_typed(complex_work, install=True)
    assert handle is not None
    try:
        got = complex_work(200)
        assert got == expected
    finally:
        _close_fn(complex_work)


def test_zero_copy_seq_slice_iteration():
    _require_fork()

    def sum_slice(seq, a, b):
        total = 0
        for x in seq[a:b]:
            total = total + x
        return total

    data_list = list(range(100))
    data_tuple = tuple(range(100))
    for _ in range(20):
        sum_slice(data_list, 5, 20)

    expected = [
        sum_slice(data_list, 5, 95),
        sum_slice(data_tuple, 5, 95),
        sum_slice(data_list, -10, -2),
        sum_slice(data_tuple, -200, 200),
        sum_slice(data_list, 50, 10),
        sum_slice(data_list, None, 10),
        sum_slice(data_tuple, 90, None),
    ]
    handle = typed.compile_typed(sum_slice, install=True)
    assert handle is not None
    try:
        got = [
            sum_slice(data_list, 5, 95),
            sum_slice(data_tuple, 5, 95),
            sum_slice(data_list, -10, -2),
            sum_slice(data_tuple, -200, 200),
            sum_slice(data_list, 50, 10),
            sum_slice(data_list, None, 10),
            sum_slice(data_tuple, 90, None),
        ]
        assert got == expected
        # Mid-loop deopt must materialize the remaining slice iterator accurately.
        mixed = [1, 2, 3, 4.5, 5, 6]
        assert sum_slice(mixed, 1, 5) == 2 + 3 + 4.5 + 5
    finally:
        _close_fn(sum_slice)

    # List mutation during slice iteration must still preserve snapshot semantics.
    def sum_while_mutating(seq):
        total = 0
        for x in seq[1:-1]:
            seq[2] = 999
            total = total + x
        return total

    for _ in range(20):
        sum_while_mutating([10, 20, 30, 40, 50])

    s_expected = sum_while_mutating([10, 20, 30, 40, 50])
    h2 = typed.compile_typed(sum_while_mutating, install=True)
    assert h2 is not None
    try:
        arr = [10, 20, 30, 40, 50]
        assert sum_while_mutating(arr) == s_expected == 20 + 30 + 40
        assert arr[2] == 999
    finally:
        _close_fn(sum_while_mutating)


def _vntup_step(x, y):
    return x + 1, y * 1.5 + 0.25


def test_virtual_ntuples_multi_return_and_indexing():
    _require_fork()

    def run_steps(n):
        x = 0
        y = 1.0
        for _ in range(n):
            x, y = _vntup_step(x, y)
            pair = (x, y)
            y = pair[1] - 0.1
            x = pair[0] + 1
        return x, y

    for _ in range(20):
        run_steps(5)

    plan = typed.Plan(run_steps)
    assert any(k == typed.VNTUP for k in plan.values.values())
    assert any(k == typed.VNTUP for k in plan.locals.values())

    expected = run_steps(40)
    handle = typed.compile_typed(run_steps, install=True)
    assert handle is not None
    try:
        assert run_steps(40) == expected
    finally:
        _close_fn(run_steps)


def test_const_slice_vseq_slice_iter():
    _require_fork()

    def sum_const_slice(seq):
        total = 0
        for x in seq[:50]:
            total = total + x
        return total

    tup = tuple(range(100))
    lst = list(range(100))
    for _ in range(20):
        sum_const_slice(tup)
        sum_const_slice(lst)

    plan = typed.Plan(sum_const_slice)
    assert plan.seq_const_slices
    assert not plan.generic

    expected = sum(range(50))
    handle = typed.compile_typed(sum_const_slice, install=True)
    assert handle is not None
    try:
        assert sum_const_slice(tup) == expected
        assert sum_const_slice(lst) == expected
        assert sum_const_slice(()) == 0
        assert sum_const_slice([1, 2, 3, 4, 5]) == 15
    finally:
        _close_fn(sum_const_slice)


@dataclass(slots=True)
class _VObjVec2:
    x: float
    y: float


class _VObjPt:
    __slots__ = ('a', 'b')
    def __init__(self, a, b):
        self.a = a
        self.b = b


def _vobj_make_pt(i):
    return _VObjPt(i + 1, i * 2)


def test_virtual_slotted_objects_scalar_replacement():
    _require_fork()

    def sim_vec(n):
        p = _VObjVec2(0.0, 1.0)
        acc = 0.0
        for i in range(n):
            q = _VObjVec2(p.x + 0.5, p.y * 1.01)
            pt = _vobj_make_pt(i)
            acc = acc + q.x + q.y + pt.a + pt.b
            p = q
        return _VObjVec2(p.x, acc)

    for _ in range(20):
        sim_vec(5)

    plan = typed.Plan(sim_vec)
    assert any(k == typed.VOBJ for k in plan.values.values())
    assert any(k == typed.VOBJ for k in plan.locals.values())
    assert not plan.generic

    expected = sim_vec(50)
    handle = typed.compile_typed(sim_vec, install=True)
    assert handle is not None
    try:
        res = sim_vec(50)
        assert type(res) is _VObjVec2
        assert res == expected

        # Monkey-patching __init__ must deopt cleanly and run the new __init__.
        orig_init = _VObjVec2.__init__
        try:
            def _patched_init(self, x, y):
                self.x = x + 100.0
                self.y = y
            _VObjVec2.__init__ = _patched_init
            patched = sim_vec(3)
            assert patched.x > 100.0
        finally:
            _VObjVec2.__init__ = orig_init
    finally:
        _close_fn(sim_vec)

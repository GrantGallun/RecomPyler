"""Differential tests of the Windows x64 Tier-0 register stencils."""
import ctypes
import random
import struct
from contextlib import contextmanager

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@pytest.fixture
def backend(monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    return adapter, st


@contextmanager
def installed(handle):
    try:
        yield handle.owner
    finally:
        handle.close()


@pytest.mark.parametrize("expression", ["term(i)", "lib.term(i)"])
def test_imported_scalar_helper_uses_live_binding_and_code(backend, expression):
    from types import ModuleType
    adapter, st = backend
    lib = ModuleType("operations")
    exec("def term(i): return i * 3 + 2", vars(lib))
    scope = dict(lib=lib, term=lib.term)
    exec(f"def total(n):\n    s=0\n    for i in range(n):\n        s+={expression}\n    return s", scope)
    total = scope["total"]
    expected = total(513)
    spec = st.compile_stencil(total)
    assert spec is not None
    with installed(adapter.install_stencil(total, *spec)) as owner:
        assert total(513) == expected and owner.hits == 1
        saved = lib.term.__code__
        import sys
        mon = sys.monitoring
        events = []
        tool = next(i for i in (3, 4) if mon.get_tool(i) is None)
        mon.use_tool_id(tool, "observe imported function")
        try:
            mon.register_callback(tool, mon.events.PY_START, lambda code, pc: events.append(code))
            mon.set_local_events(tool, saved, mon.events.PY_START)
            assert total(3) == 15 and events == [saved] * 3
            assert owner.hits == 1
        finally:
            mon.set_local_events(tool, saved, 0)
            mon.clear_tool_id(tool)
            mon.free_tool_id(tool)
        lib.term.__code__ = (lambda x: 9).__code__
        assert total(513) == 9 * 513 and owner.hits == 1
        lib.term.__code__ = saved
        assert total(513) == expected and owner.hits == 2
        if expression.startswith("lib."):
            lib.term = lambda x: 4
        else:
            scope["term"] = lambda x: 4
        assert total(513) == 4 * 513 and owner.hits == 2


def test_foreign_globals_are_guarded_at_each_call(backend, monkeypatch):
    from types import ModuleType
    import sys
    adapter, st = backend
    lib = ModuleType("foreign_math")
    monkeypatch.setitem(sys.modules, lib.__name__, lib)
    exec("""
scale = 3
def factor(i): return scale * i
def term(i, bias=5): return factor(i) + bias
""", vars(lib))
    scope = dict(term=lib.term, scale=77, factor=lambda x: -1)
    exec("def total(n):\n    s=0\n    for i in range(n): s+=term(i)\n    return s", scope)
    total = scope["total"]
    spec = st.compile_stencil(total)
    assert spec is not None
    with installed(adapter.install_stencil(total, *spec)) as owner:
        assert total(31) == 1550 and owner.hits == 1
        lib.scale = 4
        assert total(31) == 2015 and owner.hits == 1
        lib.scale = 3
        lib.term.__defaults__ = (6,)
        assert total(31) == 1581 and owner.hits == 1
        lib.factor = lambda i: 0
        assert total(31) == 186 and owner.hits == 1
    with pytest.raises(ValueError, match="stale linked"):
        adapter.install_stencil(total, *spec)


def test_control_flow_and_opt_out(backend, monkeypatch):
    adapter, st = backend

    def branch(x, y):
        if x > 0:
            y = x * y + 5
        return (y - x) * 3

    args = [(-7, 3), (0, -4), (2, 5)]
    ref = [branch(*a) for a in args]
    spec = st.compile_stencil(branch)
    for flag in ("0", "1"):
        monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", flag)
        with installed(adapter.install_stencil(branch, *spec)) as owner:
            groups, ops, reads, writes, saved = owner.fusion
            if flag == "1":
                assert groups == 2 and ops >= 4 and min(reads, writes, saved) > 0
            else:
                assert owner.fusion == (0,) * 5
            assert [branch(*a) for a in args] == ref
            assert owner.hits == len(args)


@pytest.mark.parametrize("fn, args", [
    (lambda x, y: (x + y) - y, (2**63 - 1, 1)),
    (lambda x, y: (x - y) + y, (-2**63, 1)),
    (lambda x, y: x * y + 1, (2**62, 2)),
    (lambda x, y: -x - y, (-2**63, 1)),
])
def test_intermediate_overflow_declines(backend, fn, args):
    adapter, st = backend
    ref = fn(*args)
    with installed(adapter.install_stencil(fn, *st.compile_stencil(fn))) as owner:
        assert owner.fusion[0] == 1
        assert fn(*args) == ref and owner.hits == 0


@pytest.mark.parametrize("divisor", [1, 2, 8, 1 << 31, 1 << 62, 3, -2, 0])
def test_integer_divisor_lowering(backend, monkeypatch, divisor):
    adapter, st = backend
    ns = {}
    exec(f"def calc(x): return x // {divisor}, x % {divisor}", ns)
    calc = ns["calc"]
    cases = [-(1 << 63), -97, -2, -1, 0, 1, 17, (1 << 63) - 1]
    ref = [calc(x) for x in cases] if divisor else None
    spec = st.compile_stencil(calc)
    ops = {row[0] for row in spec[2]}
    if divisor > 0 and divisor.bit_count() == 1:
        assert {st.ST_IRSHIFT, st.ST_IAND} <= ops
        assert not {st.ST_IFLOORDIV, st.ST_IMOD} & ops
    else:
        assert {st.ST_IFLOORDIV, st.ST_IMOD} <= ops
    for enabled in ("0", "1"):
        monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", enabled)
        with installed(adapter.install_stencil(calc, *spec)) as owner:
            if divisor:
                assert [calc(x) for x in cases] == ref
                assert owner.hits == len(cases)
            else:
                with pytest.raises(ZeroDivisionError):
                    calc(-1)
                assert owner.hits == 0


def test_fused_variable_shift_guards(backend):
    adapter, st = backend

    def calc(x, n):
        return ((x - 1) >> (n + 1)) ^ 7

    # n+1 crosses the signed word width and the x86 masked count boundary.
    cases = [(x, n) for x in (-9001, 1, 2**63-1)
             for n in (-1, 0, 1, 61, 62, 63, 64, 127, 2**32, 2**63-2)]
    cases.extend([(-13, 63), (42, 2**32)])
    ref = [calc(*args) for args in cases]
    with installed(adapter.install_stencil(calc, *st.compile_stencil(calc))) as owner:
        assert owner.fusion[1] >= 4
        assert [calc(*args) for args in cases] == ref
        assert owner.hits == len(cases)
        with pytest.raises(ValueError, match="negative shift"):
            calc(1, -2)
        with pytest.raises(ValueError, match="negative shift"):
            calc(2, -(2**63))
        # The count expression itself overflows a signed word. Replay it.
        assert calc(-13, 2**63-1) == -8
        assert owner.hits == len(cases)


def test_fp_and_division_guard(backend):
    adapter, st = backend

    def calc(x, y):
        return (x * 1.5 + y) / (y * 0.5)

    nan = struct.unpack("!d", bytes.fromhex("7ff8000000000042"))[0]
    cases = [(0., 2.), (-0., -1.), (1e-310, 2e-310), (nan, 1.), (1., nan),
             (float("inf"), -1.), (1., float("inf")), (1.125, -3.7)]
    ref = [struct.pack("d", calc(*args)) for args in cases]
    spec = st.compile_stencil(calc, arg_kinds=(st.ST_ARG_F64,) * 2)
    with installed(adapter.install_stencil(calc, *spec)) as owner:
        assert owner.fusion[0] == 1
        assert [struct.pack("d", calc(*args)) for args in cases] == ref
        for d in (0., -0., 5e-324):
            with pytest.raises(ZeroDivisionError):
                calc(1., d)
        assert owner.hits == len(cases)


def test_conversions_and_rounding(backend):
    adapter, st = backend

    def calc(x):
        return (x * 1.5 + 1.5) / 2.

    cases = [2**53 + 3, 2**63 - 1, -2**63, -1, 0, 3]
    ref = [calc(x) for x in cases]
    spec = st.compile_stencil(calc, arg_kinds=(st.ST_ARG_I64,))
    with installed(adapter.install_stencil(calc, *spec)) as owner:
        assert owner.fusion[0] == 1
        assert [calc(x) for x in cases] == ref and owner.hits == len(cases)


def test_backedge_keeps_live_outs(backend):
    adapter, st = backend

    def reduction(n):
        total = 0
        for i in range(n):
            total += (i * 3 + 7) % 97
        return total, i

    ref = reduction(3000)
    loops = st.compile_range_regions(reduction)
    with installed(adapter.install_listcomp_loops(reduction, loops)) as owner:
        assert owner.fusion[0] > 0
        assert reduction(3000) == ref and owner.hits == 1 and not owner.closed_forms


def test_partial_resume_keeps_original_stencils(backend):
    adapter, st = backend

    def append(xs, n):
        for i in range(n):
            xs.append(i * 3 + 5)
        return n

    spec = st.compile_stencil(append, arg_kinds=(st.ST_ARG_PY_LIST, st.ST_ARG_I64))
    assert spec[-1][-1]  # partial resume points after visible side effects
    values = []
    with installed(adapter.install_stencil(append, *spec)) as owner:
        assert not owner.fusion[0]
        assert append(values, 100) == 100
        assert owner.hits == 1
    assert values == [i * 3 + 5 for i in range(100)]


@pytest.mark.parametrize("float_data", [False, True])
def test_forwarded_index_and_bounds(backend, float_data):
    adapter, st = backend

    def indexed(xs, i):
        j = i - 1
        return xs[j] * 3 + xs[i]

    kind = st.ST_ARG_F64_SEQ_RO if float_data else st.ST_ARG_I64_SEQ_RO
    values = [2.5, -0.5, 17.0] if float_data else [2, -1, 17]
    spec = st.compile_stencil(indexed, arg_kinds=(kind, st.ST_ARG_I64))
    cases = [-2, -1, 0, 1, 2]
    ref = [indexed(values, i) for i in cases]
    with installed(adapter.install_stencil(indexed, *spec)) as owner:
        assert owner.fusion[1] >= 4
        assert [indexed(values, i) for i in cases] == ref
        for i in (-3, 3, -2**63, 2**63 - 1):
            with pytest.raises(IndexError):
                indexed(values, i)
        with pytest.raises(IndexError):
            indexed([], 0)
        assert owner.hits == len(cases)


def test_field_forwarding_and_write_barrier(backend):
    adapter, st = backend

    class Point:
        def __init__(self):
            self.x, self.y = 1.25, -2.5

    def move(points):
        total = 0.0
        for point in points:
            point.x = point.x * 2.0 + point.y
            total += point.x * point.x + point.y * point.y
        return total

    values = [Point() for _ in range(20)]
    with installed(adapter.install_stencil(move, *st.compile_stencil(move))) as owner:
        assert move(values) == 125.0
        assert owner.hits == 1 and owner.fusion[1] >= 8
    assert all(point.x == 0.0 for point in values)

    class Slotted:
        __slots__ = ("x", "y")

    point = Slotted()
    point.x, point.y = 1.25, -2.5
    with installed(adapter.install_stencil(move, *st.compile_stencil(move))) as owner:
        assert move([point]) == 6.25 and point.x == 0.0
        assert owner.hits == 0  # descriptor writes stay in Python


@pytest.mark.parametrize("fusion", ["0", "1"])
def test_record_writes_respect_executed_stores_and_identity(backend, monkeypatch, fusion):
    adapter, st = backend
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", fusion)

    class Point:
        def __init__(self, x, y):
            self.x = x
            self.y = y

    def move(points):
        for p in points:
            if p.x > 0.0:
                p.x = p.x + 0.0
            else:
                p.y = p.y + 2.0

    values = [Point(float(i), float(i + 42)) for i in range(-7, 8)]
    saved = [(p.x, p.y) for p in values]
    spec = st.compile_stencil(move, require_loop=True, arg0=values)
    assert spec is not None
    with installed(adapter.install_stencil(move, *spec)) as owner:
        move(values)
        assert owner.hits == 1
        for p, (x, y) in zip(values, saved):
            assert p.x == x and p.y == (y if x > 0 else y + 2)
            assert (p.x is x) == (x <= 0)
            assert (p.y is y) == (x > 0)
        move([values[0], values[0]])
        assert owner.hits == 1 and values[0].y == saved[0][1] + 6
    stale = list(spec[5])
    stale[2] &= ~(1 << 31)
    with pytest.raises(ValueError, match="store markers"):
        adapter.install_stencil(move, *spec[:5], tuple(stale))


def test_record_updates_restart_before_publishing_any_write(backend):
    adapter, st = backend

    class Point:
        def __init__(self, y):
            self.x = 12.0
            self.y = y

    def scale(points):
        for p in points:
            p.x = p.x / p.y

    points = [Point(3.0), Point(2.0), Point(0.0)]
    spec = st.compile_stencil(scale, require_loop=True, arg0=points)
    with installed(adapter.install_stencil(scale, *spec)) as owner:
        with pytest.raises(ZeroDivisionError):
            scale(points)
        assert owner.hits == 0
        assert [p.x for p in points] == [4.0, 6.0, 12.0]
        points[-1].y = 4.0
        scale(points)
        assert owner.hits == 1
        assert [p.x for p in points] == [4.0 / 3.0, 3.0, 3.0]


@pytest.mark.parametrize("statement", ["p.x = p.y", "p.x = 3", "p.x = 4.25",
                                       "v = p.y + 1.0; p.x = v; p.y = v"])
def test_unboxed_record_store_requires_fresh_float(backend, statement):
    _, st = backend
    ns = {}
    exec(f"def update(points):\n    for p in points:\n        {statement}", ns)
    assert st.compile_stencil(ns["update"], require_loop=True) is None


def test_register_loop_entries_and_exit(backend):
    adapter, st = backend

    def compute(n, m):
        x = 3
        for i in range(n):
            x = (x * 13 + i) & 0xffffffff
        for j in range(m):
            x += j * 7 + 1
        return x

    cases = [(n, m) for n in (-4, 0, 1, 19, 2500) for m in (0, 1, 10)]
    ref = [compute(*case) for case in cases]
    with installed(adapter.install_stencil(compute, *st.compile_stencil(compute))) as owner:
        assert owner.carried_loops == 2
        assert [compute(*case) for case in cases] == ref
        assert owner.hits == len(cases)


def test_register_loop_declines_on_late_failure(backend):
    adapter, st = backend

    def product(n):
        x = 1
        for i in range(n):
            x *= i + 1
        return x

    def reciprocal(xs):
        x = 0.0
        for i in range(len(xs)):
            x += 1.0 / xs[i]
        return x

    ref = product(50)
    with installed(adapter.install_stencil(product, *st.compile_stencil(product))) as owner:
        assert owner.carried_loops == 1
        assert product(50) == ref and owner.hits == 0
    with installed(adapter.install_stencil(reciprocal, *st.compile_stencil(reciprocal))) as owner:
        assert owner.carried_loops == 1
        assert reciprocal([0.5, 1.0, -2.0]) == 2.5
        with pytest.raises(ZeroDivisionError):
            reciprocal([0.5, 1.0, -0.0])
        assert owner.hits == 1


def test_ranged_branches_stay_outside_register_loop(backend):
    adapter, st = backend

    def branched(n):
        total = 0
        for i in range(n):
            if i & 1:
                total += i * 2
        return total

    with installed(adapter.install_stencil(branched, *st.compile_stencil(branched))) as owner:
        assert branched(10) == 50
        assert owner.hits == 1 and owner.carried_loops == 0


@pytest.mark.parametrize("floating", [False, True])
def test_generated_loop_expressions(backend, floating):
    """Vary index placement, operand order, live ranges and trip counts."""
    adapter, st = backend
    rng = random.Random(330123)
    kind = st.ST_ARG_F64_SEQ_RO if floating else st.ST_ARG_I64_SEQ_RO
    ops = "+-*" if floating else "+-*^|&"
    literals = ("0.75", "1.25") if floating else ("13", "17")
    carried = 0
    for _ in range(240):
        expr = "a"
        for _ in range(rng.randrange(1, 7)):
            op = rng.choice(ops)
            val = rng.choice(("data[i]", "data[-1]", "a", *literals, "i"))
            left, right = (val, expr) if rng.randrange(2) else (expr, val)
            expr = f"({left} {op} {right})"
            if not floating:
                expr = f"({expr} & 0xffffff)"
        ns = {}
        exec(f"def calc(data, n):\n    a = {0.35 if floating else 17}\n"
             f"    for i in range(n):\n        a = {expr}\n    return a", ns)
        fn = ns["calc"]
        data = [rng.random() if floating else rng.randrange(-32768, 32768) for _ in range(12)]

        def evaluate(n):
            try:
                value = fn(data, n)
                return struct.pack("d", value) if floating else value
            except IndexError as error:
                return error.args

        cases = (-1, 0, 1, 2, 8, 12, 13)
        expected = [evaluate(n) for n in cases]
        spec = st.compile_stencil(fn, arg_kinds=(kind, st.ST_ARG_I64))
        with installed(adapter.install_stencil(fn, *spec)) as owner:
            assert [evaluate(n) for n in cases] == expected, expr
            assert owner.hits >= len(cases) - 1
            carried += owner.carried_loops
    assert carried > 180


def test_generated_slot_programs(backend, monkeypatch):
    """Cross 24-op windows, disp8 boundaries and four-register pressure limits."""
    adapter, st = backend

    def stub(x, y, z):
        return x

    rng = random.Random(137)
    base = st.compile_stencil(stub, arg_kinds=(st.ST_ARG_I64,) * 3)
    ops = [st.ST_IADD, st.ST_ISUB, st.ST_IXOR, st.ST_IOR, st.ST_IAND,
           st.ST_INEG, st.ST_MOV, st.ST_IADD_MASK, st.ST_ISUB_MASK,
           st.ST_IMUL_MASK, st.ST_IMUL_ADD_MASK, st.ST_IMUL_SUB_MASK]
    inputs = [(1, 17, 255), (-2, 13, 1023), (1025, -19, 65535)]
    fused = 0
    for _ in range(128):
        slots = [0, 8, 16, 128, 136, 144, 152, 160]
        program = [(st.ST_MOV, 0, 0, d, 0, 0) for d in slots[3:]]
        for _ in range(48):
            a, b, c, d = rng.choices(slots, k=4)
            op = rng.choice(ops)
            # Keep the mask a nonnegative input to bound the products.
            program.append((op, a, b, 128 if d == 16 else d, (16 << 32) | c, 0))
        program.extend((st.ST_IXOR, 0, b, 0, 0, 0) for b in slots[1:])
        program.append((st.ST_RET_I64, 0, 0, 0, 0, 0))
        spec = (base[0], 21, tuple(program), *base[3:])
        values = []
        for flag in ("0", "1"):
            monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", flag)
            with installed(adapter.install_stencil(stub, *spec)) as owner:
                values.append([stub(*args) for args in inputs])
                assert owner.hits == len(inputs)
                fused += owner.fusion[0]
        assert values[0] == values[1]
    assert fused >= 128

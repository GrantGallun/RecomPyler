"""Mixed layout dispatch must preserve the type and order of every operation."""
import ctypes
import itertools
import random
import struct

import pytest

from recompyler import _stencil_compile as st

native = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                            reason="requires patched CPython")


def dot(a, b):
    total = 0
    for x, y in zip(a, b):
        total += x * y
    return total


def blend(a, b):
    total = 0.0
    for x, y in zip(a, b):
        total += x * 0.25 + y * 1.5
    return total


def indexed(a, b):
    total = 0.0
    for i in range(len(a)):
        total += a[i] * 0.25 + b[i] * 1.5
    return total


def scale(k, xs):
    total = 0.0
    for x in xs:
        total += k * x
    return total


def three(a, b, c):
    total = 0
    for x, y, z in zip(a, b, c):
        total += (x + y) * z
    return total


def observe(fn, args):
    try:
        value = fn(*args)
    except Exception as exc:
        return type(exc), str(exc)
    return type(value), struct.pack("d", value) if type(value) is float else value


def check(fn, cases, required):
    from _recompyler_adapter import adapter
    expected = [observe(fn, args) for args in cases]
    spec = st.compile_stencil(fn, arg0=cases[0][0])
    assert spec
    handle = st.install_numeric_variants(adapter, fn, spec)
    try:
        for i, args in enumerate(cases):
            before = handle.owner.hits
            assert observe(fn, args) == expected[i], args
            if i < required:
                assert handle.owner.hits == before + 1, args
    finally:
        handle.close()


@native
@pytest.mark.parametrize("fn", [dot, blend, indexed, three])
@pytest.mark.parametrize("reverse", [False, True])
def test_independent_signatures(fn, reverse):
    choices = ([2, -3, 1], (0.25, -2.5, -0.0))
    cases = list(itertools.product(choices, repeat=fn.__code__.co_argcount))
    if reverse:
        cases.reverse()
    check(fn, cases, len(cases))


@native
def test_scalar_and_sequence_dispatch():
    cases = list(itertools.product([2, 0.125], [[2, 3], [-0.25, -4.5]]))
    cases.extend([(0.125, [2, 3.5, 0]), (0.125, [2.0, 3, 0.0])])
    check(scale, cases, len(cases))


@native
@pytest.mark.parametrize("fn", [blend, indexed])
def test_float_only_uses_accept_heterogeneous_columns(fn):
    cases = [([1, 2.0, 3], (4., 5, -3.0)), ([1.5, 2], [1, 2.5]),
             ([2**54 + 3, 0.5], [7, 1.]), ([-0., 1., -0.], [-0., 1, 2.])]
    check(fn, cases, len(cases))


@native
@pytest.mark.parametrize("fn", [blend, indexed])
def test_mixed_sequence_aliases_rebind_on_each_call(fn):
    shared = [1, -0., 2**54 + 3, 0.125]
    frozen = tuple(shared)
    other = [0.25, -7, 1.5, 0]
    cases = [(shared, shared), (shared, other), (frozen, frozen), (other, other)]
    check(fn, cases, len(cases))


@native
@pytest.mark.parametrize("fn", [dot, blend, indexed, scale, three])
def test_exactness_and_fallback(fn):
    class Custom(int):
        def __mul__(self, other):
            return 39
    class Items(list):
        def __iter__(self):
            return iter([91.0])

    rng = random.Random(303)
    numbers = [0, 1, -0., 1.25, 2**53 + 1, -(2**53), 2**62, 2**100, 1e-100, 1e100]
    cases = [(2, [3, 5])] if fn is scale else [([1, 2],) * fn.__code__.co_argcount]
    for _ in range(150):
        values = [rng.choice(numbers) for _ in range(15)]
        cols = [values[:rng.randrange(6)], values[6:6+rng.randrange(6)], values[11:]]
        if fn is scale:
            cols[0] = rng.choice(numbers)
        cases.append(tuple(cols[:fn.__code__.co_argcount]))
    for bad in (Items([1, 3]), [None], [True], [Custom(3)], [2**10000], []):
        args = list(cases[0])
        args[-1] = bad
        cases.append(tuple(args))
    check(fn, cases, 1)


@native
def test_late_mixed_values_refine_before_execution():
    a = [1] * 1024
    b = [2.] * 1024
    a[911], b[17] = 2.5, 4
    check(blend, [(a, b), (b, a), (a, a), (tuple(b), tuple(a))], 4)
    check(dot, [(a, [2.] * len(a)), ([2.] * len(a), a)], 2)


@pytest.mark.parametrize("seed", [[1], [1.0]])
def test_proven_numeric_layout_precedes_speculative_float_packing(seed):
    spec = st.compile_stencil(indexed, arg0=seed)
    variants = st._numeric_layouts(indexed, spec, st._numeric_signature(spec), None)
    layouts = [tuple(k for _, k, _ in v[0]) for v in variants]
    integers = layouts.index((st.ST_ARG_I64_SEQ_RO,) * 2)
    numeric = layouts.index((st.ST_ARG_NUMERIC_SEQ_RO,) * 2)
    assert integers < numeric
    for kinds in itertools.product((st.ST_ARG_I64_SEQ_RO, st.ST_ARG_F64_SEQ_RO), repeat=2):
        if st.ST_ARG_F64_SEQ_RO in kinds:
            assert numeric < layouts.index(kinds)


@native
def test_numeric_layout_rechecks_positions_and_values():
    from _recompyler_adapter import adapter

    values = [1.0] * 256
    spec = st.compile_stencil(indexed, arg0=values)
    handle = st.install_numeric_variants(adapter, indexed, spec)
    try:
        for n, pos, other in [(256, 243, 2), (256, 243, 2), (3, 1, -0.5),
                              (256, 73, 5), (256, 243, 1.5), (64, 51, 7)]:
            values[:] = [1.0] * n
            values[pos] = other
            expected = sum(x * 0.25 + x * 1.5 for x in values)
            assert indexed(values, values) == expected
        assert handle.owner.hits == 6
        values[51] = None
        with pytest.raises(TypeError):
            indexed(values, values)
        assert handle.owner.hits == 6
    finally:
        handle.close()


@native
def test_installer_checks_argument_roles_and_variant_limit():
    from _recompyler_adapter import adapter
    spec = st.compile_stencil(dot, arg0=[1])
    integer = (dot, *spec)
    scalar = (dot, ((0, st.ST_ARG_I64, 0), spec[0][1]), *spec[1:])
    for bad in ((integer,), (integer, integer), (integer, scalar), (integer,) * 9):
        with pytest.raises(ValueError):
            adapter.install_stencil_variants(*bad)
    assert dot([1], [2]) == 2


@native
def test_fixed_context_does_not_consume_numeric_layout_budget():
    class Context:
        def __getattr__(self, name):
            raise AssertionError(name)

        def score(self, a, b):
            total = 0
            for x, y in zip(a, b):
                total += x * y
            return total

    cases = [(Context(), [1, 2], [3., 4.]), (None, [1.5, 4.], [3, 4]),
             (5, [1, 2], [3, 4]), (Context(), [1, 2.5], [3., 4.])]
    check(Context.score, cases, len(cases))


@native
def test_broad_layout_keeps_coverage_when_table_is_full():
    def linear(a, b, c):
        total = 0.0
        for x, y, z in zip(a, b, c):
            total += x * 0.25 + y * 0.5 + z * 1.5
        return total

    cases = list(itertools.product(([1, 2], [1.0, 2.5], [1, 2.5]), repeat=3))
    check(linear, cases, len(cases))


@native
def test_generated_arithmetic_preserves_operation_order_and_result_bits():
    """Vary both the expression and the placement of Python type changes."""
    rng = random.Random(5530)
    integers = [0, 1, 2, -3, 2**53 + 1, -(2**53), 2**62, 2**64]
    floats = [1e-100, -1e200, -0., 1.5, -9., 0.25, 2.**54]
    pools = [integers, floats, integers + floats]

    def column(pool):
        return [rng.choice(pool) for _ in range(rng.randint(1, 7))]

    cases = [(column(a), column(b)) for a, b in itertools.product(pools, repeat=2)
             for _ in range(12)]
    terms = ("x+y", "x-y", "x*y", "x/y", "x//y", "x%y", "x*x+y", "x*y+y*x",
             "(x+y)*0.25", "x*0.25 + y", "x*0.25 + y*1.25", "x * (y + 2)",
             "x - 0.0", "x + 0", "x + 1", "(x + 1) * y", "x ** 2",
             "abs(x) + y", "-x + y", "x + x*y", "y / (x * 1.25 + 1.0)",
             "x*1.25 + x*x", "float(x)*0.5 + y", "(x & 7)*y")
    for seed, term, op in itertools.product(("0", "0.0"), terms, ("+=", "-=")):
        namespace = {}
        exec(f"""def kernel(a, b):
    t = {seed}
    for x, y in zip(a, b):
        t {op} {term}
    return t
""", namespace)
        check(namespace["kernel"], cases, 0)


def test_matrix_requires_real_hits_and_the_entire_overloaded_stream():
    from tools.kernel_lab.mixed_coverage import mixed_cases, mixed_checks
    records = {}
    for name, _, expected in mixed_cases():
        row = dict(name="Context.kernel@7#1", calls=32, hits=expected)
        if name == "mixed_custom":
            row.update(name="kernel@8#1", regions=0, stream_steps=32 * 32768)
        records[name] = dict(builds=[dict(rows=[row])])
    assert all(v["passed"] for v in mixed_checks(records).values())
    records["mixed_custom"]["builds"][0]["rows"][0]["stream_steps"] -= 1
    assert not mixed_checks(records)["mixed_custom"]["passed"]
    records["mixed_custom"]["builds"][0]["rows"].clear()
    assert not mixed_checks(records)["mixed_custom"]["passed"]


@native
def test_exact_products_even_when_all_columns_change_type():
    # Losing the low bit to an early float conversion changes the first sum.
    a = [2**53 + 1, -2**53, 0.5]
    b = [3, 3, 0.25]
    assert dot(a, b) == 3.125
    late_a, late_b = [1] * 301, [3] * 301
    late_a[-9], late_b[73] = 1.5, 0.25
    cases = [(a, b), (late_a, late_b), (b, tuple(a)), (a, a),
             ([1, 2**150, 0.125], [1., 3., 4.]), ([1j, 2], [2, 3]),
             ([True, -1.0], [2, False]), (a, b[:2])]
    check(dot, cases, len(cases))
    check(three, [(a, b, a), (tuple(a), a, tuple(b)), (late_b, late_b, late_a)], 3)


@native
def test_boxed_local_survives_reuse_and_custom_multiply_runs_once():
    from _recompyler_adapter import adapter

    def accumulate(a, b):
        total = 0
        previous = 0
        for x, y in zip(a, b):
            product = x * y
            total += previous - product
            previous = product
        return total

    a, b = [1.25, 2, 3.5, 4] * 100, [2, 4.5, 3, 7] * 100
    check(accumulate, [(a, b), (b, a)], 2)
    calls = []

    class Custom(int):
        def __mul__(self, other):
            calls.append(other)
            return 91

    a[-7] = Custom(5)
    handle = st.install_numeric_variants(adapter, dot, st.compile_stencil(dot, arg0=a))
    try:
        dot(a, b)
        assert not handle.owner.hits
        assert calls == [b[-7]]
    finally:
        handle.close()


@native
@pytest.mark.parametrize("op", ["+", "-", "*", "//", "/", "%", "&", "|", "^", "<<", ">>"])
def test_projected_operators_preserve_values_and_tuple_identity(op):
    from _recompyler_adapter import adapter
    namespace = {}
    exec(f"""def combine(left, right):
    a, b = left
    c, d = right
    value = a {op} c
    return value, b, d, value
""", namespace)
    fn = namespace["combine"]
    marker = object()
    inputs = [((x, marker), (y, marker)) for x, y in
              [(2**250 + 7, 11), (-1003, 4), (True, True), (0.5, 0),
               (2 + 3j, 7), (11, -1), ("foo", "bar"), (b"x", b"y")]]
    expected = [observe(fn, args) for args in inputs]
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn, require_loop=True))
    try:
        for i, args in enumerate(inputs):
            result = observe(fn, args)
            assert result == expected[i]
            if result[0] is tuple:
                v, b, d, alias = result[1]
                assert b is d is marker and v is alias
            if i < 2:
                assert handle.owner.hits == i + 1
    finally:
        handle.close()


@native
def test_large_floor_division_prefix_bounds():
    from _recompyler_adapter import adapter

    def divide(pair):
        x, y = pair
        return x // y

    rng = random.Random(1541)
    pairs = []
    for bits in (60, 61, 89, 90, 91, 121, 250, 1024, 32001):
        for y in (1 << bits, (1 << bits) - 1, (1 << bits) + rng.getrandbits(bits)):
            for q in (0, 1, 3, 257, (1 << 30) - 1, 1 << 61):
                for offset in (-1, 0, 1, y // 2, rng.randrange(y)):
                    x = q * y + offset
                    pairs.extend(((x, y), (-x, y), (x, -y), (-x, -y)))
    handle = adapter.install_stencil(divide, *st.compile_stencil(divide, require_loop=True))
    try:
        for x, y in pairs:
            assert divide((x, y)) == x // y
        assert handle.owner.hits == len(pairs)
        with pytest.raises(ZeroDivisionError):
            divide((1 << 300, 0))
    finally:
        handle.close()


@native
def test_projection_guards_original_slots_and_restarts_on_errors():
    from _recompyler_adapter import adapter

    def ratio(scale, pair):
        a, b = pair
        return (a * scale + 3) // b

    inputs = [(2, (2**150, 3)), (0.25, (3.0, 7)), (4, (1, 0)),
              (1, (1,)), (1, (1, 2, 3)), (1, [3, 2])]
    expected = [observe(ratio, args) for args in inputs]
    handle = adapter.install_stencil(ratio, *st.compile_stencil(ratio, require_loop=True))
    try:
        for i, args in enumerate(inputs):
            assert observe(ratio, args) == expected[i]
            assert handle.owner.hits == min(i + 1, 2)
    finally:
        handle.close()


@native
def test_nonfinite_intermediate_restarts_before_nan_payload_selection():
    from _recompyler_adapter import adapter

    def combine(p, q):
        a, b = p
        c, d = q
        return a * c + b * d

    args = ((float("inf"), float("nan")), (0, -1))
    for _ in range(32):
        expected = observe(combine, args)
    handle = adapter.install_stencil(combine, *st.compile_stencil(combine, require_loop=True))
    try:
        assert observe(combine, args) == expected
        assert handle.owner.hits == 0
        assert combine((1.25, 0.5), (2, 3)) == 4.0
        assert handle.owner.hits == 1
    finally:
        handle.close()


@pytest.mark.parametrize("expression, eligible", [
    ("(y-z)*x", True), ("(x*y)+(x*z)", True), ("x*y*z", True),
    ("x*x*y*z", False), ("x/(y+z)", False), ("x*z + total", False),
    ("(x+y)*(y+z)*(x+z)", True), ("(x-y)*y*x*z", False),
])
def test_bounded_conversion_checks_every_subexpression(expression, eligible):
    from recompyler._stencil_graph import bounded_float_reduction

    ns = {}
    exec(f"""def reduce3(a, b, c):
    total = 0
    for x, y, z in zip(a, b, c):
        total += {expression}
    return total""", ns)
    code = ns["reduce3"].__code__
    ops = st._expand_bytecode(code)[0]
    assert bounded_float_reduction(ops, code.co_varnames[:3]) is eligible


@native
@pytest.mark.parametrize("expr", ["(x-y)*z", "z*y*x", "x*y+z*x"])
def test_widened_float_path_preserves_bits_and_rechecks_bounds(expr):
    from _recompyler_adapter import adapter

    ns = {}
    exec(f"""def compute(a, b, c):
    result = 0
    for x, y, z in zip(a, b, c):
        result += {expr}
    return result""", ns)
    fn = ns["compute"]
    rng = random.Random(8601)

    def column():
        return [-0.0, -65535, 65535, 0] + [rng.choice((rng.randrange(-65535, 65536),
                                                     rng.uniform(-1e8, 1e8))) for _ in range(70)]

    inputs = [(column(), tuple(column()), column()) for _ in range(60)]
    shared = column()
    inputs.append((shared, shared, shared))
    expected = [observe(fn, args) for args in inputs]
    misses = []
    for bad, pos in ((65536, -1), (-65536, 42), (2**53+1, -2), (1, 0), (None, 3)):
        cols = [column() for _ in range(3)]
        cols[1][pos] = bad
        misses.append((cols, observe(fn, cols)))
    spec = st.compile_stencil(fn, arg0=shared)
    handle = st.install_numeric_variants(adapter, fn, spec)
    try:
        assert [observe(fn, args) for args in inputs] == expected
        assert handle.owner.widened_hits == len(inputs)
        for cols, value in misses:
            assert observe(fn, cols) == value
        assert type(fn([], [], [])) is int
        assert handle.owner.widened_hits == len(inputs)
        # Re-probe a previously failed position, then change the value there.
        same, value = misses[1]
        assert observe(fn, same) == value
        assert observe(fn, same) == value
        same[1][42] = -65535
        pristine = type(fn)(fn.__code__.replace(), fn.__globals__)
        assert observe(fn, same) == observe(pristine, same)
        assert handle.owner.widened_hits == len(inputs) + 1
    finally:
        handle.close()


@native
def test_incremental_mixed_buffers_guard_type_changes():
    from _recompyler_adapter import adapter

    plain = type(indexed)(indexed.__code__.replace(), indexed.__globals__)
    a = [0.25, 3] * 700
    b = [7, -1.5] * 700
    handle = st.install_numeric_variants(adapter, indexed, st.compile_stencil(indexed, arg0=a))
    try:
        for i in range(42):
            a[500 + i] = i if i % 2 else i + 0.125
            b[-i-1] = i * -0.75
            expected = plain(a, b)
            assert indexed(a, b) == expected
        assert handle.owner.dependency_repairs > 0
        a[700] = None
        with pytest.raises(TypeError):
            indexed(a, b)
        a[700] = 2**54 + 1
        assert indexed(a, b) == plain(a, b)
    finally:
        handle.close()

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


def test_matrix_requires_real_hits_and_an_observed_fallback():
    from tools.kernel_lab.mixed_coverage import mixed_cases, mixed_checks
    records = {}
    for name, _, expected in mixed_cases():
        row = dict(name="Context.kernel@7#1", calls=32, hits=expected)
        records[name] = dict(builds=[dict(rows=[row])])
    assert all(v["passed"] for v in mixed_checks(records).values())
    records["mixed_fallback"]["builds"][0]["rows"].clear()
    assert not mixed_checks(records)["mixed_fallback"]["passed"]

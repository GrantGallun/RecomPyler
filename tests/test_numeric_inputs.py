"""Guarded argument projection, zero promotion and higher-order callbacks."""
import ctypes
import random

import pytest

from recompyler import _stencil_compile as st

native = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                            reason="requires patched CPython")


def weight(pair):
    factor, values = pair
    total = 0
    for value in values:
        total += factor * value
    return total


def offset(pair):
    k, values = pair
    total = 0
    for i, v in enumerate(values):
        total += v / (1.0 + i + k)
    return total


def integral(pair):
    factor, values = pair
    total = 0
    for value in values:
        total += factor * (value & 7)
    return total


def plain(xs):
    total = 0
    for x in xs:
        total += x
    return total


def subtract(xs):
    total = 0
    for x in xs:
        total -= x * 1.25
    return total


def zip_distance(a, b):
    out = 0
    for x, y in zip(a, b):
        delta = x - y
        out += delta * delta
    return out


def squares(n):
    s = 0
    for i in range(n):
        s += 0.25 * i * i
    return s


def outcome(fn, args):
    try:
        result = fn(*args)
    except Exception as e:
        return type(e), str(e)
    return type(result), result.hex() if type(result) is float else result


@native
@pytest.mark.parametrize("fn,args", [
    (plain, [([1., 2.],), ([],), ([-0.],), ((0.1,)*128,), ([1, 2],), ([True],)]),
    (subtract, [([2., -0.],), ([],), ([1.e80, 1.e-200],), ((2.,),)]),
    (squares, [(5,), (-1,), (0,), (1,), (10000,)]),
    (zip_distance, [([1.], [2.]), ([], [1.]), ([1.], []), ([], []),
                    ([2., 3.], [-0.]), ([1], [2])]),
    (zip_distance, [([1], [2]), ([], []), ([1, 2, 3], [0, -1])]),
])
def test_reduction_entry_types(fn, args):
    from _recompyler_adapter import adapter
    expected = [outcome(fn, a) for a in args]
    spec = st.compile_stencil(fn, arg0=args[0][0])
    assert spec
    h = adapter.install_stencil(fn, *spec)
    try:
        assert [outcome(fn, a) for a in args] == expected
        assert h.owner.hits >= 2
    finally:
        h.close()


@pytest.mark.parametrize("fn,sample,expected", [
    (weight, (0.25, [3]), st.ST_ARG_NUMERIC_SEQ_RO),
    (offset, (2, [1]), st.ST_ARG_NUMERIC_SEQ_RO),
    (integral, (0.5, [1]), st.ST_ARG_I64_SEQ_RO),
    (weight, (3, [2]), st.ST_ARG_I64_SEQ_RO),
])
def test_sequence_conversion_only_after_proof(fn, sample, expected):
    spec = st.compile_stencil(fn, arg0=sample)
    assert spec and spec[0][1] == ((0, 1, 2), expected, 1)


@native
@pytest.mark.parametrize("fn,k", [(weight, 0.125), (offset, 3), (integral, 0.25)])
def test_projection_rechecks_types_lengths_and_values(fn, k):
    from _recompyler_adapter import adapter
    class Pair(tuple):
        def __iter__(self):
            return iter((k, [77]))
    rng = random.Random(754)
    cases = [(k, [1, 2]), (k, []), (k, [True]), (k, [2**90]), (k, [1, None]),
             (k,), (k, [2], 3), [k, [4]], Pair((k, [2])), (k, [-0., 0.0])]
    for _ in range(100):
        items = [rng.choice((rng.randint(-10000, 10000), rng.uniform(-50, 50)))
                 for _ in range(rng.randrange(1, 48))]
        cases.append((k, items))
    expected = [outcome(fn, (a,)) for a in cases]
    h = adapter.install_stencil(fn, *st.compile_stencil(fn, arg0=cases[0]))
    try:
        assert [outcome(fn, (a,)) for a in cases] == expected
        assert h.owner.hits >= (1 if fn is integral else 102)
    finally:
        h.close()


def test_conditional_accumulation_and_old_value_do_not_widen():
    def conditional(xs):
        s = 0
        for x in xs:
            if x > 0:
                s += x
        return s

    def other_use(xs):
        s = 0
        for x in xs:
            s += x + (s & 1)
        return s

    for fn in (conditional, other_use):
        assert st.compile_stencil(fn, arg_kinds=[st.ST_ARG_F64_SEQ_RO]) is None


@native
def test_native_projection_validates_field_and_descriptor():
    from _recompyler_adapter import adapter
    spec = st.compile_stencil(weight, arg0=(0.25, [1]))
    for source, kind, slot in [((0, 2, 2), 0, 0), ((0, 0, 1), 1, 0),
                               ((0, -1, 2), 1, 0), ((0, 0, 2), st.ST_ARG_I64_SEQ_RW, 0),
                               ((0, 1, 2), st.ST_ARG_NUMERIC_SEQ_RO, spec[1] - 1)]:
        with pytest.raises(ValueError):
            adapter.install_stencil(weight, ((source, kind, slot),), *spec[1:])


@native
def test_direct_values_reuse_float_math_but_integer_kernels_stay_integer():
    from _recompyler_adapter import adapter

    def weighted(xs):
        total = 0
        for x in xs:
            total += x * 0.75
        return total

    cases = [[2, -5], [3., 4.], [2, 4., -0.5], [2**54 + 3], [], [True]]
    expected = [outcome(weighted, (xs,)) for xs in cases]
    spec = st.compile_stencil(weighted, arg0=cases[0])
    assert spec[0] == ((0, st.ST_ARG_NUMERIC_SEQ_RO, 0),)
    h = adapter.install_stencil(weighted, *spec)
    try:
        assert [outcome(weighted, (xs,)) for xs in cases] == expected
        assert h.owner.hits == 4
    finally:
        h.close()
    assert st.compile_stencil(plain, arg0=[1])[0][0][1] == st.ST_ARG_I64_SEQ_RO


@native
def test_tuple_projection_preserves_returned_scalar_identity():
    from _recompyler_adapter import adapter

    def select(pair):
        x, n = pair
        s = 0
        for i in range(n):
            s += i
        return x

    arg = (float("3.125"), 8)
    h = adapter.install_stencil(select, *st.compile_stencil(select, arg0=arg))
    try:
        assert select(arg) is arg[0]
        assert h.owner.hits == 1
    finally:
        h.close()


@native
def test_multiple_input_reductions_against_python():
    from _recompyler_adapter import adapter

    rng = random.Random(20261215)
    for count in (1, 2, 3):
        params = ", ".join("abc"[:count])
        variables = ", ".join("xyz"[:count])
        iterator = "a" if count == 1 else f"zip({params})"
        for op in ("+", "-", "*"):
            for expr in ("x", "x*0.5", "x*x+0.25", "0.125/x", "x+1.0", "+".join("xyz"[:count])):
                ns = {}
                exec(f"""def reduce({params}):
    s = 0
    for {variables} in {iterator}:
        s {op}= {expr}
    return s""", ns)
                fn = ns["reduce"]
                spec = st.compile_stencil(fn, arg_kinds=[st.ST_ARG_F64_SEQ_RO] * count)
                data = [tuple([rng.choice([0., -0., 2.**-600, 2.**600, rng.uniform(-10., 10.)])
                               for _ in range(rng.randint(0, 12))] for _ in range(count))
                        for _ in range(100)]
                refs = [outcome(fn, a) for a in data]
                h = adapter.install_stencil(fn, *spec)
                try:
                    assert [outcome(fn, a) for a in data] == refs
                    assert h.owner.hits
                finally:
                    h.close()


@native
@pytest.mark.parametrize("first", [[1, 2], [0.5, -2.0]])
@pytest.mark.parametrize("fn", [plain, zip_distance])
def test_alternating_numeric_entry_guards(fn, first):
    from _recompyler_adapter import adapter

    class Items(list):
        def __iter__(self):
            return iter([42.0])

    values = [first, [1, 2], (-4.0, 1.25), (1, 2, 3), [-0.0, 3.0]]
    dynamic = [[0.25, 1], [True, 1], [2**90]]
    fallback = [[1, None], Items([1])]
    def args(seq):
        return (seq,) if fn is plain else (seq, seq)

    expected = [outcome(fn, args(x)) for x in values + dynamic + fallback + [[]]]
    spec = st.compile_stencil(fn, arg0=first)
    h = st.install_numeric_variants(adapter, fn, spec)
    try:
        assert [outcome(fn, args(x)) for x in values] == expected[:len(values)]
        assert h.owner.hits == len(values)
        assert h.owner.alternate_hits == 2
        end = len(values) + len(dynamic)
        assert [outcome(fn, args(x)) for x in dynamic] == expected[len(values):end]
        assert h.owner.hits == end
        assert [outcome(fn, args(x)) for x in fallback] == expected[end:-1]
        assert h.owner.hits == end
        # The float-specialized entry may decline an empty integer seed.
        assert outcome(fn, args([])) == expected[-1]
        if fn is zip_distance:
            assert fn([1, 2], [2.5, 3.5]) == 4.5
    finally:
        h.close()
    assert [outcome(fn, args(x)) for x in values] == expected[:len(values)]


@native
def test_variant_pair_rejects_different_functions_and_identical_signatures():
    from _recompyler_adapter import adapter

    integers = st.compile_stencil(plain, arg0=[1])
    floats = st.compile_stencil(plain, arg0=[0.5])
    with pytest.raises(ValueError, match="incompatible"):
        adapter.install_stencil_pair((plain, *integers), (subtract, *floats))
    with pytest.raises(ValueError, match="incompatible"):
        adapter.install_stencil_pair((plain, *integers), (plain, *integers))
    assert plain([2, 3]) == 5

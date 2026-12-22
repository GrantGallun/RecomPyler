"""Register allocation across range backedges with multiple live values."""
from contextlib import contextmanager
import ctypes
import random
import struct

import pytest


pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@pytest.mark.parametrize("scalar", [int, float])
def test_generated_reductions_then_store(scalar):
    """Exercise invariant loads, retained values and terminal stores together."""
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    rng = random.Random(312172)
    operands = ("x[i]", "y[i]", "x[k]", "y[k]", "a", "b")

    def expr():
        return f"({rng.choice(operands)} {rng.choice('+-*')} {rng.choice(operands)})"

    ro, rw = ((st.ST_ARG_F64_SEQ_RO, st.ST_ARG_F64_SEQ_RW) if scalar is float
              else (st.ST_ARG_I64_SEQ_RO, st.ST_ARG_I64_SEQ_RW))
    for _ in range(96):
        source = f"""def combine(x, y, out, n, k):
    a = {scalar(0)}
    b = {scalar(1)}
    for i in range(n):
        a += {expr()}
        b -= {expr()}
    for i in range(n):
        out[i] = {expr()}
    return a, b
"""
        ns = {}
        exec(source, ns)
        fn = ns["combine"]
        cases = [([scalar(rng.randint(-1, 1)) for _ in range(n)],
                  [scalar(rng.randint(-1, 1)) for _ in range(n)], n, k)
                 for n, k in ((0, 7), (1, -1), (3, 1), (11, 0), (10, -1))]

        def evaluate(x, y, n, k):
            out = [scalar(0)] * n
            values = (*fn(x, y, out, n, k), *out)
            return struct.pack(f"{len(values)}d", *values) if scalar is float else values

        expected = [evaluate(*args) for args in cases]
        spec = st.compile_stencil(fn, arg_kinds=(ro, ro, rw, st.ST_ARG_I64, st.ST_ARG_I64))
        handle = adapter.install_stencil(fn, *spec)
        try:
            assert [evaluate(*args) for args in cases] == expected, source
            assert handle.owner.hits == len(cases), source
        finally:
            handle.close()


@contextmanager
def native(fn):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    handle = adapter.install_stencil(fn, *st.compile_stencil(fn))
    try:
        yield handle.owner
    finally:
        handle.close()


def test_early_definition_and_exit_writeback(monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")

    def early(n):
        a = 7
        b = 5
        for i in range(n):
            a += i
            b = a * 3
        return a, b

    sizes = [-4, 0, 1, 2, 17, 100_000]
    expected = [early(n) for n in sizes]
    with native(early) as owner:
        assert owner.carried_loops == 1
        assert [early(n) for n in sizes] == expected
        assert owner.hits == len(sizes)


def test_coupled_reductions_and_late_decline(monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")

    def coupled(n, a, b):
        for i in range(n):
            a += i
            b += a
        return a, b

    cases = [(n, 5, -17) for n in (-1, 0, 1, 2, 397)]
    expected = [coupled(*args) for args in cases]
    overflow = (20, 0, 2**63 - 100)
    big = coupled(*overflow)
    with native(coupled) as owner:
        assert owner.carried_loops == 1
        assert [coupled(*args) for args in cases] == expected
        assert coupled(*overflow) == big
        assert owner.hits == len(cases)


def test_independent_float_lanes(monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")

    def moments(n):
        a = -0.0
        b = 0.0
        for i in range(n):
            a += i * 0.25
            b += i * 0.375
        return a, b

    sizes = [-1, 0, 1, 2, 99, 2500]
    expected = [struct.pack("dd", *moments(n)) for n in sizes]
    with native(moments) as owner:
        assert owner.carried_loops == 1
        assert [struct.pack("dd", *moments(n)) for n in sizes] == expected
        assert owner.hits == len(sizes)


def test_generated_reductions(monkeypatch):
    """Vary definition order, redefinitions and dependencies on prior results."""
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    rng = random.Random(9481)
    sizes = [-2, 0, 1, 2, 3, 13, 50]
    for _ in range(120):
        lines = []
        for _ in range(rng.randrange(2, 6)):
            dst = rng.choice("ab")
            op = rng.choice(("+", "-", "^"))
            expr = rng.choice(("a", "b", "i", "a + i", "b - i", "(a ^ b) + i"))
            lines.append(f"        {dst} = ({dst} {op} ({expr})) & 0xffffff")
        ns = {}
        exec("def reduce(n):\n    a = 7\n    b = 13\n    for i in range(n):\n"
             + "\n".join(lines) + "\n    return a, b", ns)
        fn = ns["reduce"]
        expected = [fn(n) for n in sizes]
        with native(fn) as owner:
            assert [fn(n) for n in sizes] == expected, lines
            assert owner.hits == len(sizes)

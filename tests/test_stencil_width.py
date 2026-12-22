"""Adaptive range bodies and straight-line forwarding windows."""
import ctypes
import random
import struct

import pytest


pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


def make_loop(body):
    ns = {}
    exec("def kernel(n, x):\n    for i in range(n):\n"
         + "".join(f"        {line}\n" for line in body) + "    return x", ns)
    return ns["kernel"]


@pytest.mark.parametrize("steps", [11, 12, 14, 20, 27, 31, 32, 40])
@pytest.mark.parametrize("floating", [False, True])
def test_width_boundary(monkeypatch, steps, floating):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    pair = ("x += 3.125", "x *= 0.875") if floating else ("x += 5", "x ^= i")
    fn = make_loop([pair[k % 2] for k in range(steps)])
    start = -0.0 if floating else -29
    inputs = [(-2, start), (0, start), (1, start), (3, start), (2401, start)]
    encode = (lambda x: struct.pack("d", x)) if floating else int
    ref = [encode(fn(*args)) for args in inputs]
    kinds = (st.ST_ARG_I64, st.ST_ARG_F64 if floating else st.ST_ARG_I64)
    spec = st.compile_stencil(fn, arg_kinds=kinds)
    for flag in ("0", "1"):
        monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", flag)
        handle = adapter.install_stencil(fn, *spec)
        try:
            assert [encode(fn(*args)) for args in inputs] == ref
            assert handle.owner.hits == len(inputs)
            assert handle.owner.carried_loops == int(flag == "1" and steps <= 31)
            if not floating:
                assert fn(1, 2**63 - 1) > 2**63 - 1
                assert handle.owner.hits == len(inputs)
        finally:
            handle.close()


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("floating", [False, True])
def test_reload_temporary_preserves_carry(monkeypatch, wide, floating):
    """Four short-lived products compete with the incoming accumulator."""
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    body = [f"a{k} = i * {k + (1.5 if floating else 1)}" for k in range(4)]
    body += [f"x += a{k}" for k in range(4)]
    if wide:
        body += (["x *= 0.975", "x += 0.5"] if floating else ["x ^= i", "x += i"]) * 3
    fn = make_loop(body)
    start = -0.0 if floating else -37
    encode = (lambda x: struct.pack("d", x)) if floating else int
    trips = (-1, 0, 1, 2, 137, 2501)
    expected = [encode(fn(n, start)) for n in trips]
    kinds = (st.ST_ARG_I64, st.ST_ARG_F64 if floating else st.ST_ARG_I64)
    spec = st.compile_stencil(fn, arg_kinds=kinds)
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    h = adapter.install_stencil(fn, *spec)
    try:
        assert h.owner.carried_loops == 1
        assert [encode(fn(n, start)) for n in trips] == expected
        if not floating:
            # Overflow in the second iteration must restart from the inputs.
            assert fn(2, 2**63 - 1) == 2**63 + 9
        assert h.owner.hits == len(trips)
    finally:
        h.close()


@pytest.mark.parametrize("mode", ["pressure", "sparse"])
def test_unprofitable_or_overcommitted_body(monkeypatch, mode):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    if mode == "pressure":
        body = ([f"a{k} = i * {k+1}" for k in range(10)]
                + [f"x += a{k}" for k in range(10)])
    else:
        body = [f"a{k} = n" for k in range(32)] + ["x += 1"]
    fn = make_loop(body)
    ref = fn(999, 3)
    h = adapter.install_stencil(fn, *st.compile_stencil(fn))
    try:
        assert fn(999, 3) == ref
        assert h.owner.hits == 1
        assert h.owner.carried_loops == 0
    finally:
        h.close()


def test_generated_wide_definitions(monkeypatch):
    """Exercise definitions across shortened windows and repeated overwrites."""
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    def fn(x, y):
        return x

    base = st.compile_stencil(fn, arg_kinds=(st.ST_ARG_I64,) * 2)
    rng = random.Random(7259)
    for width in (24, 25, 27, 33, 55, 63, 64, 65, 93, 127):
        for depth in (1, 3, 6):
            program = [(st.ST_MOV, 0, 0, 8 * (2 + i), 0, 0) for i in range(depth)]
            for _ in range(width):
                a, b, d = (rng.randrange(depth) for _ in range(3))
                op = rng.choice((st.ST_IXOR, st.ST_IOR, st.ST_IAND))
                program.append((op, (2+a)*8, (2+b)*8 if b != a else 8, (2+d)*8, 0, 0))
            program.extend((st.ST_IXOR, 0, 8*(2+i), 0, 0, 0) for i in range(depth))
            program.append((st.ST_RET_I64, 0, 0, 0, 0, 0))
            spec = (base[0], depth+2, tuple(program), *base[3:])
            results = []
            for flag in ("0", "1"):
                monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", flag)
                h = adapter.install_stencil(fn, *spec)
                try:
                    results.append([fn(a, b) for a, b in [(-3, 18), (5, -7), (1023, 15)]])
                    assert h.owner.hits == 3
                    if depth == 1 and width == 55 and flag == "1":
                        assert h.owner.fusion[0] == 1
                finally:
                    h.close()
            assert results[0] == results[1]

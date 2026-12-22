"""Control-flow and dependency checks for local slot value numbering."""
from contextlib import contextmanager
import ctypes
import random
import struct

import pytest

from recompyler import _stencil_compile as st
from recompyler._stencil_graph import optimize, reuse_expressions


def row(op, a=0, b=0, dst=0, imm=0, target=-1):
    return [op, a, b, dst, imm, target]


def test_shared_targets_after_hoist_and_fusion():
    body = [row(st.ST_RANGE_NEXT, 0, 8, 16, target=7),
            row(st.ST_IMUL, 24, 32, 40),
            row(st.ST_IADD, 16, 40, 48),
            row(st.ST_IAND, 48, 56, 48),
            row(st.ST_IADD, 64, 48, 64),
            row(st.ST_POLL_BREAKER),
            row(st.ST_JMP, target=0),
            row(st.ST_RET_I64, 64)]
    optimize(body, budget=1, constants={56: 255})
    assert [r[0] for r in body] == [st.ST_BR_IGE, st.ST_IMUL, st.ST_RANGE_NEXT,
                                     st.ST_IADD_MASK, st.ST_IADD, st.ST_POLL_BREAKER,
                                     st.ST_JMP, st.ST_RET_I64]
    assert body[0][5] == body[2][5] == len(body) - 1
    assert body[-2][5] == 2


def test_forward_through_copy_and_preserve_destinations():
    body = [row(st.ST_IMUL, 0, 8, 16), row(st.ST_MOV, 16, 0, 24),
            row(st.ST_MOV, 32, 0, 16), row(st.ST_IMUL, 0, 8, 40)]
    reuse_expressions(body)
    assert body[-1] == row(st.ST_MOV, 24, 0, 40)


def test_load_depends_on_base_length_index_and_result():
    for dst in (0, 8, 16, 24):
        body = [row(st.ST_ARR_LOAD, 0, 16, 24), row(st.ST_MOV, 32, 0, dst),
                row(st.ST_ARR_LOAD, 0, 16, 40)]
        reuse_expressions(body)
        assert body[-1][0] == st.ST_ARR_LOAD
    body = [row(st.ST_FIELD_LOAD, 0, 0, 8, 8), row(st.ST_FIELD_LOAD, 0, 0, 16, 0),
            row(st.ST_FIELD_LOAD, 0, 0, 24, 8)]
    reuse_expressions(body)
    assert body[1][0] == st.ST_FIELD_LOAD
    assert body[2] == row(st.ST_MOV, 8, 0, 24)


@pytest.mark.parametrize("effect", [st.ST_ARR_STORE, st.ST_FIELD_STORE, st.ST_CALL_HELPER,
                                    st.ST_POLL_BREAKER, st.ST_BR_IEQ, st.ST_SET_OSR_ID])
def test_effects_break_reuse(effect):
    body = [row(st.ST_ARR_LOAD, 0, 16, 24), row(effect), row(st.ST_ARR_LOAD, 0, 16, 24)]
    reuse_expressions(body)
    assert body[-1][0] == st.ST_ARR_LOAD


def test_branch_target_starts_new_block():
    body = [row(st.ST_BR_IEQ, target=2), row(st.ST_ARR_LOAD, 0, 16, 24),
            row(st.ST_ARR_LOAD, 0, 16, 32), row(st.ST_ARR_LOAD, 0, 16, 40)]
    reuse_expressions(body)
    assert body[0][-1] == 2 and body[2][0] == st.ST_ARR_LOAD
    assert body[3] == row(st.ST_MOV, 32, 0, 40)


def test_eliminate_overwritten_chain_and_identical_copies():
    body = [row(st.ST_IAND, 0, 8, 16), row(st.ST_MOV, 16, dst=24),
            row(st.ST_IOR, 0, 8, 16), row(st.ST_MOV, 16, dst=24),
            row(st.ST_MOV, 24, dst=16), row(st.ST_MOV, 16, dst=24)]
    optimize(body)
    assert body == [row(st.ST_IOR, 0, 8, 16), row(st.ST_MOV, 16, dst=24)]


def test_remap_deleted_targets_and_preserve_incoming_values():
    body = [row(st.ST_BR_IEQ, target=2), row(st.ST_MOV, 0, dst=8),
            row(st.ST_MOV, 0, dst=8), row(st.ST_MOV, 16, dst=8),
            row(st.ST_BR_IEQ, target=6), row(st.ST_JMP, target=2)]
    optimize(body)
    # An incoming edge prevents reasoning about the previous block's copies.
    assert body == [row(st.ST_BR_IEQ, target=2), row(st.ST_MOV, 0, dst=8),
                    row(st.ST_MOV, 16, dst=8), row(st.ST_BR_IEQ, target=5),
                    row(st.ST_JMP, target=2)]


@pytest.mark.parametrize("effect", [st.ST_ARR_LOAD, st.ST_CALL_HELPER, st.ST_POLL_BREAKER,
                                    st.ST_IADD, st.ST_IFLOORDIV, st.ST_FDIV, st.ST_FSQRT,
                                    st.ST_I64_TO_F64_EXACT, st.ST_ILSHIFT, st.ST_IMUL_MASK])
def test_overwrite_must_not_erase_guard_or_its_input_state(effect):
    body = [row(st.ST_MOV, 32, dst=8), row(effect, 0, 16, 24),
            row(st.ST_MOV, 40, dst=8), row(st.ST_MOV, 48, dst=24)]
    original = body.copy()
    optimize(body)
    assert body == original


@pytest.mark.parametrize("transform", [reuse_expressions, optimize])
def test_generated_graphs_preserve_every_slot(transform):
    def evaluate(code, initial):
        values = initial.copy()
        for op, a, b, d, _, _ in code:
            x, y = values[a], values[b]
            values[d] = x + y if op == st.ST_IADD else x ^ y if op == st.ST_IXOR else x
        return values

    rng = random.Random(17)
    changed = 0
    for _ in range(250):
        initial = [rng.randint(-100, 100) for _ in range(8)]
        code = []
        for i in range(30):
            if i and rng.randrange(3) == 0:
                op, a, b = code[-1][:3]
            else:
                op = rng.choice((st.ST_MOV, st.ST_IADD, st.ST_IXOR))
                a, b = rng.randrange(8), rng.randrange(8)
            code.append(row(op, a, b, rng.randrange(8)))
        ref = evaluate(code, initial)
        original = code.copy()
        transform(code)
        changed += original != code
        assert evaluate(code, initial) == ref
    assert changed > 200


@contextmanager
def installed(fn, **kwargs):
    if not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"):
        pytest.skip("requires patched CPython")
    from _recompyler_adapter import adapter

    spec = st.compile_stencil(fn, **kwargs)
    assert spec
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner, [v[0] for v in spec[2]]
    finally:
        handle.close()


@pytest.mark.parametrize("enabled", ["0", "1"])
def test_native_overwritten_and_guarded_writes(monkeypatch, enabled):
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", enabled)

    def calc(x, y, z):
        if x:
            x = y & z
            x = y | z
        else:
            x = y // z
            x = y ^ z
        return x

    cases = [(1, -7, 3), (0, -7, 3), (1, 5, 0)]
    expected = [calc(*args) for args in cases]
    with installed(calc, arg_kinds=(st.ST_ARG_I64,) * 3) as (owner, ops):
        assert st.ST_IAND not in ops and st.ST_IFLOORDIV in ops
        assert [calc(*args) for args in cases] == expected
        with pytest.raises(ZeroDivisionError):
            calc(0, 5, 0)
        assert owner.hits == len(cases)


@pytest.mark.parametrize("enabled", ["0", "1"])
def test_native_repeated_reads_and_arithmetic(monkeypatch, enabled):
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", enabled)

    def squares(xs):
        s = 0.
        for i in range(len(xs)):
            s += xs[i] * xs[i]
        return s

    def quotients(d, n):
        s = 0
        for i in range(n):
            s += (i // d) * (i // d) + i // d
        return s

    arrays = [[], [0., -0., 2., -3., 0.25], [float("inf")]]
    expected = [squares(xs) for xs in arrays]
    with installed(squares) as (owner, ops):
        assert ops.count(st.ST_ARR_LOAD) == 1
        assert [squares(xs) for xs in arrays] == expected
        assert owner.hits == len(arrays)

    cases = [(-7, 20), (13, 100), (0, 0)]
    ref = [quotients(*args) for args in cases]
    with installed(quotients) as (owner, ops):
        assert ops.count(st.ST_IFLOORDIV) == 1
        assert [quotients(*args) for args in cases] == ref
        with pytest.raises(ZeroDivisionError):
            quotients(0, 1)
        assert owner.hits == len(cases)


def test_distant_recomputation_keeps_loop_carried(monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")

    def trial(n, x, u, v):
        for i in range(n):
            x += -i
            x += (i + u) - (i + v)
            x += -i
            x ^= i
        return x

    args = (7001, 0, 1, 2)
    expected = trial(*args)
    with installed(trial, arg_kinds=(st.ST_ARG_I64,) * 4) as (owner, ops):
        assert trial(*args) == expected and owner.hits == 1
        assert ops.count(st.ST_INEG) == 2
        assert owner.carried_loops == 1


def test_float_operands_keep_order_and_payload():
    def pair(x, y):
        return x + y, y + x

    def nan(v):
        return struct.unpack("d", struct.pack("Q", 0x7ff8000000000000 | v))[0]

    args = [(-0., -0.), (nan(1), nan(2)), (1., nan(3))]
    expected = [struct.pack("dd", *pair(*a)) for a in args]
    with installed(pair, arg_kinds=(1, 1)) as (_, ops):
        assert ops.count(st.ST_FADD) == 2
        assert [struct.pack("dd", *pair(*a)) for a in args] == expected

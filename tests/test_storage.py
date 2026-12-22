"""Raw word identity and storage forwarding on both compiler paths."""
from array import array
import ctypes
import random
import struct

import pytest

from recompyler import _stencil_compile as st
from recompyler._stencil_graph import optimize
from recompyler._stencil_ir import vector_plan


def row(op, a=0, b=0, dst=0, imm=0, target=-1):
    return [op, a, b, dst, imm, target]


def test_forward_from_live_copy_after_slot_rebinding():
    body = [row(st.ST_ARR_STORE, 0, 16, 24), row(st.ST_MOV, 24, dst=32),
            row(st.ST_MOV, 40, dst=24), row(st.ST_ARR_LOAD, 0, 16, 48)]
    optimize(body)
    assert body[-1] == row(st.ST_MOV, 32, dst=48)


def test_same_owner_fields_have_independent_versions():
    body = [row(st.ST_FIELD_STORE, 0, 16), row(st.ST_FIELD_STORE, 0, 24, imm=8),
            row(st.ST_FIELD_LOAD, 0, dst=32), row(st.ST_FIELD_LOAD, 0, dst=40, imm=8)]
    optimize(body)
    assert body[2:] == [row(st.ST_MOV, 16, dst=32), row(st.ST_MOV, 24, dst=40)]


@pytest.mark.parametrize("effect", [
    row(st.ST_ARR_STORE, 32, 16, 40), row(st.ST_ARR_STORE, 0, 40, 24),
    row(st.ST_CALL_HELPER), row(st.ST_POLL_BREAKER), row(st.ST_SET_OSR_ID),
    row(st.ST_BR_IEQ, target=2), row(st.ST_LOCAL_APPEND), row(st.ST_DIRECT_CALL),
    *(row(st.ST_MOV, 64, dst=d) for d in (0, 8, 16, 24)),
])
def test_barriers_aliases_and_overwritten_values(effect):
    body = [row(st.ST_ARR_STORE, 0, 16, 24), effect.copy(), row(st.ST_ARR_LOAD, 0, 16, 48)]
    optimize(body)
    assert body[-1][0] == st.ST_ARR_LOAD


def test_no_elision_across_trap_observer_or_branch_target():
    for middle in (row(st.ST_IFLOORDIV, 24, 40, 56), row(st.ST_ARR_LOAD, 32, 16, 56),
                   row(st.ST_POLL_BREAKER), row(st.ST_JMP, target=2)):
        body = [row(st.ST_ARR_STORE, 0, 16, 24), middle, row(st.ST_ARR_STORE, 0, 16, 40)]
        optimize(body)
        assert len(body) == 3
    body = [row(st.ST_BR_IEQ, target=2), row(st.ST_ARR_STORE, 0, 16, 24),
            row(st.ST_ARR_LOAD, 0, 16, 40)]
    optimize(body)
    assert body[-1][0] == st.ST_ARR_LOAD


def twice(data):
    for i in range(len(data)):
        data[i] += 3.
        data[i] *= 2.


def test_coalescing_exposes_ordered_vector_schedule():
    spec = st.compile_stencil(twice, arg_kinds=(st.ST_ARG_F64_SEQ_RW,))
    assert spec and vector_plan(spec)
    assert [name for name, *_ in vector_plan(spec)[0]] == ["add", "multiply"]
    assert sum(r[0] == st.ST_ARR_STORE for r in spec[2]) == 1
    assert sum(r[0] == st.ST_ARR_LOAD for r in spec[2]) == 1


native = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                            reason="requires patched CPython")


@native
@pytest.mark.parametrize("simd", ["0", "1"])
def test_two_updates_commit_once_in_order(monkeypatch, simd):
    from _recompyler_adapter import adapter
    monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", simd)
    data = array("d", [-3., -0., 0., 0.25, 7.] * 4001)
    expected = data[:]
    twice(expected)
    spec = st.compile_stencil(twice, arg_kinds=(st.ST_ARG_F64_SEQ_RW,))
    handle = adapter.install_stencil(twice, *spec)
    try:
        twice(data)
        assert data.tobytes() == expected.tobytes()
        assert handle.owner.hits == 1
        assert handle.owner.simd_hits == int(simd)
    finally:
        handle.close()


@native
def test_negative_index_and_bit_preservation():
    from _recompyler_adapter import adapter

    def read_back(data, index, x):
        data[index] = x
        return data[index]

    kinds = (st.ST_ARG_F64_SEQ_RW, st.ST_ARG_I64, st.ST_ARG_F64)
    spec = st.compile_stencil(read_back, arg_kinds=kinds)
    assert spec and all(row[0] != st.ST_ARR_LOAD for row in spec[2])
    handle = adapter.install_stencil(read_back, *spec)
    try:
        data = array("d", [1., 2.])
        for i, bits in ((-2, 1 << 63), (-1, 0x7ff8000000000012)):
            x = struct.unpack("d", struct.pack("Q", bits))[0]
            assert struct.pack("d", read_back(data, i, x)) == struct.pack("Q", bits)
            assert struct.pack("d", data[i]) == struct.pack("Q", bits)
        assert handle.owner.hits == 2
        for i in (-3, 2):
            with pytest.raises(IndexError):
                read_back(data, i, 1.)
    finally:
        handle.close()


@native
def test_trap_between_stores_keeps_partial_python_write():
    from _recompyler_adapter import adapter

    def divide(data, index, d):
        data[index] = 8
        data[index] = data[index] // d
        return data[index]

    spec = st.compile_stencil(divide, arg_kinds=(st.ST_ARG_I64_SEQ_RW, st.ST_ARG_I64, st.ST_ARG_I64))
    assert spec and sum(r[0] == st.ST_ARR_STORE for r in spec[2]) == 2
    handle = adapter.install_stencil(divide, *spec)
    try:
        data = array("q", [0])
        assert divide(data, 0, 2) == 4 and handle.owner.hits == 1
        with pytest.raises(ZeroDivisionError):
            divide(data, 0, 0)
        assert data[0] == 8
    finally:
        handle.close()


@native
def test_inference_recovers_writable_buffer_and_declines_boxed_list():
    from _recompyler_adapter import adapter
    spec = st.compile_stencil(twice)
    assert spec and spec[0] == ((0, st.ST_ARG_F64_SEQ_RW, 0),)
    assert spec[3] & st.ST_GUARD_DISJOINT
    handle = adapter.install_stencil(twice, *spec)
    try:
        data = array("d", [0.5] * 9000)
        twice(data)
        assert data == array("d", [7.] * 9000)
        assert handle.owner.hits == handle.owner.simd_hits == 1
        boxed = [1., 2.]
        twice(boxed)
        assert boxed == [8., 10.] and handle.owner.hits == 1
    finally:
        handle.close()


@native
def test_stack_origins_distinguish_destination_from_source_and_index():
    from _recompyler_adapter import adapter

    def update(dst, src, i):
        dst[i] += src[i] * 0.5
        return dst[i]

    spec = st.compile_stencil(update)
    assert spec and [arg[1] for arg in spec[0]] == [st.ST_ARG_F64_SEQ_RW, st.ST_ARG_F64_SEQ_RO, st.ST_ARG_I64]
    handle = adapter.install_stencil(update, *spec)
    try:
        a = array("d", [1., 4., 10.])
        b = array("d", [2., 6., 14.])
        assert update(a, b, -1) == 17.
        assert handle.owner.hits == 1
        assert update(a, a, 1) == 6.
        assert update(memoryview(a)[1:], memoryview(a)[:-1], 1) == 20.
        assert handle.owner.hits == 1
        assert list(a) == [1., 6., 20.]
    finally:
        handle.close()


def scratch(n):
    data = [0] * n
    total = 0
    for i in range(n):
        data[i] = i + 1
        total += data[i] * data[i]
    return total


def test_unobserved_private_storage_eliminated():
    def small():
        data = [0] * 17
        total = 0
        for i in range(17):
            data[i] = i + 1
            total += data[i]
        return total

    for fn in (small, scratch):
        spec = st.compile_stencil(fn)
        assert spec and not spec[5][3]
        assert all(r[0] not in (st.ST_INIT_FILL, st.ST_ARR_LOAD, st.ST_ARR_STORE) for r in spec[2])
        assert [r[4] for r in spec[2] if r[0] == st.ST_CALL_HELPER] == (
            [] if fn is small else [st.ST_HELPER_CHECK_SIZE])


def test_keep_private_storage_when_index_or_extent_may_differ():
    def shifted(n):
        data = [0] * n
        for i in range(n):
            data[i + 1] = i
        return n

    def short(n):
        data = [0] * (n - 1)
        for i in range(n):
            data[i] = i
        return n

    def observed(n):
        data = [0] * n
        for i in range(n):
            data[i] = i
        return data[-5]

    def carry(n):
        data = [0] * n
        for i in range(n):
            data[i] = data[i - 5] + 1
        return n

    def after_write(n):
        data = [9] * n
        total = 0
        for i in range(n):
            data[i] = i
            total += data[i - 5]
        return total

    for fn in (shifted, short, observed, carry, after_write):
        spec = st.compile_stencil(fn)
        assert spec and spec[5][3] and any(r[0] == st.ST_ARR_STORE for r in spec[2])


@native
def test_virtual_buffer_size_guard_and_results():
    from _recompyler_adapter import adapter
    args = [-10, 0, 1, 17, 1024, 1025, 65537]
    expected = [scratch(n) for n in args]
    handle = adapter.install_stencil(scratch, *st.compile_stencil(scratch))
    try:
        assert [scratch(n) for n in args] == expected
        assert handle.owner.hits == len(args)
        with pytest.raises(MemoryError):
            scratch(2**62)
        assert handle.owner.hits == len(args)
    finally:
        handle.close()


def test_random_slot_programs_preserve_aliased_words_and_results():
    """Different owners can point at the same storage, even with different offsets."""
    rng = random.Random(493)
    slots = tuple(range(32, 96, 8))

    def evaluate(rows, initial):
        values = initial.copy()
        memory = list(range(12))
        for op, a, b, dst, imm, _ in rows:
            if op in (st.ST_ARR_LOAD, st.ST_ARR_STORE):
                idx = values[b]
                n = values[a + 8]
                if not -n <= idx < n:
                    return "bounds"   # whole-function restart, shadows discarded
                loc = values[a] + (idx % n)
                if op == st.ST_ARR_STORE:
                    memory[loc] = values[dst]
                else:
                    values[dst] = memory[loc]
            elif op == st.ST_FIELD_LOAD:
                values[dst] = memory[values[a] + imm // 8]
            elif op == st.ST_FIELD_STORE:
                memory[values[a] + imm // 8] = values[b]
            elif op == st.ST_MOV:
                values[dst] = values[a]
            elif op == st.ST_IXOR:
                values[dst] = values[a] ^ values[b]
            else:
                raise AssertionError(op)
        return memory, values

    changed = 0
    for _ in range(1000):
        initial = {0: 0, 8: 8, 16: rng.randrange(4), 24: 8}
        initial.update({s: rng.randrange(-4, 5) for s in slots})
        program = []
        for _ in range(8):
            base = rng.choice((0, 16))
            idx, arg, dst = rng.choices(slots, k=3)
            field = rng.randrange(5) * 8
            if rng.randrange(2):
                store = row(st.ST_ARR_STORE, base, idx, arg)
                load = row(st.ST_ARR_LOAD, base, idx, dst)
            else:
                store = row(st.ST_FIELD_STORE, base, arg, imm=field)
                load = row(st.ST_FIELD_LOAD, base, dst=dst, imm=field)
            program.extend((store, rng.choice([
                row(st.ST_MOV, arg, dst=dst), row(st.ST_IXOR, idx, dst, arg),
                row(st.ST_FIELD_STORE, 16 - base, idx, imm=field),
                row(st.ST_ARR_STORE, 16 - base, arg, dst), store.copy()]), load))
        ref = evaluate(program, initial)
        before = [ins.copy() for ins in program]
        optimize(program)
        assert evaluate(program, initial) == ref
        changed += program != before
    assert changed > 900


def rolling(n):
    data = [7] * n
    for i in range(n):
        data[i] = data[i - 1] + i
    return data[-1]


def last_word(n):
    data = [0.0] * n
    for i in range(n):
        data[i] = i * -0.5
    return data[-1]


def previous_sum(n):
    data = [3] * n
    total = 0
    for i in range(n):
        total += data[i - 1]
        data[i] = i + 1
    return total


def fixed_rolling():
    data = [3] * 17
    for i in range(17):
        data[i] = data[i - 1] + i
    return data[-1]


@pytest.mark.parametrize("fn", [rolling, last_word, previous_sum, fixed_rolling])
def test_one_live_element_needs_no_array(fn):
    spec = st.compile_stencil(fn)
    assert spec and not spec[5][3]
    assert all(row[0] not in (st.ST_ARR_STORE, st.ST_ARR_LOAD, st.ST_INIT_FILL) for row in spec[2])


@native
@pytest.mark.parametrize("fn", [rolling, last_word, previous_sum, fixed_rolling])
def test_rolling_virtual_buffer_and_exit(fn):
    from _recompyler_adapter import adapter
    args = [()] if fn is fixed_rolling else [(n,) for n in (1, 2, 3, 17, 1024, 1025, 100000)]
    expected = [fn(*a) for a in args]
    handle = adapter.install_stencil(fn, *st.compile_stencil(fn))
    try:
        assert [repr(fn(*a)) for a in args] == list(map(repr, expected))
        assert handle.owner.hits == len(args)
        if fn is previous_sum:
            assert fn(0) == fn(-1) == 0
        elif fn is not fixed_rolling:
            for n in (0, -1):
                with pytest.raises(IndexError):
                    fn(n)
            assert handle.owner.hits == len(args)
    finally:
        handle.close()


@native
def test_previous_element_crosses_guarded_inlined_call():
    from _recompyler_adapter import adapter
    ns = {}
    exec("""def add(prev, i):
    return prev + i

def roll(n):
    a = [7] * n
    for i in range(n):
        a[i] = add(a[i - 1], i)
    return a[-1]
""", ns)
    roll = ns["roll"]
    spec = st.compile_stencil(roll)
    assert spec and not spec[5][3]
    handle = adapter.install_stencil(roll, *spec)
    try:
        assert roll(101) == 5057
        assert handle.owner.hits == 1
        ns["add"] = lambda prev, i: prev - i
        assert roll(101) == -5043
        assert handle.owner.hits == 1
    finally:
        handle.close()


@native
def test_rolling_overflow_restarts_with_original_seed():
    from _recompyler_adapter import adapter

    def double(n):
        a = [1] * n
        for i in range(n):
            a[i] = a[i - 1] * 2
        return a[-1]

    spec = st.compile_stencil(double)
    assert spec and not spec[5][3]
    handle = adapter.install_stencil(double, *spec)
    try:
        assert double(62) == 1 << 62
        assert handle.owner.hits == 1
        assert double(100) == 1 << 100
        assert handle.owner.hits == 1
    finally:
        handle.close()


def test_planner_filters_unrelated_indices_and_recognizes_copies():
    from recompyler._stencil_graph import _has_store_consumer
    pair = [row(st.ST_ARR_STORE, 0, 16, 32), row(st.ST_ARR_STORE, 0, 24, 40)]
    assert not _has_store_consumer(pair)
    body = pair + [row(st.ST_MOV, 24, dst=48), row(st.ST_ARR_LOAD, 0, 48, 56)]
    assert _has_store_consumer(body)
    optimize(body)
    assert body[-1] == row(st.ST_MOV, 40, dst=56)


@native
@pytest.mark.parametrize("seed", ["0", "7", "-91", "5.5", "-0.0"])
@pytest.mark.parametrize("last", ["a[-1]", "t", "a[-1] + t"])
@pytest.mark.parametrize("store", ["a[i] = value", "a[i] = value + a[i-1]",
                                   "a[i] = value\n        a[i] += value"])
def test_differential_rolling_storage(seed, last, store):
    from _recompyler_adapter import adapter
    rng = random.Random(12)
    for expr in ("i", "i+1", "i*i", "i*i - i + 1", "i - 100"):
        if "." in seed:
            expr = f"0.5 * ({expr})"
        ns = {}
        exec(f"""def calc(n):
    a = [{seed}] * n
    t = {seed}
    for i in range(n):
        value = {expr}
        t += a[i - 1]
        {store}
    return {last}
""", ns)
        fn = ns["calc"]
        spec = st.compile_stencil(fn)
        assert spec and not spec[5][3]

        def result(n):
            try:
                return repr(fn(n))
            except IndexError as exc:
                return type(exc), str(exc)

        sizes = [-2, 0, 1, 2, 3, 1024, 1025] + [rng.randrange(12, 4000) for _ in range(6)]
        expected = list(map(result, sizes))
        handle = adapter.install_stencil(fn, *spec)
        try:
            assert list(map(result, sizes)) == expected
            assert handle.owner.hits >= 11
        finally:
            handle.close()

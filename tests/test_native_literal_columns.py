"""Long numeric literals share column construction and scalar allocation."""
from pathlib import Path
import runpy

import pytest

from recompyler import _stencil_compile as st
from recompyler._stencil_dependencies import _pack_native_slots


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("values", [
    [-1, 7, 0] * 13,
    [False, True] * 20,
    [-0.0, 1.25, 0.0, -9.5] * 11,
    list(range(151)),
    [3, -2, 9, 0, 4] * 33,
])
def test_depth_one_appends_and_tuple_extension_share_one_recipe(values):
    def source(expr):
        return f"def f():\n    xs = {expr}\n    return len(xs), xs[0], xs[-1]\nprint(f())"

    recipe = plan(source(repr(values)))
    assert recipe
    assert recipe == plan(source(f"[*{tuple(values)!r}]"))


def test_deferred_constants_reduce_pressure_only_until_their_first_read():
    rows = [(st.ST_CONST_I64, 0, 0, k * 8, k, 0) for k in range(1, 9)]
    rows += [(st.ST_MOV, 8, 0, 80, 0, 0)]
    rows += [(st.ST_IADD, 80, k * 8, 80, 0, 0) for k in range(2, 9)]
    rows += [(st.ST_RET_I64, 80, 0, 0, 0, 0)]
    assert _pack_native_slots((), rows, (), 3, retry=False) is None
    assert _pack_native_slots((), rows, (), 2) is None
    _, count, packed, _ = _pack_native_slots((), rows, (), 3)
    assert count == 3 and len(rows) == len(packed)
    slots = {}
    for op, a, b, d, value, _ in packed:
        if op == st.ST_CONST_I64:
            slots[d] = value
        elif op == st.ST_MOV:
            slots[d] = slots[a]
        elif op == st.ST_IADD:
            slots[d] = slots[a] + slots[b]
        else:
            assert op == st.ST_RET_I64 and slots[a] == 36

    # All eight constants must be live together when print sees the tuple.
    fields = tuple((st.T_I64, k, 0) for k in range(1, 9))
    together = rows[:8] + [(st.ST_RET_NONE, 0, 0, 0, fields, 0)]
    assert _pack_native_slots((), together, (), 8) is None


def test_delayed_loads_cannot_cross_branch_targets_or_redefinitions():
    # Values 1 and 2 are simultaneously live at the jump. Value 2 reaches
    # the return on the taken edge, while fallthrough overwrites it.
    rows = [
        (st.ST_CONST_I64, 0, 0, 8, 1, 0),
        (st.ST_CONST_I64, 0, 0, 16, 2, 0),
        (st.ST_BR_IEQ, 8, 0, 0, 0, 4),
        (st.ST_CONST_I64, 0, 0, 16, 3, 0),
        (st.ST_RET_I64, 16, 0, 0, 0, 0),
    ]
    assert _pack_native_slots((), rows, (), 2) is None


def test_scalar_expression_can_use_more_constants_than_physical_slots():
    import struct
    terms = " + ".join(map(str, range(101, 101 + st.STENCIL_MAX_SLOTS)))
    recipe = plan(f"""import sys
def compute(n):
    acc = n + {terms}
    if n < 0:
        acc = -acc
    return acc
print(compute(int(sys.argv[1])))
""")
    assert recipe
    slots, inputs, arrays, _ = struct.unpack_from("<4I", recipe)
    assert slots <= st.STENCIL_MAX_SLOTS and inputs == 1 and arrays == 0


def test_interval_endpoints_include_dead_writes_and_disconnected_uses():
    from recompyler._stencil_dependencies import _slot_intervals
    # Slots 2 and 4 reappear after a gap. Slot 6 is only written.
    live = [0b010101, 0b001001, 0b000001, 0b000101, 0b010001]
    kills = [0, 0b1000000, 0, 0, 0]
    starts, ends = _slot_intervals(live, kills, 1)
    assert list(starts.items()) == [(4, 0), (2, 0), (6, 1), (3, 1)]
    assert ends == {4: 4, 2: 3, 6: 1, 3: 1}


@pytest.mark.parametrize("present", [(), (0, 2, 4), range(8)])
def test_column_fill_minimizes_stores_appends_and_new_ordinals(present):
    from itertools import product
    constants = {(st.T_I64, k): k + 20 for k in present}
    for values in product(range(3), repeat=6):
        fields = [(st.T_F64, slot) for slot in values]

        def cost(length, seed):
            rows = (length not in present) + len(values) - length
            rows += sum(1 + (i not in present) for i, v in enumerate(values[:length]) if v != seed)
            return rows, -length

        length, fill = st._column_fill(fields, constants)
        assert fill in values[:length]
        assert cost(length, fill) == min(cost(k, v) for k in range(1, 7) for v in set(values[:k]))


@pytest.mark.parametrize("kind", [int, float])
def test_distinct_values_leave_space_for_a_following_loop(kind):
    import struct
    values = [kind((-1)**i * (i + 1000)) for i in range(253)]
    source = f"""import sys
def read(n):
    xs = {values!r}
    total = {kind(0)!r}
    for i in range(n + 4):
        total += xs[i]
    return total, sum(xs)
print(read(int(sys.argv[1])))
"""
    recipe = plan(source)
    assert recipe
    slots, inputs, arrays, rows = struct.unpack_from("<4I", recipe)
    assert (inputs, arrays) == (1, 1)
    assert slots <= st.STENCIL_MAX_SLOTS and rows < 3 * len(values)


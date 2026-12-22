"""Integer facts are conditional on successful execution of the original rows."""
import ast

import pytest

from recompyler import _native_closed_frames as closed
from recompyler import _stencil_ops as st
from recompyler._stencil_frames import Decline


@pytest.mark.parametrize("arg", sorted(st._I_BINOPS))
def test_binary_keeps_original_operation_and_skips_loop_facts(arg):
    # Include augmented assignments. Use an odd divisor to avoid mask lowering.
    expected = {
        st.ST_IADD: -10, st.ST_ISUB: -16, st.ST_IMUL: -39,
        st.ST_IFLOORDIV: -5, st.ST_IMOD: 2,
        st.ST_IAND: 3, st.ST_IOR: -13, st.ST_IXOR: -16,
        st.ST_ILSHIFT: -104, st.ST_IRSHIFT: -2,
    }
    for loops in (True, False):
        c = closed.Compiler(loops, False)
        result = c.binary(arg, -13, 3)
        assert c.rows[-1][0] == st._I_BINOPS[arg]
        if loops:
            assert not c.known
        else:
            assert c.known[result] == expected[st._I_BINOPS[arg]]


@pytest.mark.parametrize("arg,a,b", [
    (2, 3, 0), (6, 3, 0), (2, -(1 << 63), -1),
    (0, (1 << 63) - 1, 1), (5, 1 << 34, 1 << 34),
    (3, 1, 63), (3, 1, -1), (3, 1, 1_000_000_000), (9, 1, 64),
])
def test_unknown_cannot_seed_later_facts(arg, a, b):
    c = closed.Compiler(False, False)
    out = c.binary(arg, a, b)
    assert out not in c.known
    assert c.binary(1, out, 0) not in c.known


def test_map_join_stays_unknown():
    c = closed.Compiler(False, False)
    key = c.alloc()
    out = c.lookup({3: 1}, key)
    assert c.binary(2, out, 1) not in c.known
    with pytest.raises(Decline):
        c.binary(2, True, 1)


def test_closed_branch_preserves_guard():
    src = "def f(x, *rest):\n    if x // 3 == -3:\n        return x % 3\n    return 8\nprint(f(-7))"
    spec, _ = closed.lower(ast.parse(src))
    ops = [row[0] for row in spec[2]]
    assert ops.index(st.ST_IFLOORDIV) < ops.index(st.ST_DEOPT) < ops.index(st.ST_IMOD)

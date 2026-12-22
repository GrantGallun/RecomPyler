"""Descriptor, lifetime and input checks for standalone private slice exchange."""
import pytest

from recompyler import _stencil_compile as st
from recompyler import _stencil_dependencies as deps


@pytest.mark.parametrize("kind", [st.ST_ARG_I64_SEQ_RW, st.ST_ARG_F64_SEQ_RW])
def test_exchange_requires_owned_storage_and_three_scalar_bounds(kind):
    def spec(owner=8, bounds=24, split=40, *, skip=False):
        rows = [(st.ST_INIT_FILL, 8, 0, 0, 0, 0),
                (st.ST_CALL_HELPER, owner, bounds, split, st.ST_NATIVE_ROTATE, 0),
                (st.ST_RET_NONE, 0, 0, 0, 0, 0)]
        if skip:
            rows.insert(0, (st.ST_BR_IEQ, 0, 0, 0, 0, 2))
        return (), 6, rows, 0, 0, ((), (), (), ((1, kind),), (), (), (), ())

    def issues(*args, **kwargs):
        return deps.runtime_dependencies(spec(*args, **kwargs), standalone=True, copy_patch=True)

    assert not issues()
    assert deps.runtime_dependencies(spec(), copy_patch=True)
    assert 'incomplete local array initialization' in issues(skip=True)
    for bad in (0, 8, 16, 25, 40, -8):
        assert 'invalid slice exchange' in issues(bounds=bad)
    for bad in (8, 16, 41, 48, -8):
        assert 'invalid slice exchange' in issues(split=bad)
    assert 'invalid slice exchange' in issues(owner=16)


def test_exchange_packing_preserves_end_bound_and_live_split():
    rows = [(st.ST_CONST_I64, 0, 0, slot, value, 0)
            for slot, value in ((800, 0), (808, 9), (840, 5), (880, 11))]
    rows += [(st.ST_CALL_HELPER, 8, 800, 840, st.ST_NATIVE_ROTATE, 0),
             (st.ST_RET_NONE, 0, 0, 0, 0, 0)]
    assert deps._pack_native_slots((), rows, (1,), 6, retry=False) is None
    _, count, packed, _ = deps._pack_native_slots((), rows, (1,), 7)
    assert count == 7
    _, owner, start, split, _, _ = packed[-2]
    assert (owner, start, start + 8, split) == (8, packed[0][3], packed[1][3], packed[2][3])
    assert packed[3][3] not in (owner, owner + 8, start, start + 8, split)

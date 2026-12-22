"""The native scan ABI owns the column and reads a contiguous scalar span."""
import pytest

from recompyler import _stencil_compile as st
from recompyler import _stencil_dependencies as deps


@pytest.mark.parametrize("helper", sorted(st.ST_NATIVE_SCANS))
def test_scan_layout_is_typed_and_bounded(helper):
    kind, width = st.ST_NATIVE_SCANS[helper]
    other = st.ST_ARG_F64_SEQ_RW if kind == st.ST_ARG_I64_SEQ_RW else st.ST_ARG_I64_SEQ_RW

    def needs(first, result, element=kind):
        extra = ((), (), (), ((3, element),), (), (), (), ())
        rows = [(st.ST_INIT_FILL, 24, 0, 0, 0, 0),
                (st.ST_CALL_HELPER, 24, first, result, helper, 0)]
        return deps.runtime_dependencies(((), 9, rows, 0, 0, extra), copy_patch=True, standalone=True)

    last = (9 - width) * 8
    assert not needs(last, 8)
    assert needs(last, 8, other)
    for bounds in (-8, 1, 24, 32, last + 8, (4 - width) * 8):
        assert needs(bounds, 8)
    for result in (-8, 1, 24, 32, 72):
        assert needs(last, result)


@pytest.mark.parametrize("helper", sorted(st.ST_NATIVE_SCANS))
def test_scan_layout_survives_slot_compaction(helper):
    _, width = st.ST_NATIVE_SCANS[helper]
    rows = [(st.ST_CONST_I64, 0, 0, 800 + 8*i, i, 0) for i in range(width)]
    rows.extend([(st.ST_CALL_HELPER, 80, 800, 888, helper, 0),
                 (st.ST_RET_I64, 888, 0, 0, 0, 0)])
    assert deps._pack_native_slots((), rows, (10,), width + 3) is None
    _, count, packed, arrays = deps._pack_native_slots((), rows, (10,), width + 4)
    _, base, first, result, _, _ = packed[-2]
    assert count == width + 4 and base == arrays[0] * 8
    assert [r[3] for r in packed[:-2]] == [first + i * 8 for i in range(width)]
    assert result == packed[-1][1] and result >= first + width * 8

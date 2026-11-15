"""Defaults must execute before the real closure tuple exists."""
import gc,types
from recompyler import heap


def default_cell_visibility(probe, owner):
    def read(value=probe(owner)):
        return owner, value
    return read


def test_default_effect_precedes_closure_tuple_allocation():
    class Owner:pass
    def probe(owner):
        cells=[r for r in gc.get_referrers(owner) if type(r) is types.CellType]
        return sum(1 for cell in cells for r in gc.get_referrers(cell)
                   if type(r) is tuple and len(r)==1 and r[0] is cell)
    expected_owner=Owner()
    owner=Owner()
    expected=default_cell_visibility(probe,expected_owner)
    fast=heap.lift_structures(default_cell_visibility)
    assert fast.run is not None,fast.problem
    actual=fast(probe,owner)
    assert expected()[0] is expected_owner
    assert actual()[0] is owner
    assert expected()[1]==0
    assert actual()[1]==expected()[1]
    assert fast.compiled_calls==1 and fast.fallback_calls==0

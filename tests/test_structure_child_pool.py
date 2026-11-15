"""Native child calls reuse existing catalogue owners."""
from recompyler import heap
from numba.core.runtime import rtsys,_nrt_python

def leaf(value):return value

def direct(value):return value

def parent(value):return leaf(value)

def test_native_child_reuses_live_catalogue_owner_without_allocation():
    _nrt_python.memsys_enable_stats()
    direct_region=heap.lift_structures(direct,callees=())
    parent_region=heap.lift_structures(parent,callees=(leaf,))
    marker=object()
    for region in (direct_region,parent_region):
        assert region.run is not None,region.problem
        assert region(marker) is marker
    def allocations(region):
        before=rtsys.get_allocation_stats().alloc
        assert region(marker) is marker
        return rtsys.get_allocation_stats().alloc-before
    # A matching live global aliases its pinned catalogue owner; function, code,
    # namespace, builtins and constant reads reuse that same pool.
    assert allocations(parent_region)==allocations(direct_region)
    assert parent_region.compiled_calls==2 and parent_region.fallback_calls==0
    assert parent_region.native_helper_calls==2 and parent_region.managed_calls==0

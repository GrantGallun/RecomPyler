import ctypes
import dis

import pytest


@pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative'),
    reason='requires fork native frames',
)
def test_small_trained_start_needs_a_loop_path_without_generic_calls():
    from recompyler.ir import typed

    def mandatory(n, callback):
        total = 0
        for i in range(n):
            callback(i)
            total += i
        return total

    def optional(n, callback, enabled):
        total = 0
        for i in range(n):
            if enabled:
                callback(i)
            total += i
        return total

    def callback(_):
        pass

    for _ in range(40):
        assert mandatory(8, callback) == optional(8, callback, True) == 28

    def entries(function, *, trained):
        offset = next(op.offset for op in dis.get_instructions(function)
                      if op.opname == 'JUMP_BACKWARD')
        observed = {id(function.__code__): {(1, None), (4, offset)}} if trained else None
        compiled = typed.compile_typed(function, install=False, _observed=observed)
        return [(event, pc) for event, pc, _ in compiled], offset

    selected, offset = entries(mandatory, trained=True)
    assert selected == [(4, offset)]
    assert entries(mandatory, trained=False)[0] == [(1, None), (4, offset)]

    selected, offset = entries(optional, trained=True)
    assert selected == [(1, None), (4, offset)]

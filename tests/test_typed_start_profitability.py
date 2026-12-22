import ctypes
import dis

import pytest


@pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative'),
    reason='requires fork native frames',
)
def test_trained_constructor_skips_field_copies_but_keeps_arithmetic():
    from recompyler.ir import typed

    class Record:
        def __init__(self, x, y, z):
            self.x = x
            self.y = y
            self.z = z

    class Distance:
        def __init__(self, x, y):
            self.x = x
            self.y = y
            self.norm2 = x * x + y * y

    for _ in range(50):
        Record(1.0, 2.0, 3.0)
        Distance(3.0, 4.0)
    init = Record.__init__
    with pytest.raises(typed.UnsupportedBytecode, match="no native region"):
        typed.compile_typed(init, install=False, _observed={id(init.__code__): {(1, None)}})
    assert typed.compile_typed(init, install=False)

    init = Distance.__init__
    assert typed.compile_typed(init, _observed={id(init.__code__): {(1, None)}})
    try:
        from _recompyler_adapter import adapter
        before = adapter.runtime_stats()
        point = Distance(3.0, 4.0)
        assert adapter.runtime_stats()['completions'] > before['completions']
        assert list(vars(point).items()) == [('x', 3.0), ('y', 4.0), ('norm2', 25.0)]
    finally:
        typed._HANDLES.pop(init).close()


@pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative'),
    reason='requires fork native frames',
)
def test_small_trained_start_needs_a_loop_path_without_generic_calls(tmp_path):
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

    def entries(function, *, trained, cache=None):
        offset = next(op.offset for op in dis.get_instructions(function)
                      if op.opname == 'JUMP_BACKWARD')
        observed = {id(function.__code__): {(1, None), (4, offset)}} if trained else None
        compiled = typed.compile_typed(function, install=False, _observed=observed, cache=cache)
        return [(event, pc) for event, pc, _ in compiled], offset

    selected, offset = entries(mandatory, trained=True)
    assert selected == [(4, offset)]
    assert entries(mandatory, trained=False)[0] == [(1, None), (4, offset)]

    selected, offset = entries(optional, trained=True)
    assert selected == [(1, None), (4, offset)]

    # Auto-published loops must repay a Python call on every trip. Keep
    # the manual entry and the branch with an entirely local path.
    with pytest.raises(typed.UnsupportedBytecode, match="no native region"):
        entries(mandatory, trained=True, cache=tmp_path)
    assert entries(optional, trained=True, cache=tmp_path)[0] == selected

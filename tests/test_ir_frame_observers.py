"""An observer installed by Python must be visible on the very next resume."""
import sys

import pytest

from recompyler.ir import typed


pytestmark = pytest.mark.skipif(not typed._on_fork(), reason="requires native frames")


def _function(width):
    namespace = {}
    fields = "".join(f"    local{i} = x + {i}\n" for i in range(width))
    exec("def apply(x, callback):\n" + fields + """
    value = x * 3
    callback()
    value += local1
    callback()
    value = value * 2 - x
    return value, local0
""", namespace)
    return namespace["apply"]


def _exercise(fn, at):
    observed = []
    calls = []
    old = sys.gettrace()

    def trace(frame, event, arg):
        if frame.f_code is fn.__code__ and event == "line":
            observed.append((frame.f_lineno, frame.f_locals["value"]))
        return trace

    def callback():
        frame = sys._getframe(1)
        calls.append(frame.f_locals["value"])
        if len(calls) == at:
            frame.f_locals["value"] = -30
            sys.settrace(trace)
            frame.f_trace = trace

    try:
        return fn(1300, callback), calls, observed
    finally:
        sys.settrace(old)


@pytest.mark.parametrize("width", [2, 66])
def test_each_callback_can_activate_tracing(width):
    fn = _function(width)
    for _ in range(50):
        _exercise(fn, None)
    cases = [None, 1, 2, None]
    expected = [_exercise(fn, at) for at in cases]
    assert expected[1][2] and expected[2][2]
    entries = typed.compile_typed(fn)
    try:
        module = entries[0][2].module
        body = module.globals["body"]
        slow = module.globals["typed_quiet_slow"]

        def calls(function, callee):
            return [ins for block in function.blocks for ins in block.instructions
                    if ins.opname == "call" and ins.callee is callee]

        if width == 2:
            reload = module.globals["typed_reload_frame"]
            assert len(calls(body, reload)) == 2
            assert len(calls(reload, slow)) == 1
            assert len(calls(body, slow)) == 1
        else:
            assert "typed_reload_frame" not in module.globals
            assert len(calls(body, slow)) == 3
        assert [_exercise(fn, at) for at in cases] == expected
    finally:
        typed._HANDLES.pop(fn).close()

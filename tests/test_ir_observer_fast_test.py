"""S120: the inline observer fast test must never hide an observer that the full check would see.

Each case turns observation on from inside a generic operation in the middle of a compiled loop
and requires the same events (and result) as plain CPython.
"""
import sys
import pytest

monitoring = sys.monitoring
TOOL = 3


class Trigger:
    """Multiplication runs arbitrary code; at a chosen step it enables observation."""
    def __init__(self, value, at, enable):
        self.value, self.at, self.enable = value, at, enable

    def __mul__(self, other):
        if other == self.at:
            self.enable()
        return self.value * other


def loop(n, trigger):
    total = 0.0
    for i in range(n):
        total += trigger * i
        total -= 0.25
    return total


def record(enable_kind, compiled):
    events = []
    code = loop.__code__

    def on_line(c, line):
        if c is code:
            events.append(line)

    def enable():
        monitoring.register_callback(TOOL, monitoring.events.LINE, on_line)
        if enable_kind in ('global', 'both'):
            monitoring.set_events(TOOL, monitoring.events.LINE)
        if enable_kind in ('local', 'both'):
            monitoring.set_local_events(TOOL, code, monitoring.events.LINE)

    monitoring.use_tool_id(TOOL, 'rc-s120')
    try:
        result = loop(8, Trigger(0.5, 3, enable))
    finally:
        monitoring.set_events(TOOL, 0)
        monitoring.set_local_events(TOOL, code, 0)
        monitoring.register_callback(TOOL, monitoring.events.LINE, None)
        monitoring.free_tool_id(TOOL)
    return result, events


@pytest.mark.parametrize('kind', ['global', 'local', 'both'])
def test_fast_test_never_hides_observers(kind):
    if not (getattr(sys, '_jit', None) and sys._jit.is_enabled()):
        pytest.skip('frame entry requires the CPython JIT build switch')
    from recompyler.ir import compile_function, compilation_info
    from recompyler.ir import compiler
    expected = record(kind, compiled=False)
    assert expected[1], 'the reference run must observe line events'
    compile_function(loop)
    if compilation_info(loop) is None:
        pytest.skip('loop did not compile on this build')
    compiler._install_prepared(loop)
    try:
        for _ in range(3):
            assert record(kind, compiled=True) == expected
    finally:
        from recompyler.ir import _entry_native
        retire = getattr(_entry_native, 'retire', None)
        if retire is not None:
            retire(loop)


def test_layout_exports_observer_offsets():
    from recompyler import _source_frames_native as frames
    layout = frames.layout()
    for key in ('code_instrumentation_version_offset', 'code_monitoring_offset',
                'thread_interp_offset', 'interp_eval_frame_offset'):
        assert type(layout[key]) is int and layout[key] >= 0

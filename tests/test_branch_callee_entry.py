"""A control-flow join can select a new callee at an already visited CALL."""
import pytest

from test_generator_callee_entry import _compare


@pytest.mark.parametrize("selection, count", [
    ("i < 43", 83),
    ("i >= 92", 135),
    ("i % 2", 200),
    ("i != 35 and i < 110", 150),
])
def test_reached_branch_switch_in_generator(tmp_path, selection, count):
    cold, warm, repeat = _compare(tmp_path, f"""\
def one(a):
    return min(x * 3 for x in a)
def two(a):
    return sum(i + 2 for i in a)
values = range(-7, 2500)
print(sum((one if {selection} else two)(values) for i in range({count})))
""", ("first", "second", "third"))
    assert f"hits={count}".encode() in cold
    for fields in (warm, repeat):
        assert f"layout_hits={count}".encode() in fields
        assert b"stencil_reused=2" in fields


def test_branch_switch_in_module_loop(tmp_path):
    cold, warm = _compare(tmp_path, """\
def f(a):
    return min(x * 5 for x in a)
def g(a):
    return max(x - 2 for x in a)
values = range(-5, 2000)
s = 0
for j in range(150):
    chosen = f if j < 101 else g
    s += chosen(values)
print(s)
""", ("first", "second"))
    assert b"hits=150" in cold
    assert b"layout_hits=150" in warm


def test_branch_change_from_builtin_to_python(tmp_path):
    cold, = _compare(tmp_path, """\
def fold(a):
    return min(x * 3 for x in a)
a = range(1024)
print(sum((len if i < 80 else fold)(a) for i in range(125)))
""", ("first",))
    assert b"hits=45" in cold


def test_rearming_respects_another_tools_disabled_sites():
    import sys
    import _recompyler_run as runner

    monitor = sys.monitoring
    free = [i for i in (4, 3) if monitor.get_tool(i) is None]
    if len(free) != 2:
        pytest.skip("requires two available monitoring slots")
    tool, peer = free
    events = monitor.events
    observed, other = [], []

    def iterate():
        for i in range(10000):
            yield (abs if i < 5000 else int)(-1)

    code = iterate.__code__

    def observe(code, offset, fn, arg):
        if fn is abs or fn is int:
            observed.append(fn)
        return monitor.DISABLE

    def independent(code, offset, fn, arg):
        if fn is abs or fn is int:
            other.append(fn)
        return monitor.DISABLE

    monitor.use_tool_id(tool, "test branches")
    monitor.use_tool_id(peer, "test independent observer")
    try:
        runner._register_call_edges(monitor, tool)
        monitor.register_callback(tool, events.CALL, observe)
        monitor.register_callback(peer, events.CALL, independent)
        monitor.set_local_events(peer, code, events.CALL)
        monitor.set_local_events(tool, code, runner._call_events(code, events))
        assert sum(iterate()) == 0
        assert observed == [abs, int]
        assert other == [abs]
        assert monitor.get_local_events(peer, code) == events.CALL
    finally:
        for slot in (tool, peer):
            monitor.set_local_events(slot, code, 0)
            monitor.clear_tool_id(slot)
            monitor.free_tool_id(slot)


def test_unchosen_arm_and_late_exception(tmp_path):
    _compare(tmp_path, """\
import sys
events = []
class Callback:
    def __getattribute__(self, name):
        events.append(name)
        raise AssertionError("unexpected lookup")
    def __call__(self, a):
        events.append('call')
        raise KeyError(42)
def count(a):
    return sum(x - 3 for x in a)
callback = Callback()
a = range(2000)
switch = 200 if sys.argv[1] == 'skip' else 72
try:
    print(sum((count if i < switch else callback)(a) for i in range(124)))
except KeyError as e:
    print(e)
print(events)
""", ("late", "skip", "late"))


def test_failed_branch_does_not_displace_reusable_peer(tmp_path):
    cold, warm, again = _compare(tmp_path, """\
import sys
def first(a):
    return sum(x * x for x in a)
def alternate(a):
    return min(9 // x for x in a)
n = int(sys.argv[1])
a = range(-7, 1200)
try:
    print(sum((first if i < n else alternate)(a) for i in range(100)))
except ZeroDivisionError as exc:
    print(exc)
""", ("75", "53", "150"))
    assert b"hits=75" in cold
    assert b"layout_hits=53" in warm
    assert b"layout_hits=100" in again


def test_single_known_target_after_other_callable(tmp_path):
    cold, warm = _compare(tmp_path, """\
class Wrapper:
    def __call__(self, a):
        return 7
def known(a):
    return max(x * 2 for x in a)
w = Wrapper()
a = range(3000)
print(sum((w if j < 80 else known)(a) for j in range(130)))
""", ("cold", "repeat"))
    assert b"hits=50" in cold
    assert b"layout_hits=50" in warm

"""State transitions, exact fallback and observations on the native frame fork."""
from array import array
import ctypes
import random
import sys

import pytest

pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"), reason="requires patched frames"
)


@pytest.fixture
def attach():
    from _recompyler_adapter import adapter
    from _recompyler_run import _indexed_region

    handles = []

    def install(fn):
        handle = _indexed_region(adapter, fn)
        assert handle is not None
        handles.append(handle)
        return handle.owner

    yield install
    for handle in handles:
        handle.close()


class Stream:
    gain = 0.125

    def __init__(self, data, flip):
        self.data = data
        self.pos = 6
        self.flip = False
        self.flip = flip

    def sample(self):
        i = self.pos
        v = self.data[i] - 0.25
        if v < 0:
            v += 3
        self.data[i] = v
        if i == 0:
            i = 6
        else:
            i -= 1
        self.pos = i
        if self.flip:
            return 1.0 - self.gain * float(v)
        return self.gain * float(v)


def integrate(data, n, flip):
    stream = Stream(data, flip)
    count = 0
    for j in range(n):
        x = stream.sample()
        y = stream.sample()
        if x*x + y*y <= 0.5:
            count += 1
    return count, j, x.hex(), y.hex(), stream.pos, data.tobytes()


def test_stateful_differential_and_local_writeback(attach):
    rng = random.Random(516)

    cases = [([rng.uniform(-5, 7) for _ in range(7)], rng.randrange(17, 500), bool(i % 2))
             for i in range(120)]

    def run():
        return [integrate(array("d", values), n, flip) for values, n, flip in cases]

    expected = run()
    owner = attach(integrate)
    assert run() == expected
    assert owner.hits == len(cases)
    assert owner.stream_steps == sum(n-1 for _, n, _ in cases)


class Walk:
    __slots__ = ("pos", "data")

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def tick(self):
        k = self.pos
        x = self.data[k]
        self.data[k] = x + 1.0
        self.pos = k + 1
        return x + 2.0


def walk(data, n):
    obj = Walk(data)
    total = 0.0
    for i in range(n):
        total += obj.tick()
    return obj.pos, total, i


def test_slotted_method_commits_only_completed_region(attach):
    owner = attach(walk)
    values = array("d", range(50))
    assert walk(values, 40) == (40, 860.0, 39)
    assert values == array("d", [x + (x < 40) for x in range(50)])
    assert owner.stream_steps == 39
    data = array("d", range(32))
    with pytest.raises(IndexError):
        walk(data, 64)
    assert data == array("d", range(1, 33))
    assert owner.hits == 1


def test_observable_calls_stay_python(attach):
    owner = attach(walk)
    events = []
    previous = sys.getprofile()
    try:
        sys.setprofile(lambda f, event, arg: events.append(event) if f.f_code is Walk.tick.__code__ else None)
        assert walk(array("d", range(100)), 40)[0] == 40
    finally:
        sys.setprofile(previous)
    assert events.count("call") == 40 and owner.hits == 0


@pytest.mark.parametrize("change", ["method", "code", "float", "shadow", "override"])
def test_live_guards(attach, monkeypatch, change):
    owner = attach(integrate)
    calls = []

    def replacement(self):
        calls.append(self)
        return 1.0

    if change == "method":
        monkeypatch.setattr(Stream, "sample", replacement)
    elif change == "code":
        def substituted(self):
            return 2.0
        monkeypatch.setattr(Stream.sample, "__code__", substituted.__code__)
    elif change == "float":
        def cast(v):
            calls.append(v)
            return 99.0
        monkeypatch.setitem(integrate.__globals__, "float", cast)
    elif change == "shadow":
        init = Stream.__init__

        def init_shadow(self, data, flip):
            init(self, data, flip)
            self.sample = lambda: replacement(self)
        monkeypatch.setattr(Stream, "__init__", init_shadow)
    else:
        def log(self, name, value):
            calls.append(name)
            object.__setattr__(self, name, value)
        monkeypatch.setattr(Stream, "__setattr__", log)

    answer = integrate(array("d", range(7)), 40, False)
    if change in ("method", "shadow", "float"):
        assert len(calls) == 80
    elif change == "override":
        assert calls.count("pos") == 81
    else:
        assert answer[2] == (2.0).hex()
    assert owner.hits == 0


class Cell:
    def __init__(self, value):
        self.value = value


class Mode:
    NORMAL = 1


class Link:
    def __init__(self, a, b, direction=1):
        self.a = a
        self.b = b
        self.direction = direction

    def source(self):
        if self.direction == Mode.NORMAL:
            return self.a
        return self.b

    def target(self):
        if self.direction == Mode.NORMAL:
            return self.b
        return self.a

    def apply(self):
        self.target().value = self.source().value


def propagate(links):
    for link in links:
        link.apply()
    return link


class Actions:
    def __init__(self, rows):
        self.rows = rows

    def execute(self):
        for row in self.rows:
            row.apply()


class Adjust(Link):
    def __init__(self, a, b, scale, offset, direction=1):
        super().__init__(a, b, direction)
        self.scale, self.offset = scale, offset

    def apply(self):
        if self.direction == Mode.NORMAL:
            self.b.value = self.a.value * self.scale.value + self.offset.value
        else:
            self.a.value = (self.b.value - self.offset.value) / self.scale.value


def test_whole_transfers_forward_pending_values_and_honor_iter(attach):
    class Empty:
        def apply(self):
            pass

    class Rows(list):
        pass

    owner = attach(Actions.execute)
    a, b, c, d = map(Cell, [11, 0, 0, 0])
    rows = Rows([Empty(), Link(a, b), Adjust(b, c, b, a), Adjust(d, c, a, b, 0)])
    assert Actions(rows).execute() is None
    assert (b.value, c.value, d.value) == (11, 132, 11.0)
    assert b.value is a.value and type(d.value) is float
    assert owner.whole_hits == 1 and owner.stream_steps == 4
    Rows.__iter__ = lambda self: iter(())
    a.value = 38
    Actions(rows).execute()
    assert b.value == 11 and owner.whole_hits == 1


def test_interleaved_transfers_observe_only_earlier_writes(attach):
    rng = random.Random(914)
    # Mix duplicates, cycles, reads through a copy and repeated overwrites.
    # Each source must be resolved at the point it was copied.
    schedules = [[(rng.randrange(9), rng.randrange(9), rng.randrange(4))
                  for _ in range(n)] for n in (0, 1, 17, 129, 256, 257)]

    def run(schedule):
        cells = [Cell(i + 1) for i in range(9)]
        scale = Cell(1)
        actions = [Link(cells[i], cells[j]) if not op else
                   Adjust(cells[i], cells[j], scale, cells[op], op % 2)
                   for i, j, op in schedule]
        Actions(actions).execute()
        return [(type(c.value), c.value) for c in cells]

    expected = list(map(run, schedules))
    owner = attach(Actions.execute)
    assert list(map(run, schedules)) == expected
    assert owner.whole_hits == len(schedules)-1


def test_late_arithmetic_failure_and_shadow_never_replay(attach):
    a, b, c = map(Cell, [2, 7, 23])
    change = Adjust(a, a, a, a)
    fail = Adjust(c, b, Cell(0), a, 0)
    actions = Actions([change, Link(a, b), fail])
    owner = attach(Actions.execute)
    with pytest.raises(ZeroDivisionError):
        actions.execute()
    assert (a.value, b.value, c.value) == (6, 6, 23)
    seen = []
    fail.apply = lambda: seen.append((a.value, b.value))
    actions.execute()
    assert seen == [(42, 42)] and owner.whole_hits == 0


def test_ordered_transfer_preserves_aliases_and_selection(attach):
    cells = [Cell(float(i)+0.25) for i in range(100)]
    links = [Link(a, b) if i%2 else Link(b, a, 0)
             for i, (a, b) in enumerate(zip(cells, cells[1:]))]
    owner = attach(propagate)
    assert propagate(links) is links[-1]
    assert all(c.value is cells[0].value for c in cells)
    assert owner.hits == 1 and owner.whole_hits == 0 and owner.stream_steps == 98
    assert owner.folded_calls == 98


def test_shadowed_link_sees_exact_prefix_and_mutates_tail(attach):
    a, b, c, d = (Cell(i) for i in range(4))
    links = [Link(a, b), Link(b, c), Link(c, d)]
    seen = []

    def callback():
        seen.append((c.value, d.value))
        c.value = 19
        links.append(Link(c, d))

    links[2].apply = callback
    owner = attach(propagate)
    assert propagate(links) is links[-1]
    assert seen == [(0, 3)] and d.value == 19
    assert owner.stream_steps == 2


def test_descriptor_fallback_and_exception_order(attach):
    events = []

    class Destination:
        @property
        def value(self):
            return 0

        @value.setter
        def value(self, value):
            events.append(value)
            raise ValueError("end")

    owner = attach(propagate)
    a, b, c = Cell(91), Cell(2), Cell(3)
    with pytest.raises(ValueError, match="end"):
        propagate([Link(a, b), Link(b, c), Link(c, Destination())])
    assert c.value == 91 and events == [91] and owner.stream_steps == 1


def test_transfer_rechecks_method_and_global(attach, monkeypatch):
    owner = attach(propagate)
    a, b = Cell(1), Cell(2)
    links = [Link(a, a), Link(a, b)]
    monkeypatch.setattr(Mode, "NORMAL", 0)
    propagate(links)
    assert a.value == b.value == 2 and owner.stream_steps == 1
    monkeypatch.setattr(Link, "source", lambda self: Cell(44))
    propagate(links)
    assert a.value == 44 and owner.stream_steps == 1


def conditional(data, n, seed):
    obj = Walk(data)
    total = seed
    for index in range(n):
        if obj.tick() < 0.0:
            total += 1
    return total, index


def test_untouched_accumulator_retains_identity(attach):
    owner = attach(conditional)
    seed = int("100000")
    total, index = conditional(array("d", range(25)), 25, seed)
    assert total is seed and index == 24 and owner.stream_steps == 24
    values = array("d", [0] * 25)
    values[20] = -10
    assert conditional(values, 25, seed) == (seed + 1, 24)
    assert owner.hits == 2


def test_reversed_range_and_late_failure(attach):
    def backwards(data, n):
        obj = Walk(data)
        total = 0.0
        for j in range(n, 0, -2):
            total += obj.tick() * j
        return total, j, obj.pos

    expected = backwards(array("d", range(40)), 77)
    owner = attach(backwards)
    assert backwards(array("d", range(40)), 77) == expected
    assert owner.stream_steps == 38
    data = array("d", range(38))
    with pytest.raises(IndexError):
        backwards(data, 77)
    assert data == array("d", range(1, 39))
    assert owner.stream_steps == 38


class Node:
    def __init__(self, next_node, flags):
        self.link = next_node
        self.blocked, self.ready, self.paused = flags

    def skip(self):
        return self.blocked or (not self.ready and self.paused)

    def advance(self, calls):
        calls.append(self)
        return self.link


class OtherNode(Node):
    def skip(self):
        return self.ready and not self.blocked


def walk_nodes(node, calls):
    while node is not None:
        if node.skip():
            node = node.link
        else:
            node = node.advance(calls)
    return node


def chain(size, cls=Node):
    nodes = []
    node = None
    for _ in range(size):
        node = cls(node, (True, False, False))
        nodes.append(node)
    return nodes[::-1]


def test_polymorphic_walk_matches_python_and_resumes(attach):
    rng = random.Random(913)
    nodes = []
    node = None
    for i in range(2000):
        flags = tuple(bool(rng.getrandbits(1)) for _ in range(3))
        node = (OtherNode if i % 3 else Node)(node, flags)
        nodes.append(node)
    expected, actual = [], []
    walk_nodes(node, expected)
    owner = attach(walk_nodes)
    assert walk_nodes(node, actual) is None and actual == expected
    assert owner.hits and not owner.whole_hits and owner.stream_steps == len(nodes)-1


def test_walk_skips_unread_fields_and_stops_before_truth_hook(attach):
    nodes = chain(600)
    calls = []

    class Flag:
        def __bool__(self):
            calls.append("truth")
            raise LookupError("flag")

    nodes[300].ready = Flag()
    nodes[588].blocked = Flag()
    owner = attach(walk_nodes)
    with pytest.raises(LookupError, match="flag"):
        walk_nodes(nodes[0], calls)
    assert calls == ["truth"]
    # The bounded walk hands one iteration to Python every 256 links.
    assert owner.stream_steps == 587 - 2


def test_walk_observes_shadowing_and_rebinding(attach, monkeypatch):
    nodes = chain(16)
    owner = attach(walk_nodes)
    walk_nodes(nodes[0], [])
    assert owner.stream_steps == 15
    nodes[4].skip = lambda: False
    seen = []
    walk_nodes(nodes[0], seen)
    assert seen == [nodes[4]]

    def changed(self):
        return False

    monkeypatch.setattr(Node.skip, "__code__", changed.__code__)
    seen = []
    walk_nodes(nodes[0], seen)
    assert seen == nodes
    monkeypatch.setattr(Node, "skip", lambda self: True)
    seen = []
    walk_nodes(nodes[0], seen)
    assert seen == [nodes[4]]


_walk_debug = False


def traced_walk(node, calls):
    while node is not None:
        if _walk_debug:
            calls.append(node)
        if node.skip():
            node = node.link
        else:
            node = node.advance(calls)


def test_walk_rechecks_global_and_live_links_after_action(attach, monkeypatch):
    nodes = chain(9)
    owner = attach(traced_walk)
    seen = []

    class Action(Node):
        def advance(self, calls):
            monkeypatch.setitem(globals(), "_walk_debug", True)
            nodes[6].link = nodes[8]
            return nodes[5]

    nodes[3].link = Action(nodes[5], (False, True, False))
    traced_walk(nodes[0], seen)
    assert seen == [nodes[5], nodes[6], nodes[8]]
    assert owner.stream_steps == 4


def test_walk_respects_local_monitor_and_inactive_storage(attach):
    events = []
    mon = sys.monitoring
    tool = next(i for i in (3, 4) if mon.get_tool(i) is None)
    nodes = chain(10)
    owner = attach(walk_nodes)
    walk_nodes(nodes[0], [])
    mon.use_tool_id(tool, "observe predicate")
    try:
        mon.register_callback(tool, mon.events.PY_START, lambda code, pc: events.append(code))
        mon.set_local_events(tool, Node.skip.__code__, mon.events.PY_START)
        walk_nodes(nodes[0], [])
        assert events == [Node.skip.__code__] * 10
        assert owner.stream_steps == 9
        mon.set_local_events(tool, Node.skip.__code__, 0)
        walk_nodes(nodes[0], [])
        assert owner.stream_steps == 18
    finally:
        mon.set_local_events(tool, Node.skip.__code__, 0)
        mon.register_callback(tool, mon.events.PY_START, None)
        mon.free_tool_id(tool)


def test_walk_defers_last_reference_to_python(attach):
    calls = []

    class FinalNode(Node):
        def __del__(self):
            calls.append(self.link)
            if self.link is not None:
                self.link.blocked = False

    nodes = chain(5)
    owner = attach(walk_nodes)
    visited = []
    # The seed and its successor have no outside owners. Replacing
    # the successor must trigger its finalizer before testing nodes[0].
    walk_nodes(Node(FinalNode(nodes[0], (True, False, False)), (True, False, False)), visited)
    assert calls == visited == [nodes[0]]
    assert owner.stream_steps == len(nodes)


class DispatchNode(Node):
    def advance(self):
        dispatch_log.append(self)
        return self.link


class DispatchRoot:
    pass


def dispatch_chain():
    node = dispatch_root.first
    while node is not None:
        if dispatch_debug:
            dispatch_log.append("debug")
        if node.skip():
            node = node.link
        else:
            if dispatch_debug:
                dispatch_log.append("action")
            node = node.advance()


@pytest.fixture
def dispatch(monkeypatch):
    root = DispatchRoot()
    nodes = chain(12, DispatchNode)
    for n in nodes[::2]:
        n.blocked = False
    root.first = nodes[0]
    events = []
    for name, value in (("dispatch_root", root), ("dispatch_log", events), ("dispatch_debug", False)):
        monkeypatch.setitem(dispatch_chain.__globals__, name, value)
    return nodes, events


def test_dispatch_uses_live_method_and_flag(attach, dispatch, monkeypatch):
    nodes, events = dispatch
    owner = attach(dispatch_chain)
    dispatch_chain()
    assert events == nodes[::2]
    assert owner.whole_hits == 1 and owner.stream_steps == len(nodes)
    assert owner.folded_calls == len(nodes) and owner.retained_calls == len(events)
    events.clear()

    def step():
        events.append("rebound")
        monkeypatch.setitem(dispatch_chain.__globals__, "dispatch_debug", True)
        return nodes[-2]

    nodes[2].advance = step
    dispatch_chain()
    assert events == [nodes[0], "rebound", "debug", "action", nodes[-2], "debug"]
    assert owner.whole_hits == 1


def test_dispatch_folds_only_live_unobserved_getter(attach, dispatch, monkeypatch):
    nodes, events = dispatch

    def advance(self):
        return self.successor

    def changed(self):
        return self.link

    for n in nodes:
        n.successor = None
    monkeypatch.setattr(DispatchNode, "advance", advance)
    owner = attach(dispatch_chain)
    dispatch_chain()
    assert owner.whole_hits == 1 and owner.stream_steps == 1
    assert owner.folded_calls == 2 and owner.retained_calls == 0
    mon = sys.monitoring
    tool = next(i for i in (3, 4) if mon.get_tool(i) is None)
    mon.use_tool_id(tool, "observe getter")
    try:
        mon.register_callback(tool, mon.events.PY_START, lambda code, pc: events.append(code))
        mon.set_local_events(tool, advance.__code__, mon.events.PY_START)
        dispatch_chain()
        assert events == [advance.__code__] and owner.retained_calls == 1
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)
    advance.__code__ = changed.__code__
    dispatch_chain()
    assert owner.stream_steps == 2 + len(nodes)
    assert owner.retained_calls == 1 + len(nodes[::2])
    nodes[0].advance = lambda: events.append("shadow")
    dispatch_chain()
    assert events[-1] == "shadow"


def test_dispatch_callback_changes_predicate(attach, dispatch, monkeypatch):
    nodes, events = dispatch

    def change(self):
        events.append(self)
        monkeypatch.setattr(DispatchNode, "skip", lambda self: True)
        return self.link

    monkeypatch.setattr(DispatchNode, "advance", change)
    attach(dispatch_chain)
    dispatch_chain()
    assert events == nodes[:1]


def test_dispatch_callback_exception_and_caller(attach, dispatch, monkeypatch):
    nodes, events = dispatch

    def fail(self):
        caller = sys._getframe(1)
        events.append((caller.f_code, caller.f_locals["node"]))
        raise ArithmeticError("dispatch")

    monkeypatch.setattr(DispatchNode, "advance", fail)
    owner = attach(dispatch_chain)
    with pytest.raises(ArithmeticError, match="dispatch"):
        dispatch_chain()
    assert events == [(dispatch_chain.__code__, nodes[0])] and owner.whole_hits == 0


class Sequence:
    def __init__(self, seed):
        self.pos = seed
        sequence_log.append(self)

    def tick(self):
        self.pos = self.pos + 1
        return self.pos + 2


def normalized(n):
    seq = Sequence(4)
    total = 0
    for i in range(n):
        x = seq.tick()
        y = seq.tick()
        if x+y <= 100:
            total += 1
    return float(total) / n * 2.5


@pytest.fixture
def constructed(monkeypatch):
    events = []
    monkeypatch.setitem(normalized.__globals__, "sequence_log", events)
    return events


def test_state_start_includes_first_iteration(attach, constructed):
    expected = [normalized(n) for n in (16, 21, 119)]
    constructed.clear()
    owner = attach(normalized)
    assert [normalized(n) for n in (16, 21, 119)] == expected
    assert [obj.pos for obj in constructed] == [36, 46, 242]
    assert owner.whole_hits == 3 and owner.stream_steps == 156
    with pytest.raises(ZeroDivisionError):
        normalized(0)
    assert len(constructed) == 4 and constructed[-1].pos == 4


@pytest.mark.parametrize("mode", ["inspect", "error", "shadow", "range", "float"])
def test_state_start_never_repeats_setup_or_loop(attach, constructed, mode, monkeypatch):
    owner = attach(normalized)
    init = Sequence.__init__

    def changed(self, seed):
        init(self, seed)
        if mode == "inspect":
            assert sys._getframe(1).f_code is normalized.__code__
        if mode == "error":
            raise ValueError("initialization")
        if mode == "range":
            monkeypatch.setitem(normalized.__globals__, "range", lambda n, original=range: original(5))
        if mode == "float":
            monkeypatch.setitem(normalized.__globals__, "float", lambda x: 80)
        if mode == "shadow":
            self.tick = lambda: 1000

    monkeypatch.setattr(Sequence, "__init__", changed)
    if mode == "error":
        with pytest.raises(ValueError, match="initialization"):
            normalized(20)
    else:
        expected = dict(inspect=2.5, shadow=0.0, range=0.625, float=10.0)
        assert normalized(20) == expected[mode]
    assert len(constructed) == 1 and owner.whole_hits == 0
    assert constructed[0].pos == dict(inspect=44, shadow=4, range=14, float=44, error=4)[mode]


def test_state_tail_exception_does_not_repeat_effects(attach, constructed):
    def invalid(n):
        seq = Sequence(8)
        result = 2
        for i in range(n):
            result += seq.tick()
        return result / 0

    owner = attach(invalid)
    with pytest.raises(ZeroDivisionError):
        invalid(80)
    assert [obj.pos for obj in constructed] == [88]
    assert owner.stream_steps == 80 and owner.whole_hits == 0


def test_state_start_requires_defined_inputs(constructed):
    def partial(n):
        seq = Sequence(3)
        result = 1
        for i in range(n):
            if i > 0:
                value = seq.tick()
            result += value
        return result

    from recompyler._stateful import compile_stateful
    plan = compile_stateful(partial)
    assert not plan or len(plan) == 11
    with pytest.raises(UnboundLocalError):
        partial(20)
    assert [obj.pos for obj in constructed] == [3]

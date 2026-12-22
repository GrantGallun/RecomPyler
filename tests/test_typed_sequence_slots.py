"""Operation-specific frame guards on the CPython fork."""
from contextlib import contextmanager
import ctypes
import dis
import sys

import pytest

from recompyler.ir import typed

pytestmark = pytest.mark.skipif(not typed._on_fork(), reason="requires the native frame fork")


@contextmanager
def installed(monkeypatch, function, *args):
    for _ in range(60):
        function(*args)
    monkeypatch.setattr(typed, '_DEOPT_TRACE', None)
    monkeypatch.setattr(typed, '_DEOPT_TRACE_ADDRESS', 0)
    trace = typed.trace_deopts()
    entries = typed.compile_typed(function)
    try:
        assert any(event == 1 for event, _, _ in entries)
        yield trace
    finally:
        typed._HANDLES.pop(function).close()


def offsets(function, name):
    return {op.offset for op in dis.get_instructions(function) if op.opname == name}


@pytest.mark.parametrize('base', [list, tuple])
def test_protocols_are_independent_and_live(monkeypatch, base):
    calls = []

    class Rows(base):
        def __getitem__(self, index):
            raise AssertionError("base iteration does not index through Python")

    def total(rows):
        n = len(rows)
        for value in rows:
            n += value
        return n

    rows = Rows([4, 6, 9])
    with installed(monkeypatch, total, rows) as trace:
        assert total(rows) == 22
        assert not trace
        Rows.__iter__ = lambda self: calls.append('iter') or iter((40, 2))
        assert total(rows) == 45
        assert calls == ['iter']
        assert set(trace) == offsets(total, 'GET_ITER')
        del Rows.__iter__
        trace.clear()
        Rows.__len__ = lambda self: calls.append('len') or 70
        assert total(rows) == 89
        assert calls == ['iter', 'len']
        assert trace and set(trace) <= offsets(total, 'CALL')
        Rows.__len__ = lambda self: -1
        with pytest.raises(ValueError):
            total(rows)
        del Rows.__len__
        trace.clear()
        assert total(rows) == 22
        assert not trace


def test_queue_dispatch_and_in_loop_change(monkeypatch):
    events = []

    class Queue(list):
        pass

    def transfer(queue, out):
        while len(queue):
            out.append(queue.pop(0))

    def pop(self, index):
        events.append(('pop', index))
        Queue.__len__ = lambda self: events.append('len') or 0
        return list.pop(self, index) + 10

    class Sink(list):
        def append(self, value):
            events.append(('append', value))
            super().append(value)

    with installed(monkeypatch, transfer, Queue(), []) as trace:
        src, dst = Queue([3, 5]), []
        transfer(src, dst)
        assert (src, dst) == ([], [3, 5])
        assert min(offsets(transfer, 'CALL')) not in trace
        Queue.pop = pop
        src, dst = Queue([4, 6]), Sink()
        transfer(src, dst)
        assert (src, dst) == ([6], [14])
        assert events == [('pop', 0), ('append', 14), 'len']
        del Queue.pop
        del Queue.__len__
        transfer(src, dst)
        assert dst == [14, 6]


@pytest.mark.parametrize('op', ['__eq__', '__ne__'])
def test_comparison_checks_both_operands(monkeypatch, op):
    class A:
        pass

    class B(A):
        pass

    def equal(x, y):
        return x == y

    def unequal(x, y):
        return x != y

    eq = op == '__eq__'
    compare = equal if eq else unequal
    a, b = A(), B()
    events = []
    result = object()
    with installed(monkeypatch, compare, a, b) as trace:
        for x, y in [(a, b), (a, a), (None, b), (a, None), (None, None)]:
            assert compare(x, y) is ((x is y) == eq)
        assert compare(2**100, int(str(2**100))) is eq
        assert not trace
        setattr(B, op, lambda self, other: events.append('B') or result)
        assert compare(a, b) is result
        assert compare(b, b) is result
        assert events == ['B', 'B']
        assert set(trace) == offsets(compare, 'COMPARE_OP')
        setattr(A, op, lambda self, other: events.append('A') or result)
        setattr(B, op, lambda self, other: events.append('B') or NotImplemented)
        assert compare(a, b) is result
        assert events == ['B', 'B', 'B', 'A']
        delattr(B, op)
        delattr(A, op)
        trace.clear()
        assert compare(a, b) is (not eq)
        assert not trace


def test_branch_comparison_callback_error(monkeypatch):
    events = []

    class Node:
        pass

    def different(a, b):
        if a != b:
            return 1
        return 2

    def fail(self, other):
        events.append('ne')
        raise ArithmeticError('custom')

    a, b = Node(), Node()
    with installed(monkeypatch, different, a, b) as trace:
        assert different(a, b) == 1
        assert different(a, a) == 2
        assert not trace
        Node.__ne__ = fail
        with pytest.raises(ArithmeticError, match='custom'):
            different(a, a)
        assert events == ['ne']


def test_owned_alias_needs_a_surviving_reference():
    from recompyler import _source_frames_native

    # Pass raw pointers to avoid ctypes holding additional references.
    guard = ctypes.PYFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)(
        _source_frames_native.addresses()['simple_equality'])
    owners = [object()] * 2
    address = id(owners[0])
    assert guard(address, address, 3) == 0
    assert guard(address, address, 1) == 1
    owners.append(owners[0])
    assert guard(address, address, 3) == 1
    owners = [object(), object()]
    a, b = map(id, owners)
    assert guard(a, b, 0) == 1
    assert guard(a, b, 1) == guard(a, b, 2) == 0


def test_owned_alias_releases_before_next_statement(monkeypatch):
    events = []

    class Node:
        def __del__(self):
            events.append(sys._getframe(1).f_locals.get('marker'))

    def consume(pool):
        marker = 19
        result = pool.pop() == pool.pop()
        marker = 28
        return result, marker

    def pair():
        return [Node()] * 2

    with installed(monkeypatch, consume, [None] * 120) as trace:
        assert consume(pair()) == (True, 28)
        assert events == [19]
        # The second pop can itself resume Python with the first operand live.
        assert set(trace) <= offsets(consume, 'COMPARE_OP') | offsets(consume, 'CALL')


def test_temporary_length_finalizer(monkeypatch):
    events = []

    class Rows(list):
        def __del__(self):
            events.append(sys._getframe(1).f_locals.get('n'))

    def length(make):
        n = 12
        n = len(make())
        return n

    def make():
        return Rows((1, 2))

    with installed(monkeypatch, length, make) as trace:
        events.clear()
        assert length(make) == 2
        assert events == [12]
        assert trace and set(trace) <= offsets(length, 'CALL')


@pytest.mark.parametrize('stop', [False, True])
def test_temporary_iterable_finalizes_in_live_frame(monkeypatch, stop):
    events = []

    class Rows(list):
        def __del__(self):
            events.append(sys._getframe(1).f_locals.get('total'))

    def consume(make, stop):
        total = 1
        for item in make():
            total += item
            if stop:
                break
        total += 50
        return total

    def make():
        return Rows((2, 5))

    with installed(monkeypatch, consume, make, stop):
        events.clear()
        assert consume(make, stop) == (53 if stop else 58)
        assert events == [3 if stop else 8]

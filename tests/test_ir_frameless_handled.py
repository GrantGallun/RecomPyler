"""Certified callback-free hits preserve the caller's handled exception state."""
import sys
import weakref
from types import FunctionType

import pytest
from test_ir_frameless_admission import Node, chain, read, walk, prepare


def identity(value):
    return value


@pytest.mark.parametrize('source', [identity, read, walk])
def test_already_installed_callback_free_hit_runs_inside_except(source):
    function = FunctionType(source.__code__.replace(), {})
    candidate = prepare(function, counted=True)
    owner, root = chain(3)
    owner.child = owner
    expected = function(owner)
    candidate.install()
    try:
        try:
            raise ValueError('outer')
        except ValueError as outer:
            traceback = outer.__traceback__
            assert function(owner) is expected
            assert sys.exception() is outer and outer.__traceback__ is traceback
            assert candidate.native_calls == 1
        assert sys.exception() is None
    finally:
        candidate.close()


@pytest.mark.parametrize('source', [read, walk])
def test_cold_descriptor_inherits_nested_handled_state_and_original_source_frame(source):
    function = FunctionType(source.__code__.replace(), {})
    seen = []
    class Child:
        @property
        def parent(self):
            frame = sys._getframe(1)
            seen.append((sys.exception(), frame.f_code is function.__code__,
                         frame.f_lasti, frame.f_locals['owner']))
            raise LookupError('cold failure')
    owner = Node()
    if source is read:
        owner.child = Child()
    else:
        owner.parent = Child()
    candidate = prepare(function, counted=True)
    def observe():
        try:
            raise ValueError('outer')
        except ValueError as outer:
            try:
                raise KeyError('inner')
            except KeyError as inner:
                try:
                    function(owner)
                except LookupError as cold:
                    assert cold.__context__ is inner and inner.__context__ is outer
                    assert sys.exception() is cold
                    trace = cold.__traceback__
                    sites = []
                    while trace:
                        if trace.tb_frame.f_code is function.__code__:
                            sites.append((trace.tb_lineno, trace.tb_lasti))
                        trace = trace.tb_next
                    event = seen.pop()
                    assert event[0] is inner and event[1] and event[3] is owner
                    return event[2], sites
    expected = observe()
    candidate.install()
    try:
        assert observe() == expected and candidate.native_calls == 0
        assert sys.exception() is None
    finally:
        candidate.close()


def test_hot_entry_keeps_exception_finalizer_and_weakref_retirement_exact():
    def observe(installed):
        events = []
        class Held(Exception):
            def __del__(self):
                events.append(('finalizer', sys.exception() is None))
        function = FunctionType(identity.__code__.replace(), {})
        candidate = prepare(function, counted=True)
        if installed:
            candidate.install()
        try:
            try:
                raise Held('outer')
            except Held as error:
                reference = weakref.ref(error, lambda _: events.append('weakref'))
                marker = object()
                assert function(marker) is marker and sys.exception() is error
                assert candidate.native_calls == int(installed)
            assert reference() is None and sys.exception() is None
            return events
        finally:
            candidate.close()
    assert observe(False) == observe(True) == [('finalizer', True), 'weakref']

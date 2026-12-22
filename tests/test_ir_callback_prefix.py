"""Frame-backed LOAD_FAST_BORROW values must stay borrowed across callbacks."""
import gc
import sys
from types import SimpleNamespace as NS
import weakref

import pytest

from recompyler.ir import typed


def _caller(operator):
    namespace = {}
    exec(f"""
def apply(x, y, callback):
    i = x + 3
    f = y * 2.5
    p = callback(x)
    i = (i + x) * 3 - (x * 2 - 1)
    f = (f + y) * 0.75 - (y * 2.5 + 1.25)
    p {operator} callback(x + 1)
    a = (i + x) * 2 + (i - x) * 3
    b = (f + y) * 0.5 + (f - y) * 1.75
    return a + b + p
""", namespace)
    return namespace["apply"]


def _exercise(fn, mode):
    events = []
    previous = sys.gettrace()
    reference = None

    class Item:
        def __init__(self, name):
            self.name = name

        def __add__(self, other):
            events.append(("add", self.name, other, sys.getrefcount(self)))
            if mode == "add_error":
                raise ArithmeticError
            return 19

        __iadd__ = __add__

        def __del__(self):
            events.append(("release", self.name))

    def callback(n):
        nonlocal reference
        if n == 1200:
            item = Item("old")
            reference = weakref.ref(item)
            return item
        events.append(("before", sys.getrefcount(reference())))
        if "edit" in mode:
            sys._getframe(1).f_locals["p"] = Item("new")
        if mode == "double_edit":
            sys._getframe(1).f_locals["p"] = Item("last")
        if mode == "delete":
            with pytest.raises(ValueError):
                del sys._getframe(1).f_locals["p"]
        if "trace" in mode:
            sys.settrace(lambda *args: None)
        events.append(("after", reference().name, sys.getrefcount(reference())))
        if "call_error" in mode:
            raise IndexError
        return 5

    try:
        events.append(("result", fn(1200, 2.75, callback)))
    except (ArithmeticError, IndexError) as error:
        events.append(type(error).__name__)
    finally:
        sys.settrace(previous)
    gc.collect()
    assert reference() is None
    return events


@pytest.mark.skipif(not typed._on_fork(), reason="requires native frames")
@pytest.mark.parametrize("operator", ["+=", "= p +"])
def test_borrow_survives_call_exit_and_unwind(monkeypatch, operator):
    fn = _caller(operator)
    modes = ("plain", "edit", "double_edit", "trace", "edit_trace", "delete",
             "call_error", "edit_call_error", "add_error")
    expected = [_exercise(fn, mode) for mode in modes]

    def numeric(z):
        return z % 13

    numbers = [fn(i, 2.75, numeric) for i in range(200)]
    for name in ("_DEOPT_TRACE", "_DEOPT_TRACE_ADDRESS", "_SYNC_TRACE", "_SYNC_TRACE_ADDRESS"):
        monkeypatch.setattr(typed, name, getattr(typed, name))
    exits = typed.trace_deopts()
    syncs = typed.trace_syncs()
    typed.compile_typed(fn)
    try:
        assert [fn(i, 2.75, numeric) for i in range(200)] == numbers
        assert not exits
        assert sorted(row[0] for row in syncs.values()) == [200, 200]
        assert [_exercise(fn, mode) for mode in modes] == expected
    finally:
        typed._HANDLES.pop(fn).close()


def _loop(monkeypatch, *, optional=False, numeric=False, large=False, explicit=False):
    def block(offset, names, targets):
        ops = [NS(name=name, offset=offset+i) for i, name in enumerate(names.split())]
        return NS(operations=ops, edges=[NS(kind="jump", target=t) for t in targets])

    blocks = {
        0: block(0, "resume branch", [10, 20] if optional else [10]),
        10: block(10, "load load_attr store", [20]),
        20: block(20, "load load binary store jump", [0]),
    }
    if large:
        blocks[20] = block(20, "load " * typed.GENERIC_ENTRY_MIN_OPS + "jump", [0])
    else:
        op = blocks[20].operations[2]
        op.attributes = {"oparg": 0}
        op.results = [NS(id=1)]
    jump = blocks[20].operations[-1]
    jump.instruction = NS(opname="JUMP_BACKWARD")
    jump.attributes = {"argval": 0}
    plan = NS(graph=NS(entry=0, blocks=blocks), generic={11}, unsupported=set(),
              code=NS(co_name="example"), bad_blocks=set(), feedback={},
              values={1: typed.I64 if numeric else typed.OBJ})
    plan.region = typed.Plan.region.__get__(plan)
    plan._generic_call = typed.Plan._generic_call.__get__(plan)
    monkeypatch.setattr(typed, "LOOP_ENTRIES", True)
    monkeypatch.setattr(typed, "_emit_with_feedback", lambda *args, **kwargs: object())
    cache = None if explicit else NS(object_only=False)
    return typed._compile_ordinary_entries(plan, cache, {(4, jump.offset)}, True)


def test_short_loop_requires_a_local_path_or_arithmetic(monkeypatch):
    assert not _loop(monkeypatch)
    assert _loop(monkeypatch, optional=True)
    assert _loop(monkeypatch, numeric=True)
    assert _loop(monkeypatch, large=True)
    assert _loop(monkeypatch, explicit=True)

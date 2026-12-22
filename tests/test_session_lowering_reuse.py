"""Structural lowering follows the exact code, independently of each job's module."""
import gc
import sys
from types import ModuleType
from weakref import ref

import pytest

from recompyler import _session_native as native


@pytest.fixture
def session(monkeypatch):
    # Count actual lowering even when no persistent stencil recipe is available.
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "0")
    root = compile("import _fresh_ops\nresult = _fresh_ops.work(64)", "client.py", "exec")
    engine = native.start_session(root)
    if engine is None:
        pytest.skip("requires native session support")
    try:
        yield engine
    finally:
        engine.close()


def _run(session, body, offset):
    mod = ModuleType("_fresh_ops")
    mod.offset = offset
    exec(body, vars(mod))
    refs = ref(mod), ref(mod.work), ref(mod.work.__code__)
    sys.modules[mod.__name__] = mod
    try:
        session.begin([])
        namespace = {}
        try:
            exec(session.root, namespace)
        finally:
            session.end()
        assert session.region_hits == 1
        return namespace["result"], refs
    finally:
        del sys.modules[mod.__name__]


@pytest.mark.parametrize("source", [
    "    values = [i * 3 for i in range(n)]\n    return values[-1] + offset",
    "    acc = 0\n    for i in range(n): acc += i % 7\n    return acc + offset",
])
def test_fresh_library_functions_share_lowering_without_retaining_bindings(session, monkeypatch, source):
    from recompyler import _stencil_ranges as ranges

    emitted = []
    original = ranges.emit_ranges

    def count(code, *args):
        emitted.append(id(code))
        return original(code, *args)

    monkeypatch.setattr(ranges, "emit_ranges", count)
    body = compile("def work(n):\n" + source, "helper.py", "exec")
    for offset in (10, -14, 9):
        result, refs = _run(session, body, offset)
        assert result == 189 + offset
        gc.collect()
        assert refs[0]() is None and refs[1]() is None
    assert emitted == [id(refs[2]())]
    del body
    gc.collect()
    assert refs[2]() is None

    # The same path and name can contain a different schedule.
    changed = compile("def work(n):\n    values = [i * 5 for i in range(n)]\n"
                      "    return values[-1] + offset", "helper.py", "exec")
    result, _ = _run(session, changed, 1)
    assert result == 316 and len(emitted) == 2


def test_library_plan_rejects_nested_code_and_injected_operands():
    class Unhashable(type):
        def __hash__(self):
            pytest.fail("inspected user type")
        def __eq__(self, other):
            pytest.fail("compared user type")

    class Payload(metaclass=Unhashable):
        pass

    body = (lambda: 1).__code__
    assert native._literal_constants(body)
    for value in (body, Payload(), (Payload(),), lambda: 2):
        assert not native._literal_constants(body.replace(co_consts=(value,)))


def test_stale_identity_slot_cannot_lend_a_plan_to_changed_code(session):
    from recompyler._stencil_ops import _StencilPlan

    previous = (lambda: 2).__code__
    current = (lambda: 3).__code__
    # Simulate an allocator reusing a previous function's address.
    session.library_plans[id(current)] = _StencilPlan(previous)
    session.codes[id(current)] = current
    assert session.analysis(current).plan().code_ref() is current
    assert id(current) not in session.library_plans

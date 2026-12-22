"""Ordinary borrowed entry guards compare the active frame with the live owner."""
import sys
from types import FunctionType, ModuleType
import weakref

import pytest

from recompyler.ir import typed


pytestmark = pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")


@pytest.mark.parametrize("borrow", [False, True])
def test_entry_identity_after_replacement_and_collection(borrow):
    from recompyler.ir.fork_entry import install_function, stats

    def root():
        return marker

    def replacement():
        return 11

    code = root.__code__.replace()
    selected = FunctionType(code, {"marker": object()})
    twin = FunctionType(code, {"marker": object()})
    ref = weakref.ref(selected)
    handle = install_function(selected, count=True, borrow_guards=borrow)
    try:
        assert selected() is selected.__globals__["marker"]
        assert stats(handle)["calls"] == 1
        assert twin() is twin.__globals__["marker"]
        selected.__code__ = replacement.__code__
        assert selected() == 11
        assert twin() is twin.__globals__["marker"]
        assert stats(handle)["calls"] == 1

        selected.__code__ = code
        assert selected() is selected.__globals__["marker"]
        assert stats(handle)["calls"] == 2
        del selected
        assert ref() is None
        assert twin() is twin.__globals__["marker"]
        assert stats(handle)["calls"] == 2
        assert stats(handle)["decline"] >= 3
    finally:
        handle.close()


def test_lazy_entry_recovers_after_nonstandard_builtin_key(tmp_path, monkeypatch):
    import builtins
    from _recompyler_adapter import adapter
    from recompyler.ir import typed_cache

    module = ModuleType("lazy_entry")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec("def calc(a, b): return a + b * 3", vars(module))
    with typed_cache.TrainingRun() as training:
        for _ in range(100):
            module.calc(3, 4)
    assert training.publish([module.__name__], tmp_path)["published"] == 1

    comparisons = []

    class Key(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            comparisons.append(other)
            return str.__eq__(self, other)

    session = adapter.open_warm_cache((module.__name__,), str(tmp_path))
    try:
        key = Key("rp_lazy_entry_extra_key")
        assert session.stats["registered"] == 1
        vars(builtins)[key] = 1
        try:
            assert module.calc(3, 4) == 15
            assert session.stats["loaded"] == 0
            assert not comparisons
        finally:
            del vars(builtins)[key]
        assert module.calc(3, 4) == 15
        assert session.stats["loaded"] == 1
    finally:
        session.close()

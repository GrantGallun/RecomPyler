"""Native warm registration shares a pack while checking each live binding."""
import sys
from types import ModuleType

import pytest

from recompyler.ir import typed


pytestmark = pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
SOURCE = "def calc(x, y): return (x + y) * y + 3"


@pytest.fixture
def trained_main(tmp_path):
    from recompyler.ir import typed_cache

    module = ModuleType("__main__")
    exec(SOURCE, vars(module))
    with typed_cache.TrainingRun() as training:
        for _ in range(100):
            module.calc(1, 2)
    result = training.publish(["__main__"], tmp_path, modules={"__main__": module})
    assert result["published"] == 1
    return module


def test_existing_and_new_definitions_use_one_validated_pack(trained_main, tmp_path, monkeypatch):
    from _recompyler_adapter import adapter

    monkeypatch.setitem(sys.modules, "__main__", trained_main)
    session = adapter.open_warm_cache(("__main__",), str(tmp_path))
    try:
        initial = session.stats
        assert initial["registered"] == 1
        session.watch_main()
        assert session.stats["pack_ns"] == initial["pack_ns"]
        assert trained_main.calc(2, 4) == 27
        assert session.stats["loaded"] == 1

        # Same selector as the original, different literal. The lazy loader
        # must reject this function without invalidating the whole snapshot.
        exec(SOURCE.replace("+ 3", "+ 7"), vars(trained_main))
        assert trained_main.calc(2, 4) == 31
        assert session.stats["rejected"] == 1
        exec(SOURCE, vars(trained_main))
        assert trained_main.calc(2, 4) == 27
        assert session.stats["loaded"] == 2
    finally:
        session.close()


def test_watcher_does_not_reuse_snapshot_for_a_different_module_name(trained_main, tmp_path, monkeypatch):
    from _recompyler_adapter import adapter

    monkeypatch.setitem(sys.modules, "__main__", trained_main)
    session = adapter.open_warm_cache(("__main__",), str(tmp_path))
    try:
        assert session.stats["registered"] == 1
        trained_main.__name__ = "other_package.entry"
        session.watch_main()
        exec(SOURCE, vars(trained_main))
        assert trained_main.calc(2, 4) == 27
        assert session.stats["registered"] == 1
        assert session.stats["loaded"] == 0
    finally:
        session.close()


def test_binding_rechecks_general_dict_keys_without_callbacks(trained_main, tmp_path, monkeypatch):
    from _recompyler_adapter import adapter

    comparisons = []

    class Key(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            comparisons.append(other)
            return str.__eq__(self, other)

    def registered():
        session = adapter.open_warm_cache(("__main__",), str(tmp_path))
        try:
            return session.stats["registered"]
        finally:
            session.close()

    modules = dict(sys.modules)
    del modules["__main__"]
    key = Key("__main__")
    modules[key] = trained_main
    monkeypatch.setattr(sys, "modules", modules)
    assert registered() == 0
    assert not comparisons

    # The dictionary may retain a general table after removing the subclass.
    del modules[key]
    modules["__main__"] = trained_main
    assert registered() == 1

"""Cheap record admission and independent code generation for offline frames."""
import ast
import builtins
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


@pytest.fixture
def planner():
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))


@pytest.mark.parametrize("declaration", [
    "@decorate\nclass Item:",
    "class Item(Base, Other):",
    "class Item(metaclass=Meta):",
    "class Item[T]:",
    "class Item:\n    @property\n    def result(self): return self.data",
])
def test_unsupported_declarations_skip_record_imports(planner, monkeypatch, declaration):
    source = f"""import math
{declaration}
    def __init__(self):
        self.data = []
print(len(Item().data))
"""
    real = builtins.__import__

    def check(name, *args, **kwargs):
        assert name not in ("recompyler._native_graphs", "recompyler._native_records")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", check)
    assert planner["plan"](source) is None


def test_record_facts_only_check_active_declarations(planner):
    source = """class Branch:
    def unused(self):
        @decorator
        def nested(): return 1
    def __init__(self): self.items = [1]
print(Branch().items[0])
"""
    for values, empty in [("[1]", False), ("[]", True)]:
        tree = ast.parse(source.replace("[1]", values))
        facts = planner["_PlanFacts"](tree)
        assert facts.record_declarations
        assert facts.empty_list is empty


def test_graph_import_does_not_require_stencil_compilation(monkeypatch):
    import importlib.util
    from recompyler import _native_graphs, _stencil_ops
    from recompyler import _stencil_compile

    assert _stencil_ops.ST_HELPER_LOCAL_APPEND == _stencil_compile.ST_HELPER_LOCAL_APPEND
    real = builtins.__import__

    def check(name, *args, **kwargs):
        assert name.rsplit(".", 1)[-1] != "_stencil_compile"
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", check)
    spec = importlib.util.find_spec(_native_graphs.__name__)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


def test_offline_machine_level_and_cache_key(monkeypatch):
    from llvmlite import binding, ir
    from recompyler.ir import lower_llvm

    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    levels, keys, objects = [], [], []
    original = binding.Target.create_target_machine

    def track(self, **kwargs):
        levels.append(kwargs["opt"])
        return original(self, **kwargs)

    monkeypatch.setattr(binding.Target, "create_target_machine", track)
    cache = SimpleNamespace(key=lambda source, cpu, features, level: keys.append(level),
                            lookup=lambda key: b"cached")
    for shared in (False, True):
        lower_llvm._finish(SimpleNamespace(entry=0), ir.Module(), None,
                           SimpleNamespace(library=None), _object_only=True,
                           _object_callback=objects.append, _object_cache=cache,
                           _shared_frame=shared)
    assert levels == [3, 1]
    assert keys == [3, (3, "shared-frame", 1)]
    assert objects == [b"cached", b"cached"]

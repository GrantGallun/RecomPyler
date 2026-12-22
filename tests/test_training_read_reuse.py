"""Shared profile and object reads are scoped to a module publication."""
from collections import Counter
import dis
import sys
from types import ModuleType

import pytest

from recompyler.ir import typed


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_repeated_profiles_share_bytes_and_recheck_each_owner(tmp_path, monkeypatch):
    from recompyler import _stencil_cache
    from recompyler.ir import typed_cache

    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    names = ("trained_first", "trained_second")
    functions = []
    for name in names:
        module = ModuleType(name)
        monkeypatch.setitem(sys.modules, name, module)
        for fn in ("left", "right", "other"):
            exec(f"def {fn}(a, b): return (a + b) * b + 3", vars(module))
            functions.append(getattr(module, fn))

    with typed_cache.TrainingRun() as training:
        for _ in range(60):
            for fn in functions:
                fn(1, 2)
    feedback = {}
    for fn in functions:
        ops = dis.get_instructions(fn, adaptive=True)
        # Two distinct profiles produce the same object. The third function
        # has no feedback for the entry prologue.
        feedback[id(fn.__code__)] = {op.offset: op.opname for op in ops
                                     if fn.__name__ != "other" or op.offset}
    training.publish(names, tmp_path, feedback=feedback, shared=tmp_path)

    reads = Counter()
    read = _stencil_cache._read_blob
    checked = {}
    validate = typed_cache.NativeCache.entry_records

    def count(path):
        reads[path.suffix] += 1
        return read(path)

    def check(owner, header, objects):
        records = validate(owner, header, objects)
        checked[owner.function] = records[0][3]
        return records

    monkeypatch.setattr(_stencil_cache, "_read_blob", count)
    monkeypatch.setattr(typed_cache.NativeCache, "entry_records", check)
    result = training.publish(names, tmp_path, feedback=feedback, shared=tmp_path)
    assert result["published"] == len(functions) and result["compiled"] == 0
    assert reads[".rpo"] == 2 * len(names)
    assert reads[".rpi"] == len(names)
    for name in names:
        module = sys.modules[name]
        assert checked[module.left] is checked[module.right] is checked[module.other]

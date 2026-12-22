"""The session may share qualified frame exports across independent packs."""
import sys
from types import ModuleType

import pytest

from recompyler.ir import typed


@pytest.mark.skipif(not typed._on_fork(), reason="requires the Windows fork")
def test_frame_exports_keep_their_namespace_across_packages(tmp_path, monkeypatch):
    from _recompyler_adapter import adapter
    from recompyler.ir import _typed_image, typed_cache

    modules = [ModuleType(name) for name in ("alpha.ops", "beta.ops", "gamma.ops")]
    for i, module in enumerate(modules):
        monkeypatch.setitem(sys.modules, module.__name__, module)
        exec(f"def calc(x, y): return (x + y) * y + {i + 3}", vars(module))
    with typed_cache.TrainingRun() as training:
        for _ in range(100):
            for module in modules:
                module.calc(1, 2)

    prepare = _typed_image.prepare_image

    def unqualified_helper(*args):
        functions, image = prepare(*args)
        # Make an incompatible pack with valid checksums. A private helper
        # name must never resolve as an ordinary DLL export.
        symbols = image[-1]
        bare = tuple(name.removeprefix("rc_ir_frame_") for name in symbols)
        assert bare != symbols
        return functions, (*image[:-1], bare)

    for module in modules:
        with monkeypatch.context() as patch:
            if module is modules[1]:
                patch.setattr(_typed_image, "prepare_image", unqualified_helper)
            assert training.publish([module.__name__], tmp_path)["published"] == 1

    session = adapter.open_warm_cache(tuple(m.__name__ for m in modules), str(tmp_path))
    try:
        assert session.stats["registered"] == 3
        assert [m.calc(2, 4) for m in modules] == [27, 28, 29]
        assert session.stats["loaded"] == 2
        assert session.stats["rejected"] == 1
    finally:
        session.close()

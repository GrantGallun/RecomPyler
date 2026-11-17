"""RNG layout validation must not load the array/compiler stack at startup."""

import os
from pathlib import Path
import random
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_rng_import_and_layout_probe_need_only_stdlib():
    source = textwrap.dedent("""
        import random
        import sys

        sys.path.insert(0, sys.argv[1])
        forbidden = {"numpy", "numba", "llvmlite"}
        attempts = []

        class BlockCompilerStack:
            def find_spec(self, fullname, path=None, target=None):
                if fullname.split(".")[0] in forbidden:
                    attempts.append(fullname)
                    raise AssertionError("forbidden RNG startup import: " + fullname)

        sys.meta_path.insert(0, BlockCompilerStack())
        before = random.getstate()
        from recompyler import _rng
        assert _rng._LAYOUT is not None
        assert _rng._probe() == _rng._LAYOUT
        assert random.getstate() == before
        assert _rng.supported(random.Random(11))
        assert _rng.guards()
        assert not attempts, attempts
        assert not forbidden.intersection(sys.modules)
    """)
    options = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", source, str(ROOT / "src")],
        capture_output=True, text=True, timeout=30, **options,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("fallback", [False, True], ids=["native", "getstate"])
@pytest.mark.parametrize("draws", [0, 1, 311, 312, 313])
def test_rng_heap_roundtrip_preserves_words_position_and_gauss(monkeypatch, fallback, draws):
    import numpy as np
    from recompyler import _rng

    if fallback:
        monkeypatch.setattr(_rng, "_LAYOUT", None)
    else:
        assert _rng._LAYOUT is not None
    source = random.Random(2 ** 40 + 3)
    for _ in range(draws):
        source.random()
    source.gauss_next = 1.25
    state = source.getstate()
    block = _rng.state_of(source)
    assert block.dtype == np.dtype("int64")
    assert block.shape == (_rng.RNG_SLOTS,)
    assert tuple(int(word) for word in block[:_rng.N + 1]) == state[1]
    assert block[-1] == 0
    assert source.getstate() == state

    target = random.Random(7)
    target.gauss_next = -3.5
    reference = random.Random()
    reference.setstate((state[0], state[1], -3.5))
    handle = 7
    heap = np.full(handle + _rng.RNG_SLOTS + 5, -123, dtype=np.int64)
    heap[handle:handle + _rng.RNG_SLOTS] = block
    _rng.store(target, heap, handle)
    assert target.getstate() == reference.getstate()
    assert [target.random() for _ in range(1000)] == [reference.random() for _ in range(1000)]
    assert np.all(heap[:handle] == -123)
    assert np.all(heap[handle + _rng.RNG_SLOTS:] == -123)


@pytest.mark.parametrize("fallback", [False, True], ids=["native", "getstate"])
def test_rng_seed_flag_clears_saved_gauss(monkeypatch, fallback):
    from recompyler import _rng

    if fallback:
        monkeypatch.setattr(_rng, "_LAYOUT", None)
    target = random.Random(7)
    target.gauss_next = -3.5
    reference = random.Random(11)
    block = _rng.state_of(reference)
    block[-1] = 1
    _rng.store(target, block, 0)
    assert target.getstate() == reference.getstate()

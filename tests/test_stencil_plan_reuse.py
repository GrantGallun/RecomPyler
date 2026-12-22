"""Early page matches must keep all the ordinary binding and layout guards."""
import gc
import marshal
from types import SimpleNamespace
from weakref import ref

import pytest

from recompyler._stencil_cache import StencilCache


def _cache(tmp_path):
    calls = []
    adapter = SimpleNamespace(COMPILER_DIGEST="compiler", FRAME_CACHE_ABI=2,
                              executable_digest=lambda code: calls.append(id(code)) or "digest")
    return StencilCache(adapter, str(tmp_path), "build"), calls


def test_keys_are_weak_exact_and_track_configuration(tmp_path, monkeypatch):
    cache, calls = _cache(tmp_path)
    code = compile("x = 1", "a.py", "exec")
    other = code.replace()
    monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", "1")
    key = cache.key(code)
    assert cache.key(code) == key and calls == [id(code)]
    assert cache.key(other) == key and calls == [id(code), id(other)]
    monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", "0")
    assert cache.key(code) != key
    weak = ref(code)
    del code
    gc.collect()
    assert weak() is None


def test_decoded_entries_are_immutable_and_bounded(tmp_path):
    cache, _ = _cache(tmp_path)
    frozen = marshal.dumps(((1, 2), (b"data",)), 2)
    assert cache._unpack(frozen) is cache._unpack(frozen)
    mutable = marshal.dumps(((1, 2), [3]), 2)
    cache._unpack(mutable)[1].append(4)
    assert cache._unpack(mutable)[1] == [3]
    for i in range(100):
        cache._unpack(marshal.dumps((i,), 2))
    assert len(cache.decoded) <= 64


@pytest.fixture
def backend(monkeypatch):
    from _recompyler_adapter import adapter
    if not hasattr(adapter, "stencil_page_stats") or "plan_hits" not in adapter.stencil_page_stats():
        pytest.skip("needs native stencil plan support")
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "1")
    return adapter


def _program(factor):
    from recompyler._stencil_compile import compile_stencil
    ns = {}
    exec(f"""def apply(n):
    acc = 0
    for i in range(n):
        acc += (i * {factor}) % 83
    return acc""", ns)
    fn = ns["apply"]
    return fn, compile_stencil(fn)


def _run(adapter, factor):
    fn, spec = _program(factor)
    expect = fn(151)
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert fn(151) == expect and handle.owner.hits == 1
        return handle.owner.fusion, handle.owner.carried_loops
    finally:
        handle.close()


def test_skip_layout_across_fresh_functions_but_not_new_inputs(backend, monkeypatch):
    a = backend
    fusion = _run(a, 737)
    before = a.stencil_page_stats()
    assert _run(a, 737) == fusion
    hit = a.stencil_page_stats()
    assert hit["plan_hits"] == before["plan_hits"] + 1
    assert hit["stitched"] == before["stitched"]
    _run(a, 738)
    assert a.stencil_page_stats()["stitched"] == hit["stitched"] + 1
    monkeypatch.setenv("RECOMPYLER_STENCIL_FUSION", "0")
    assert _run(a, 737) == ((0, 0, 0, 0, 0), 0)
    assert a.stencil_page_stats()["stitched"] == hit["stitched"] + 2


def test_invalid_input_and_uncertified_page_cannot_use_a_plan(backend):
    a = backend
    _run(a, 999)
    fn, spec = _program(999)
    before = a.stencil_page_stats()
    args, slots, rows, flags, pc, extra = spec
    with pytest.raises(ValueError):
        a.install_stencil(fn, args, 1, rows, flags, pc, extra)
    extra[4][1] = 0
    a.install_stencil(fn, *spec).close()
    after = a.stencil_page_stats()
    assert after["plan_hits"] == before["plan_hits"]
    assert after["mapped"] == before["mapped"] + 1

"""A cached short range must not consume a future training opportunity."""
from types import SimpleNamespace

import pytest
from recompyler._native_discovery import _FunctionAnalysis
from recompyler._stencil_cache import StencilCache


def total(n):
    result = 0
    for i in range(n):
        result += i * i
    return result


def other(n):
    for i in range(n):
        pass


EDGES = (42,)
HINTS = ((24, "FOR_ITER_RANGE"),)


@pytest.fixture
def cache(tmp_path):
    def install(fn, *spec):
        return SimpleNamespace(obs=spec[5][4])

    adapter = SimpleNamespace(COMPILER_DIGEST="recipe", FRAME_CACHE_ABI=1,
                              executable_digest=lambda code: code.co_code, install_stencil=install)
    return StencilCache(adapter, str(tmp_path), "local")


def stage(cache, *, training=True, hits=1):
    obs = bytearray(24)
    obs[:4] = b"\1\1\1\1"
    extra = ((), (), 0, (), obs, (), (), ())
    spec = (((0, 0, 0),), 1, (), 1, 0, extra)
    handle = object()
    cache.stage(total, handle, (spec,))
    cache.finish(handle, hits, training=((0, None, 1), EDGES, HINTS) if training else None)


def restore(cache, n, fn=total):
    assert cache.restore(total) is None
    return cache.restore_sample(fn, _FunctionAnalysis(fn.__code__), n, 1024)


def test_reuse_gets_new_observations_and_checks_later_inputs(cache):
    stage(cache)
    first, sample, edges, hints = restore(cache, 80)
    assert (edges, hints) == (EDGES, HINTS)
    assert first.obs is sample[2] and first.obs == bytearray(b"\0\1\0\1" + bytes(20))
    short, bounds, obs = sample
    obs[0] = obs[2] = 1
    obs[8:] = (80).to_bytes(8, "little") * 2
    assert short(bounds, obs, 2, 1024)
    assert not short(bounds, obs, 16, 1024)
    obs[16:] = (1500).to_bytes(8, "little")
    assert not short(bounds, obs, 2, 1024)
    second, sample, _, _ = restore(cache, 72)
    assert second.obs is not first.obs and not second.obs[0] and not second.obs[2]


@pytest.mark.parametrize("value", [1024, 4096, 1 << 80, True, 0.5, None])
def test_decline_when_short_range_unproven(cache, value):
    stage(cache)
    assert restore(cache, value) is None
    assert cache.reused == 0


def test_reject_changed_code_and_shadowing(cache, monkeypatch):
    stage(cache)
    assert restore(cache, 70, other) is None
    monkeypatch.setitem(total.__globals__, "range", lambda n: ())
    assert restore(cache, 70) is None


def test_no_success_means_no_publication(cache):
    stage(cache, hits=0)
    assert not cache.store.dirty and cache.restore(total) is None
    assert cache.sample is None


def test_ordinary_recipe_stays_available(cache):
    stage(cache, training=False)
    stage(cache)
    assert cache.restore(total) is not None
    assert cache.reused == 1

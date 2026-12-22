"""Keep native pack delivery independent of stencil and discovery setup."""
from test_typed_run_cli import invoke, pytestmark, wait_for_publication


def test_cache_root_is_shared_and_respects_precedence(tmp_path, monkeypatch):
    import _recompyler_run as runner
    from recompyler import _cache_root
    from recompyler._stencil_cache import cache_root

    assert runner.cache_root is cache_root is _cache_root
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", "local")
    monkeypatch.setenv("RECOMPYLER_CACHE", "compiler")
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", "libraries")
    assert cache_root("explicit") == str(tmp_path / "explicit")
    assert cache_root() == str(tmp_path / "libraries")
    monkeypatch.delenv("RECOMPYLER_LIBRARY_CACHE")
    assert cache_root() == str(tmp_path / "compiler" / "recompyler" / "typed-run")
    monkeypatch.delenv("RECOMPYLER_CACHE")
    assert cache_root() == str(tmp_path / "local" / "recompyler" / "typed-run")


def test_native_pack_only_skips_stencil_import(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    monkeypatch.setenv("RECOMPYLER_ARRAY_LOOPS", "0")
    script = tmp_path / "main.py"
    script.write_text("""\
import sys
print("recompyler._stencil_cache" in sys.modules)
def transform(x):
    return x * 3
print(sum(map(transform, range(120))))
""")
    cold = invoke(tmp_path, script)
    assert cold.returncode == 0, cold.stderr
    assert cold.stdout.splitlines() == [b"True", b"21420"]
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script)
    assert warm.returncode == 0, warm.stderr
    assert b"mode=warm-cache modules=[__main__] hits=120 " in warm.stderr
    assert warm.stdout.splitlines() == [b"False", b"21420"]


def test_internal_module_filter_checks_complete_root_name():
    from _recompyler_run import _is_internal_module

    assert _is_internal_module(None)
    assert _is_internal_module("re")
    assert _is_internal_module("re._compiler")
    assert not _is_internal_module("records")
    assert not _is_internal_module("application.re")

"""Validate the portable bytecode loader without requiring a Windows build."""
import _imp
import importlib.util
import marshal
import os
import subprocess
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(sys.version_info[:2] != (3, 14), reason="CPython 3.14 launcher")


@pytest.fixture
def imports(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "tools" / "_recompyler_imports.py"
    spec = importlib.util.spec_from_file_location("_recompyler_imports", source)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = b"def answer(): return 41\n"
    entry = (importlib.util.source_hash(raw),
             marshal.dumps(compile(raw, "numpy.example", "exec", dont_inherit=True)))
    pack = SimpleNamespace(entries={"numpy.example": entry})
    monkeypatch.setitem(sys.modules, "_recompyler_numpy_pack", pack)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    root = tmp_path / "relocated folder" / "site-packages" / "numpy"
    root.mkdir(parents=True)
    file = root / "example.py"
    file.write_bytes(raw)
    return mod, file


def test_matching_source_uses_real_filename_and_does_not_need_pyc(imports):
    mod, file = imports
    spec = mod._hook(str(file.parent)).find_spec("numpy.example")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.answer() == 41
    assert module.answer.__code__.co_filename == module.__file__ == str(file)
    assert spec.loader.get_source(spec.name) == file.read_text()
    assert mod._CheckedSource.hits == mod._CheckedSource.numpy_hits == 1
    assert not Path(spec.cached).exists()


def test_equal_size_equal_time_edit_declines_embedded_code(imports):
    mod, file = imports
    loader = mod._hook(str(file.parent)).find_spec("numpy.example").loader
    before = file.stat()
    file.write_bytes(file.read_bytes().replace(b"41", b"42"))
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    namespace = {}
    exec(loader.get_code("numpy.example"), namespace)
    assert namespace["answer"]() == 42
    assert mod._CheckedSource.hits == 0


def test_missing_source_does_not_resurrect_module(imports):
    mod, file = imports
    loader = mod._hook(str(file.parent)).find_spec("numpy.example").loader
    file.unlink()
    with pytest.raises(FileNotFoundError):
        loader.get_code("numpy.example")


def test_extension_and_package_keep_precedence(imports):
    mod, file = imports
    ext = mod.external
    file.with_suffix(ext.EXTENSION_SUFFIXES[0]).touch()
    assert isinstance(mod._hook(str(file.parent)).find_spec("numpy.example").loader,
                      ext.ExtensionFileLoader)
    package = file.with_suffix("")
    package.mkdir()
    init = package / "__init__.py"
    init.write_bytes(b"value = 1")
    assert mod._hook(str(file.parent)).find_spec("numpy.example").origin == str(init)


def test_local_and_unrelated_directories_are_ignored(imports, tmp_path):
    mod, file = imports
    for path in (tmp_path / "numpy", file.parent.with_name("numpy_extra"), tmp_path / "code"):
        path.mkdir()
        with pytest.raises(ImportError):
            mod._hook(str(path))


def test_install_is_idempotent_and_respects_existing_finders(imports, monkeypatch):
    mod, file = imports
    custom = object()
    original = mod.external.FileFinder.path_hook(*mod.external._get_supported_file_loaders())
    monkeypatch.setattr(_imp, "is_frozen", lambda name: name == "_recompyler_numpy_pack")
    monkeypatch.setattr(sys, "path_hooks", [custom, original])
    monkeypatch.setattr(sys, "path_importer_cache", {sys._stdlib_dir: custom})
    mod.install()
    mod.install()
    assert sys.path_hooks == [custom, mod._hook, original]
    assert sys.path_importer_cache[sys._stdlib_dir] is custom


@pytest.mark.skipif(not os.getenv("RECOMPYLER_TEST_LAUNCHER"), reason="needs portable release")
def test_portable_session_frozen_package_and_custom_path(tmp_path):
    launcher = Path(os.environ["RECOMPYLER_TEST_LAUNCHER"]).resolve()
    script = tmp_path / "probe.py"
    script.write_text("""
import _imp, os, sys, recompyler
from recompyler import _session_native, _stencil_compile, _stencil_analysis, _session_policy
from recompyler import _element_graph, _storage, _stencil_ranges, _native_discovery
from recompyler import _native_tree, _native_driver, _native_link, _stencil_liveness, engine
assert recompyler.__doc__
assert os.path.dirname(recompyler.__file__) in recompyler.__path__
frozen = not os.environ.get('PYTHONPATH') and not sys.flags.optimize
assert _imp.is_frozen('_recompyler_native_run') == frozen
assert not _imp.is_frozen('_native_run')
for mod in (recompyler, _session_native, _stencil_compile, _stencil_analysis,
            _element_graph, _storage, _stencil_ranges, _native_discovery, _session_policy,
            _native_tree, _native_driver, _native_link, _stencil_liveness, engine):
    assert os.path.isfile(mod.__file__), mod.__file__
    assert os.path.samefile(os.path.dirname(mod.__file__), recompyler.__path__[0])
    expected = mod is not engine and frozen
    if _imp.is_frozen(mod.__name__) != expected:
        raise AssertionError(mod.__name__)
print("ok")
""", encoding="utf8")
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    for options in ({}, {"PYTHONPATH": str(tmp_path)}, {"PYTHONOPTIMIZE": "1"}):
        result = subprocess.run([launcher, "session", "--native", "--repeat", "1", script],
                                cwd=tmp_path, capture_output=True, env=clean | options, timeout=30)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == b"ok"

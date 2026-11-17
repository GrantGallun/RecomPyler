"""Build-time bytecode must work with runtime writes disabled and reject stale source."""

import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "precompile_runtime.py"


def run_python(*args, cwd=None):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    options = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS
    return subprocess.run(
        [sys.executable, *map(str, args)], cwd=cwd, env=env,
        capture_output=True, text=True, timeout=30, **options,
    )


@pytest.fixture
def package(tmp_path):
    source_root = tmp_path / "src"
    package = source_root / "recompyler"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("from .value import VALUE\n", encoding="utf-8")
    (package / "value.py").write_text("VALUE = 11\n", encoding="utf-8")
    return source_root


def precompile(source_root):
    result = run_python("-B", TOOL, "--source-root", source_root)
    assert result.returncode == 0, result.stdout + result.stderr


def imported_value(source_root, *, reject_compile):
    source = textwrap.dedent("""
        import sys
        sys.path.insert(0, sys.argv[1])
        compiles = []
        def audit(event, args):
            if event == "compile":
                compiles.append(args[1])
                if sys.argv[2] == "reject":
                    raise AssertionError("runtime compiled source: " + str(args[1]))
        sys.addaudithook(audit)
        import recompyler
        print(recompyler.VALUE, len(compiles))
    """)
    return run_python("-B", "-I", "-S", "-c", source, source_root,
                      "reject" if reject_compile else "allow")


def test_precompile_allows_fresh_import_without_compile_or_runtime_writes(package):
    # An unrelated project module must never be executed or compiled by this tool.
    (package / "other.py").write_text("this is not Python syntax!\n", encoding="utf-8")
    # A runtime exception is legal source: precompilation must not execute it.
    (package / "recompyler" / "unimported.py").write_text(
        "raise RuntimeError('package source executed during build')\n", encoding="utf-8")
    precompile(package)
    result = imported_value(package, reject_compile=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "11 0"


def test_checked_cache_rejects_same_size_same_timestamp_source_edit(package):
    precompile(package)
    source = package / "recompyler" / "value.py"
    before = source.stat()
    source.write_text("VALUE = 22\n", encoding="utf-8")
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert source.stat().st_size == before.st_size
    assert source.stat().st_mtime_ns == before.st_mtime_ns
    result = imported_value(package, reject_compile=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "22 1"
    precompile(package)
    result = imported_value(package, reject_compile=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "22 0"


def test_precompile_reports_invalid_package_source(package):
    (package / "recompyler" / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    result = run_python("-B", TOOL, "--source-root", package)
    assert result.returncode != 0
    assert "SyntaxError" in result.stdout + result.stderr


def test_precompile_ignores_inherited_cache_prefix(package, monkeypatch):
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(package.parent / "relocated-cache"))
    precompile(package)
    result=imported_value(package,reject_compile=True)
    assert result.returncode==0,result.stdout+result.stderr
    assert list((package / "recompyler" / "__pycache__").glob("*.pyc"))


def test_build_ext_refreshes_runtime_bytecode_after_native_build(package, monkeypatch):
    from setuptools import Distribution
    import setuptools
    from setuptools.command.build_ext import build_ext

    project = package.parent
    shutil.copy2(ROOT / "setup.py", project / "setup.py")
    captured = {}
    monkeypatch.setattr(setuptools, "setup", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setitem(sys.modules, "numpy", None)
    calls = []

    def native_build(command):
        calls.append(command)
        # Source produced during the native build must also be cached afterwards.
        (package / "recompyler" / "value.py").write_text("VALUE = 33\n", encoding="utf-8")

    monkeypatch.setattr(build_ext, "run", native_build)
    runpy.run_path(str(project / "setup.py"))
    command = captured.get("cmdclass", {}).get("build_ext", build_ext)(Distribution())
    prefix=str(package.parent / "relocated-cache")
    monkeypatch.setattr(sys,"pycache_prefix",prefix)
    command.run()
    assert sys.pycache_prefix==prefix
    assert calls == [command]
    result = imported_value(package, reject_compile=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "33 0"


def test_build_ext_dry_run_does_not_write_bytecode(package, monkeypatch):
    from setuptools import Distribution
    import setuptools
    from setuptools.command.build_ext import build_ext

    project = package.parent
    shutil.copy2(ROOT / "setup.py", project / "setup.py")
    captured = {}
    monkeypatch.setattr(setuptools, "setup", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setitem(sys.modules, "numpy", None)
    monkeypatch.setattr(build_ext, "run", lambda command: None)
    runpy.run_path(str(project / "setup.py"))
    command = captured.get("cmdclass", {}).get("build_ext", build_ext)(Distribution())
    command.dry_run = True
    command.run()
    assert not list(package.rglob("*.pyc"))

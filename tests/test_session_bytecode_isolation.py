"""Automatic jobs must isolate ordinary source loaders from caller bytecode."""
from importlib.util import cache_from_source
import os
from pathlib import Path
import py_compile
import subprocess
import sys
from types import SimpleNamespace

import pytest

from recompyler import _session


@pytest.fixture
def project(tmp_path, monkeypatch):
    if sys.flags.safe_path:
        pytest.skip("project imports require the script directory on sys.path")
    root = tmp_path / "project"
    root.mkdir()
    main = root / "app.py"
    helper = root / "rp_isolated_amount.py"
    other = root / "rp_isolated_fee.py"
    main.write_bytes(b"import rp_isolated_amount, rp_isolated_fee\n"
                     b"print(rp_isolated_amount.value, rp_isolated_fee.value)\n")
    # Explicit encodings deliberately take the real Python loader, even
    # with working native notifications and an otherwise eligible helper.
    helper.write_bytes(b"# coding: latin-1\nvalue = 1\n")
    other.write_bytes(b"# coding: latin-1\nvalue = 8\n")
    prefix = str(tmp_path / "caller-cache")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("RECOMPYLER_ARRAY_LOOPS", "0")
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", prefix)
    monkeypatch.setattr(sys, "pycache_prefix", prefix)

    seen = []

    class Observer:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == helper.stem:
                seen.append((sys.pycache_prefix, sys.dont_write_bytecode))

    monkeypatch.setattr(sys, "meta_path", [Observer(), *sys.meta_path])
    args = SimpleNamespace(state="auto", script=str(main), arrays=False, no_jit=False,
                           jobs="-", repeat=None, preload_numpy=False, native=False, stats=True)
    return args, helper, other, seen


@pytest.mark.parametrize("disabled", [False, True])
def test_fallback_imports_and_changed_child_ignore_caller_bytecode(
        project, monkeypatch, capfd, disabled):
    args, helper, other, seen = project
    prefix = sys.pycache_prefix
    monkeypatch.setattr(sys, "dont_write_bytecode", disabled)
    if disabled:
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    else:
        monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    stale = {}
    uncached = []
    # Seed both locations so simply clearing the prefix cannot pass.
    for location in (None, prefix):
        with monkeypatch.context() as cache:
            cache.setattr(sys, "pycache_prefix", location)
            path = Path(py_compile.compile(str(helper), doraise=True,
                                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP))
            stale[path] = path.read_bytes(), path.stat().st_mtime_ns
            uncached.append(Path(cache_from_source(str(other))))
    saved = helper.stat()

    def edit(value):
        helper.write_bytes(f"# coding: latin-1\nvalue = {value}\n".encode())
        os.utime(helper, ns=(saved.st_atime_ns, saved.st_mtime_ns))

    def jobs(args):
        for value in (None, None, 9, 4):
            assert sys.pycache_prefix == prefix and sys.dont_write_bytecode is disabled
            if value is not None:
                edit(value)
            yield "auto", []
        # A main-script change must also isolate its unchanged imports.
        main = Path(args.script)
        before = main.stat()
        main.write_bytes(main.read_bytes().replace(b"amount.value, rp_isolated_fee.value",
                                                   b"fee.value, rp_isolated_amount.value"))
        os.utime(main, ns=(before.st_atime_ns, before.st_mtime_ns))
        yield "auto", []

    edit(4)
    monkeypatch.setattr(_session, "_jobs", jobs)
    assert _session.run_session(args) == 0
    out, err = capfd.readouterr()
    assert out.splitlines() == ["4 8", "4 8", "9 8", "4 8", "8 4"]
    assert err.count("state=local") == 3 and err.count("reason=changed-helper") == 1
    assert err.count("reason=changed-script") == 1
    assert len(seen) == 3
    for private, flag in seen:
        assert private != prefix and flag is disabled
        assert not Path(private).exists()
    assert sys.pycache_prefix == prefix and sys.dont_write_bytecode is disabled
    for path, original in stale.items():
        assert (path.read_bytes(), path.stat().st_mtime_ns) == original
    assert not any(path.exists() for path in uncached)


@pytest.mark.parametrize("disabled", [False, True])
def test_failed_fallback_import_restores_flags_and_removes_private_cache(
        project, monkeypatch, disabled):
    args, helper, other, seen = project
    prefix = sys.pycache_prefix
    monkeypatch.setattr(sys, "dont_write_bytecode", disabled)
    other.write_bytes(b"# coding: latin-1\nvalue = 1 // 0\n")
    args.jobs, args.repeat, args.script_args = None, 1, []
    with pytest.raises(ZeroDivisionError):
        _session.run_session(args)
    assert sys.pycache_prefix == prefix and sys.dont_write_bytecode is disabled
    assert len(seen) == 1 and seen[0][1] is disabled
    assert not Path(seen[0][0]).exists()
    for source in (helper, other):
        assert source.stem not in sys.modules
        assert not Path(cache_from_source(str(source))).exists()
    assert not (helper.parent / "__pycache__").exists()


@pytest.mark.parametrize("disabled", [False, True])
def test_cold_interpreter_cleans_private_prefix_without_tempfile_preload(
        project, tmp_path, disabled):
    # Pytest itself imports tempfile. Exercise allocation and cleanup in
    # an interpreter without that preload, with and without real .pyc files.
    args, _, _, _ = project
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    probe = """
import os, sys
from types import SimpleNamespace
from recompyler import _session
assert 'tempfile' not in sys.modules
disabled = sys.argv[2] == 'True'
sys.dont_write_bytecode = disabled
prefix = sys.pycache_prefix
created = []
def observe(event, args):
    if event == 'tempfile.mkdtemp':
        created.append(args[0])
sys.addaudithook(observe)
args = SimpleNamespace(state='auto', script=sys.argv[1], arrays=False, no_jit=True,
                       jobs=None, repeat=2, script_args=[], preload_numpy=False,
                       native=False, stats=True)
assert _session.run_session(args) == 0
assert sys.pycache_prefix == prefix and sys.dont_write_bytecode is disabled
assert created and all(not os.path.exists(path) for path in created)
"""
    result = subprocess.run([sys.executable, "-S", "-B", "-c", probe, args.script, str(disabled)],
                            env=dict(os.environ, TMPDIR=str(scratch)), capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [b"1 8", b"1 8"]
    assert result.stderr.count(b"state=local") == 2
    assert not list(scratch.iterdir())

"""Auto decisions are tied to the exact source snapshot used for analysis."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from recompyler import _session_policy as routing, _source_guard


def _load(path, *, native=True):
    raw, guard = routing.SessionPolicy.read_source(str(path), native=native)
    return routing.SessionPolicy(raw, str(path), guard=guard)


def _replace_digit(path):
    stamp = path.stat()
    old = path.read_bytes()
    assert b"3" in old
    path.write_bytes(old.replace(b"3", b"8"))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert path.stat().st_mtime_ns == stamp.st_mtime_ns


def _sources(tmp_path):
    main = tmp_path / "main.py"
    helper = tmp_path / "local_counter.py"
    main.write_bytes(b"import local_counter\nprint(local_counter.value + 3)\n")
    helper.write_bytes(b"value = 3\n")
    return main, helper


def _adapter(monkeypatch, reader):
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    monkeypatch.setitem(sys.modules, "_recompyler_adapter",
                        SimpleNamespace(adapter=SimpleNamespace(source_stamp=reader)))


@pytest.mark.parametrize("index", [0, 1])
def test_auto_same_size_and_timestamp_fallback(monkeypatch, tmp_path, index):
    files = _sources(tmp_path)
    _adapter(monkeypatch, lambda path: None)
    policy = _load(files[0])
    assert policy.choose([])[0] == "local"
    _replace_digit(files[index])
    assert policy.choose([]) == ("process", ("changed-script", "changed-helper")[index])
    files[index].unlink()
    assert policy.choose([]) == ("process", ("missing-script", "missing-helper")[index])


def test_local_and_changed_helper_ignore_stale_timestamp_pyc(tmp_path, monkeypatch, capfd):
    import py_compile
    from recompyler import _session

    script, helper = _sources(tmp_path)
    cached = Path(py_compile.compile(str(helper), doraise=True,
                                   invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP))
    original = cached.read_bytes()
    stamp = helper.stat()
    prefix = sys.pycache_prefix
    _replace_digit(helper)

    def jobs(args):
        yield "auto", []
        assert sys.pycache_prefix == prefix
        helper.write_bytes(b"value = 9\n")
        os.utime(helper, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        yield "auto", []

    monkeypatch.setattr(_session, "_jobs", jobs)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    args = SimpleNamespace(state="auto", script=str(script), arrays=False, no_jit=True,
                           jobs="-", repeat=None, preload_numpy=False, native=False, stats=True)
    assert _session.run_session(args) == 0
    out, err = capfd.readouterr()
    assert out.splitlines() == ["11", "12"]
    assert "state=local" in err and "reason=changed-helper" in err
    assert sys.pycache_prefix == prefix and cached.read_bytes() == original


def test_live_stamps_do_not_reopen_sources_or_reimport_adapter(monkeypatch, tmp_path):
    main, helper = _sources(tmp_path)
    stamps = {str(p): (1, i, 2, 3, p.stat().st_size)
              for i, p in enumerate((main, helper), 1)}
    _adapter(monkeypatch, stamps.get)
    policy = _load(main)
    monkeypatch.setitem(sys.modules, "_recompyler_adapter", None)
    monkeypatch.setattr(_source_guard, "open", lambda *a, **kw: pytest.fail("reread"), raising=False)
    for _ in range(3):
        assert policy.choose([])[0] == "local"
    stamps[str(helper)] = (1, 2, 4, 3, helper.stat().st_size)
    assert policy.choose([]) == ("process", "changed-helper")
    stamps[str(main)] = (2, 1, 2, 3, main.stat().st_size)
    assert policy.choose([]) == ("process", "changed-script")


@pytest.mark.parametrize("index", [0, 1])
def test_replacement_between_read_and_second_stamp(monkeypatch, tmp_path, index):
    files = _sources(tmp_path)
    target = files[index]
    calls = 0

    def stamp(filename):
        nonlocal calls
        path = Path(filename)
        if path == target:
            calls += 1
            if calls == 2:
                _replace_digit(path)
        version = 2 if path == target and calls >= 2 else 1
        return 1, 1, version, 3, path.stat().st_size

    _adapter(monkeypatch, stamp)
    policy = _load(files[0])
    assert policy.choose([]) == ("process", ("changed-script", "changed-helper")[index])


def test_valid_stamp_becoming_unavailable_rechecks_content(monkeypatch, tmp_path):
    path, _ = _sources(tmp_path)
    stamps = {str(path): (1, 2, 3, 4, path.stat().st_size)}
    _adapter(monkeypatch, stamps.get)
    policy = _load(path)
    stamps.clear()
    assert policy.choose([])[0] == "local"
    _replace_digit(path)
    assert policy.choose([]) == ("process", "changed-script")


def test_disabled_jit_uses_pure_content_checks(monkeypatch, tmp_path):
    path, _ = _sources(tmp_path)
    _adapter(monkeypatch, lambda path: pytest.fail("native query"))
    cli = _load(path, native=False)
    monkeypatch.setenv("RECOMPYLER_JIT", "0")
    env = _load(path)
    _replace_digit(path)
    for policy in (cli, env):
        assert policy.choose([]) == ("process", "changed-script")


@pytest.mark.parametrize("index", [0, 1])
def test_native_stamp_detects_restored_timestamp(monkeypatch, tmp_path, index):
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    files = _sources(tmp_path)
    path = files[0]
    reader = routing._stamp_reader(True)
    if reader is None or reader(str(path)) is None:
        pytest.skip("needs per-file update sequence numbers on this filesystem")
    policy = _load(path)
    assert policy.guard.stamp is not None
    assert policy.choose([])[0] == "local"
    _replace_digit(files[index])
    assert policy.choose([]) == ("process", ("changed-script", "changed-helper")[index])

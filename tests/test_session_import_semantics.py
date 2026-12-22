"""Black-box import semantics for repeated automatic session jobs."""
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from recompyler import _session


@pytest.fixture
def run(tmp_path, monkeypatch):
    if sys.flags.safe_path:
        pytest.skip("project imports require the script directory on sys.path")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("RECOMPYLER_ARRAY_LOOPS", "0")
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    script = tmp_path / "main.py"

    def execute(source, jobs, *, no_jit=False):
        script.write_bytes(source.encode())
        monkeypatch.setattr(_session, "_jobs", lambda args: (("auto", argv) for argv in jobs))
        args = SimpleNamespace(state="auto", script=str(script), arrays=False, no_jit=no_jit,
                               jobs="-", repeat=None, preload_numpy=False, native=False, stats=True)
        return _session.run_session(args)
    return execute


@pytest.mark.parametrize("no_jit", [False, True])
def test_aliases_share_one_initialization_per_job_and_fresh_globals(tmp_path, run, capfd, no_jit):
    helper = tmp_path / "rp_shared_name.py"
    helper.write_bytes(b"""\
import sys
print('init', __name__, __file__, sys.argv[1])
base = int(sys.argv[1])
def cost(x):
    return base + x
""")
    source = """\
import rp_shared_name as first
import rp_shared_name as second
first.base += 1
print(second.cost(3))
"""
    assert run(source, [["4"], ["8"], ["4"]], no_jit=no_jit) == 0
    out, err = capfd.readouterr()
    assert out.splitlines() == [
        f"init rp_shared_name {helper} 4", "8",
        f"init rp_shared_name {helper} 8", "12",
        f"init rp_shared_name {helper} 4", "8",
    ]
    assert err.count("state=local") == 3
    assert "rp_shared_name" not in sys.modules


def test_import_order_and_inactive_branch(tmp_path, run, capfd):
    (tmp_path / "rp_first.py").write_bytes(b"print('first')\n")
    (tmp_path / "rp_second.py").write_bytes(b"print('second')\n")
    source = """\
import sys
print('begin')
if sys.argv[1] == 'load':
    import rp_second
    print('between')
    import rp_first
print('end')
"""
    assert run(source, [["skip"], ["load"], ["skip"], ["load"]]) == 0
    out, err = capfd.readouterr()
    assert out.splitlines() == ["begin", "end", "begin", "second", "between", "first", "end"] * 2
    assert err.count("state=local") == 2 and err.count("state=shared") == 2


@pytest.mark.parametrize("change", ["restored-time", "package"])
def test_import_target_changes_then_returns(tmp_path, run, capfd, change):
    helper = tmp_path / "rp_amount.py"
    helper.write_bytes(b"amount = 7\n")
    stamp = helper.stat()

    def save(value):
        helper.write_bytes(f"amount = {value}\n".encode())
        os.utime(helper, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    def jobs():
        yield []
        yield []
        if change == "package":
            package = helper.with_suffix("")
            package.mkdir()
            init = package / "__init__.py"
            init.write_bytes(b"amount = 9\n")
        else:
            save(9)
        yield []
        if change == "package":
            init.unlink()
        else:
            save(7)
        yield []

    assert run("import rp_amount\nprint(rp_amount.amount)\n", jobs()) == 0
    out, err = capfd.readouterr()
    assert out.splitlines() == ["7", "7", "9", "7"]
    assert err.count("state=local") == 3 and "reason=changed-helper" in err


@pytest.mark.parametrize("kind", ["meta", "path"])
def test_custom_finder_inserted_between_jobs_wins(tmp_path, run, capfd, monkeypatch, kind):
    helper = tmp_path / "rp_custom.py"
    helper.write_bytes(b"value = 1\n")
    other = tmp_path / "alternate.py"
    other.write_bytes(b"value = 2\n")

    class Finder:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == helper.stem:
                return importlib.util.spec_from_file_location(fullname, other)

    monkeypatch.setattr(sys, "meta_path", sys.meta_path.copy())
    monkeypatch.setattr(sys, "path_importer_cache", sys.path_importer_cache.copy())

    def jobs():
        yield []
        finder = Finder()
        with monkeypatch.context() as hooks:
            if kind == "meta":
                hooks.setattr(sys, "meta_path", [finder, *sys.meta_path])
            else:
                hooks.setitem(sys.path_importer_cache, str(tmp_path), finder)
            yield []
            if kind == "path":
                assert sys.path_importer_cache[str(tmp_path)] is finder
        yield []

    assert run("import rp_custom\nprint(rp_custom.value)\n", jobs()) == 0
    out, err = capfd.readouterr()
    assert out.splitlines() == ["1", "2", "1"]
    assert err.count("state=local") == 3


def test_failed_import_restores_loader_and_job_state(tmp_path, run, capfd):
    (tmp_path / "rp_before.py").write_bytes(b"print('before')\n")
    helper = tmp_path / "rp_fail.py"
    helper.write_bytes(b"import sys\nprint('inside')\nprint(4 // int(sys.argv[1]))\n")
    meta, hooks = sys.meta_path.copy(), sys.path_hooks.copy()
    path, prefix = sys.path, sys.pycache_prefix
    main = sys.modules["__main__"]
    with pytest.raises(ZeroDivisionError) as failure:
        run("import rp_before, rp_fail\n", [["2"], ["0"]])
    assert failure.traceback[-1].path == helper
    assert failure.traceback[-1].lineno == 2  # pytest traceback lines start at zero.
    assert capfd.readouterr().out.splitlines() == ["before", "inside", "2", "before", "inside"]
    assert "rp_before" not in sys.modules and "rp_fail" not in sys.modules
    assert sys.path is path and sys.pycache_prefix == prefix
    assert sys.meta_path == meta and sys.path_hooks == hooks
    assert sys.modules["__main__"] is main

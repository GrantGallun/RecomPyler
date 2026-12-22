"""An engine miss is a request to plan, never permission to execute."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path

import pytest

from recompyler.engine import NativeEngine


@pytest.fixture
def launcher(tmp_path):
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("requires a portable Windows launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")
    return Path(exe).resolve(), env


SOURCE = "import sys\ndef f(x): return x * x\nprint(f(int(sys.argv[1])))\n"


def test_worker_retry_rechecks_script_after_publication(launcher, tmp_path):
    exe, env = launcher
    app = tmp_path / "app.py"
    app.write_text(SOURCE)
    (tmp_path / "replacement.py").write_text(SOURCE.replace("x * x", "x + x"))
    del env["PYTHONNOUSERSITE"]
    env["PYTHONUSERBASE"] = str(tmp_path / "user")
    user = tmp_path / "user" / "Python314" / "site-packages"
    user.mkdir(parents=True)
    (user / "sitecustomize.py").write_text("""
import _recompyler_fork as adapter
import os
old = adapter.launch_prepared
def retry(handles):
    if os.path.exists('replacement.py'):
        os.replace('replacement.py', 'app.py')
    return old(handles)
adapter.launch_prepared = retry
""")
    with NativeEngine(exe, env=env) as worker:
        # The first child planned the old bytes. Its final source check
        # must decline before output so Python runs the replacement once.
        for route in ("child", "child", "native", "reused"):
            r = worker.run(app, ["7"], cwd=tmp_path, timeout=20)
            assert r == (0, b"14\r\n", b"", route)
        app.write_text(SOURCE)
        r = worker.run(app, ["7"], cwd=tmp_path, timeout=20)
        assert r == (0, b"49\r\n", b"", "native")


def test_competing_workers_publish_the_same_source(launcher, tmp_path):
    exe, env = launcher
    app = tmp_path / "app.py"
    app.write_text(SOURCE)

    def run(value):
        with NativeEngine(exe, env=env) as worker:
            r = worker.run(app, [str(value)], cwd=tmp_path, timeout=20)
            assert r.route in ("child", "native")
            assert r[:3] == (0, f"{value * value}\r\n".encode(), b"")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run, range(3, 7)))
    with NativeEngine(exe, env=env) as worker:
        assert worker.run(app, ["8"], timeout=20) == (0, b"64\r\n", b"", "native")


@pytest.mark.parametrize("variable", ["RECOMPYLER_LIBRARY_CACHE", "RECOMPYLER_CACHE", "LOCALAPPDATA"])
def test_recipe_directory_absence_is_only_a_cold_miss(launcher, tmp_path, variable):
    exe, env = launcher
    del env["RECOMPYLER_LIBRARY_CACHE"]
    root = tmp_path / "new cache"
    env[variable] = str(root)
    if variable != "RECOMPYLER_LIBRARY_CACHE":
        root = root / "recompyler" / "typed-run"
    recipes = root / "native-run"
    app = tmp_path / "app.py"
    app.write_text(SOURCE)
    with NativeEngine(exe, env=env) as worker:
        assert not recipes.exists()
        assert worker.run(app, ["3"]) == (0, b"9\r\n", b"", "child")
        assert worker.run(app, ["4"]) == (0, b"16\r\n", b"", "native")

        # A resident image survives disk cleanup. Its source check must
        # still catch a same-size replacement with the original timestamp.
        recipes.rename(root / "previous")
        assert worker.run(app, ["5"]) == (0, b"25\r\n", b"", "reused")
        old = app.stat()
        app.write_text(SOURCE.replace("x * x", "x + x"))
        os.utime(app, ns=(old.st_atime_ns, old.st_mtime_ns))
        assert worker.run(app, ["6"]) == (0, b"12\r\n", b"", "child")
        assert worker.run(app, ["7"]) == (0, b"14\r\n", b"", "native")

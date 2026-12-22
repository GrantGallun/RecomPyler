"""Closed local imports must follow current Python bindings across applications."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


@pytest.fixture
def settings(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to a portable Windows exe")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return Path(launcher).resolve(), env


@pytest.fixture
def engine(settings):
    exe, env = settings
    with NativeEngine(exe, env=env) as worker:
        yield worker


def driver(root, statement="from rp_units import convert as scale", callee="scale"):
    script = root / "prices.py"
    script.write_text(f"""\
import sys
{statement}
def bill(x):
    return {callee}(x) + 2
print(bill(int(sys.argv[1])))
""", encoding="utf-8")
    return script


def library(root, offset=3):
    path = root / "rp_units.py"
    path.write_text(f"def convert(x): return x * x + {offset}\n", encoding="utf-8")
    return path


def expect(worker, script, arg, route, value, *, cwd=None):
    result = worker.run(script, [str(arg)], cwd=cwd, timeout=20)
    assert result.route == route, result
    assert result.returncode == 0 and not result.stderr, result
    assert result.stdout.splitlines() == [str(value).encode()], result


@pytest.mark.parametrize("binding,callee", [
    ("from rp_units import convert as scale", "scale"),
    ("import rp_units as units", "units.convert"),
])
def test_matching_driver_bytes_resolve_distinct_local_bindings(engine, tmp_path, binding, callee):
    first = tmp_path / "north office"
    second = tmp_path / "south office"
    first.mkdir()
    second.mkdir()
    left = driver(first, binding, callee)
    right = driver(second, binding, callee)
    assert left.read_bytes() == right.read_bytes()
    library(first, 3)
    library(second, 9)
    # The script directory, not the caller's cwd, supplies the imports.
    for path, cwd, offset in [(left, second, 3), (right, first, 9)]:
        expect(engine, path, 3, "child", 9 + offset + 2, cwd=cwd)
        expect(engine, path, 4, "native", 16 + offset + 2, cwd=cwd)
        expect(engine, path, -7, "reused", 49 + offset + 2, cwd=cwd)
    expect(engine, left, 1, "reused", 6, cwd=second)
    expect(engine, right, 1, "reused", 12, cwd=first)


@pytest.mark.parametrize("binding,callee", [
    ("from rp_rates.units import convert as scale", "scale"),
    ("import rp_rates.units as units", "units.convert"),
])
def test_nested_package_edit_and_revert_without_stamp_change(engine, tmp_path, binding, callee):
    pkg = tmp_path / "rp_rates"
    pkg.mkdir()
    (pkg / "__init__.py").write_bytes(b"")
    (pkg / "units.py").write_text(
        "from .fees import extra\n"
        "def convert(value): return extra(value) * 2\n")
    leaf = pkg / "fees.py"
    source = b"def extra(n): return n + 3\n"
    leaf.write_bytes(source)
    script = driver(tmp_path, binding, callee)
    expect(engine, script, 1, "child", 10)
    expect(engine, script, 2, "native", 12)
    expect(engine, script, 3, "reused", 14)

    stamp = leaf.stat()
    leaf.write_bytes(source.replace(b"3", b"7"))
    os.utime(leaf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert leaf.stat().st_size == stamp.st_size
    expect(engine, script, 3, "child", 22)
    expect(engine, script, 4, "native", 24)
    expect(engine, script, 5, "reused", 26)
    leaf.write_bytes(source)
    os.utime(leaf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    expect(engine, script, 5, "reused", 18)


def test_failed_arguments_execute_python_once_and_preserve_image(engine, tmp_path):
    script = driver(tmp_path)
    library(tmp_path)
    expect(engine, script, 2, "child", 9)
    expect(engine, script, 3, "native", 14)
    expect(engine, script, "1_002", "child", 1002 ** 2 + 5)
    expect(engine, script, 2 ** 40, "child", 2 ** 80 + 5)
    result = engine.run(script, ["not an integer"], timeout=20)
    assert result.route == "child" and result.returncode == 1 and not result.stdout
    assert result.stderr.count(b"ValueError:") == 1
    expect(engine, script, -5, "reused", 30)


def test_new_package_shadows_existing_module_before_any_output(engine, tmp_path):
    script = driver(tmp_path)
    library(tmp_path)
    expect(engine, script, 2, "child", 9)
    expect(engine, script, 2, "native", 9)
    package = tmp_path / "rp_units"
    package.mkdir()
    (package / "__init__.py").write_text(
        "print('package initialized')\n"
        "def convert(x): return x + 100\n")
    for arg in (3, 4):
        result = engine.run(script, [str(arg)], timeout=20)
        assert result.route == "child" and result.returncode == 0 and not result.stderr, result
        assert result.stdout.splitlines() == [b"package initialized", str(arg + 102).encode()]


def test_package_initializer_cannot_be_skipped_after_install(engine, tmp_path):
    pkg = tmp_path / "rp_rates"
    pkg.mkdir()
    init = pkg / "__init__.py"
    init.write_bytes(b"")
    (pkg / "units.py").write_text("def convert(x): return x - 1\n")
    script = driver(tmp_path, "from rp_rates.units import convert as scale")
    expect(engine, script, 4, "child", 5)
    expect(engine, script, 4, "native", 5)
    init.write_text("print('running init')\nraise RuntimeError('stop')\n")
    for _ in range(2):
        result = engine.run(script, ["4"], timeout=20)
        assert result.route == "child" and result.returncode == 1, result
        assert result.stdout.splitlines() == [b"running init"]
        assert b"RuntimeError: stop" in result.stderr


def test_absent_module_and_changed_import_do_not_pin_old_binding(engine, tmp_path):
    script = driver(tmp_path)
    dependency = library(tmp_path)
    expect(engine, script, 2, "child", 9)
    expect(engine, script, 2, "native", 9)
    dependency.rename(tmp_path / "rp_other.py")
    result = engine.run(script, ["2"], timeout=20)
    assert result.route == "child" and result.returncode == 1 and not result.stdout
    assert b"ModuleNotFoundError" in result.stderr and b"rp_units" in result.stderr

    (tmp_path / "rp_other.py").write_text("def convert(x): return x * 10\n")
    driver(tmp_path, "from rp_other import convert as scale")
    expect(engine, script, 3, "child", 32)
    expect(engine, script, 4, "native", 42)
    expect(engine, script, 5, "reused", 52)


def test_effectful_library_can_become_eligible_without_driver_edit(engine, tmp_path):
    script = driver(tmp_path)
    (tmp_path / "rp_units.py").write_text(
        "print('library loaded')\n"
        "def convert(x): return x - 10\n")
    for _ in range(2):
        result = engine.run(script, ["7"], timeout=20)
        assert result.route == "child" and result.returncode == 0, result
        assert result.stdout.splitlines() == [b"library loaded", b"-1"]
    library(tmp_path)
    expect(engine, script, 7, "child", 54)
    expect(engine, script, 7, "native", 54)
    expect(engine, script, 7, "reused", 54)


def test_identical_helper_names_keep_their_own_globals(engine, tmp_path):
    for name, fee in (("rp_north", 7), ("rp_south", 12)):
        (tmp_path / (name + ".py")).write_text(
            f"FEE = {fee}\n"
            "def adjust(value): return value + FEE\n")
    script = tmp_path / "quotes.py"
    script.write_text("""\
import sys
import rp_north as north
from rp_south import adjust as south
def quote(value):
    return north.adjust(value) * 10 + south(value)
print(quote(int(sys.argv[1])))
""")
    for route, n in [("child", 1), ("native", 5), ("reused", -3)]:
        expect(engine, script, n, route, (n + 7) * 10 + n + 12)


def test_verified_dependency_closure_runs_in_a_worker_without_python(settings, tmp_path):
    exe, env = settings
    script = driver(tmp_path)
    library(tmp_path)
    with NativeEngine(exe, env=env) as worker:
        expect(worker, script, 3, "child", 14)
    bare = tmp_path / "native only.exe"
    shutil.copy2(exe, bare)
    with NativeEngine(bare, env=env) as worker:
        expect(worker, script, 4, "native", 21)
        expect(worker, script, 5, "reused", 30)
        library(tmp_path, 9)
        # The isolated launcher cannot plan new source or fall back to Python.
        # It must decline even if the old image is still resident.
        result = worker.run(script, ["5"], timeout=20)
        assert result.route == "child" and result.returncode != 0 and not result.stdout


def test_stateless_receiver_calls_through_two_keyword_bindings(engine, tmp_path):
    (tmp_path / "rp_factors.py").write_text("def scale(x, /, factor): return x * factor\n")
    (tmp_path / "rp_units.py").write_text(
        "from rp_factors import scale as adjust\n"
        "def convert(x, k): return adjust(x, factor=k) + 1\n")
    script = tmp_path / "unit.py"
    script.write_text(
        "import sys\nfrom rp_units import convert\n"
        "class Meter:\n"
        "    def read(self, n): return convert(n, k=4)\n"
        "measure = Meter().read\n"
        "print(measure(int(sys.argv[1])))\n")
    for route, n in [("child", 1), ("native", 5), ("reused", -3)]:
        expect(engine, script, n, route, 4 * n + 1)


def test_direct_launcher_rechecks_moved_graph_and_import_winner(settings, tmp_path):
    exe, env = settings
    bare = tmp_path / "only.exe"
    shutil.copy2(exe, bare)
    one, two = tmp_path / "first", tmp_path / "alternate"
    one.mkdir()
    original = driver(one)
    library(one)
    shutil.copytree(one, two)
    moved = two / original.name

    def run(program, script, expected=None):
        result = subprocess.run([program, "run", "--native", "--stats", script, "4"],
                                env=env, cwd=one, capture_output=True, timeout=20)
        if expected is None:
            assert result.returncode and not result.stdout, result
        else:
            assert result.returncode == 0 and result.stdout.strip() == str(expected).encode(), result
            if program == bare:
                assert b"mode=native-run" in result.stderr

    run(exe, original, 21)
    run(bare, moved, 21)
    # A cache populated by a clean interpreter cannot vouch for the
    # import hooks of another host.
    env.pop("PYTHONNOUSERSITE")
    run(bare, moved)
    env["PYTHONNOUSERSITE"] = "1"
    run(bare, moved, 21)
    library(two, 5)
    run(bare, moved)
    run(exe, moved, 23)
    run(bare, moved, 23)
    run(bare, original, 21)
    cache = two / "__pycache__"
    cache.mkdir()
    for shadow in (two / "rp_units.pyd", cache / f"rp_units.{sys.implementation.cache_tag}.pyc"):
        shadow.touch()
        run(bare, moved)
        shadow.unlink()
        run(bare, moved, 23)

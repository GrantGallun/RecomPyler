"""Module entry points must preserve the program's own import and exit semantics."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(params=("source", "portable"))
def compare(tmp_path, request):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(PYTHON_JIT="0", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    if request.param == "portable":
        launcher = os.getenv("RECOMPYLER_TEST_LAUNCHER")
        if not launcher:
            pytest.skip("set RECOMPYLER_TEST_LAUNCHER for the portable entry")
        command = [str(Path(launcher).resolve())]
    else:
        env["PYTHONPATH"] = str(ROOT / "src")
        command = [sys.executable, "-m", "recompyler"]

    def run(*args, flags=("run", "--stats"), expected=0):
        def process(prefix):
            return subprocess.run([*prefix, "-m", *args], env=env, cwd=tmp_path, timeout=30,
                                  capture_output=True)
        ref = process([sys.executable])
        actual = process([*command, *flags])
        assert ref.returncode == expected, ref.stderr
        assert actual.returncode == ref.returncode, actual.stderr
        assert actual.stdout == ref.stdout, actual.stderr
        return actual

    return run


def test_package_state_and_argument_forwarding(tmp_path, compare):
    package = tmp_path / "demo"
    package.mkdir()
    (package / "__init__.py").write_text(
        "import sys, __main__\nprint('init', sys.argv, __main__.__spec__)\n"
        "first = __main__\n", encoding="utf8")
    (package / "sibling.py").write_text("value = 357\n", encoding="utf8")
    program = """import sys, __main__
from . import first, sibling
print(__name__, __package__, __spec__.name, __file__, __cached__, type(__loader__).__name__)
print(first is __main__, globals() is vars(__main__), sibling.value, sys.path[0])
print(sys.argv, sys.orig_argv[1:])
print([s for s in ('_fast_main', 'argparse_free', 'main') if s in globals()])
"""
    for file in ("__main__", "command"):
        (package / (file + ".py")).write_text(program, encoding="utf8")
    compare("demo", "--stats", "--", "a b", "-m", "x", "")
    compare("demo.command", "--jit", "arg", flags=())
    compare("demo.command", "-m", "recompyler", "run", "child.py")


def test_module_system_exit(tmp_path, compare):
    (tmp_path / "status.py").write_text("print('once')\nraise SystemExit(23)\n")
    compare("status", flags=("run", "--no-jit"), expected=23)


def test_module_not_found(compare):
    result = compare("missing_recompyler_test_713", expected=1)
    assert b"No module named missing_recompyler_test_713" in result.stderr
    assert b"Traceback" not in result.stderr


def test_program_import_error_not_masked(tmp_path, compare):
    (tmp_path / "broken.py").write_text("import missing_program_dependency_263\n")
    result = compare("broken", expected=1)
    assert b"ModuleNotFoundError" in result.stderr and b"missing_program_dependency_263" in result.stderr


def test_changed_module_runs_new_code(tmp_path, compare):
    path = tmp_path / "entry.py"
    path.write_text("print('first')\n")
    assert compare("entry").stdout.strip() == b"first"
    path.write_text("print('replacement')\n")
    assert compare("entry").stdout.strip() == b"replacement"


def test_module_keeps_script_cache_separate(tmp_path):
    import time
    launcher = os.getenv("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    cache = tmp_path / "cache"
    env = dict(os.environ, RECOMPYLER_LIBRARY_CACHE=str(cache), PYTHON_JIT="0")
    env.pop("PYTHONPATH", None)
    script = tmp_path / "work.py"
    script.write_text("""'A module with a loop.'
import sys
def total(n):
    result = 0
    for i in range(n):
        result += (i * i) % 19
    return result
print(__spec__.name if __spec__ else "script", total(int(sys.argv[1])))
""")

    def invoke(command, number):
        p = subprocess.run([launcher, "run", "--stats", *command, str(number)],
                           cwd=tmp_path, env=env, capture_output=True, timeout=30)
        identity = "work" if command[0] == "-m" else "script"
        expected = sum((i * i) % 19 for i in range(number))
        assert p.returncode == 0 and p.stdout.strip() == f"{identity} {expected}".encode(), p.stderr
        return p.stderr

    for index, command in enumerate((["-m", "work"], [str(script)]), 1):
        cold = invoke(command, 20000)
        assert b"mode=cold" in cold and b"stencils=" in cold, cold
        deadline = time.monotonic() + 45
        while len(list(cache.rglob("ready"))) < index:
            if time.monotonic() > deadline:
                pytest.fail("timed out waiting for a distinct compilation cache")
            time.sleep(.05)
        warm = invoke(command, 21000)
        assert b"mode=warm-cache" in warm or b"mode=tier0" in warm, warm


def test_archive_entry_does_not_profile_a_file(tmp_path, compare):
    from zipfile import ZipFile

    package = tmp_path / "zipped"
    package.mkdir()
    archive = tmp_path / "modules.zip"
    (package / "__init__.py").write_text(f"__path__ = [{str(archive)!r}]\n")
    with ZipFile(archive, "w") as output:
        output.writestr("__main__.py", "from . import helper\nprint(__spec__.name, helper.value)\n")
        output.writestr("helper.py", "value = 101\n")
    result = compare("zipped")
    assert b"mode=module-passthrough" in result.stderr
    assert result.stdout.strip() == b"zipped.__main__ 101"


def test_launcher_arguments_inside_program_arguments(tmp_path):
    launcher = os.getenv("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    script = tmp_path / "driver.py"
    script.write_text("import sys\nprint(sys.argv, sys.orig_argv[1:], sys.path[:2])\n")
    env = dict(os.environ, PYTHONPATH=str(tmp_path / "extra"),
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHON_JIT="0")
    args = [script.name, "-m", "recompyler", "run", "child.py"]
    expected = subprocess.check_output([sys.executable, *args], cwd=tmp_path, env=env, timeout=30)
    for flags in ([], ["run", "--stats"]):
        actual = subprocess.check_output([launcher, *flags, *args], cwd=tmp_path, env=env, timeout=30)
        assert actual == expected


def test_spawn_imports_the_target_module_once(tmp_path, compare):
    (tmp_path / "spawn_example.py").write_text("""import multiprocessing as mp
import sys

def child():
    print(__spec__.name, __name__, sys.argv[1:])

if __name__ == "__main__":
    process = mp.get_context("spawn").Process(target=child)
    process.start()
    process.join()
    raise SystemExit(process.exitcode)
""")
    result = compare("spawn_example", "-m", "recompyler")
    assert b"spawn_example __mp_main__" in result.stdout

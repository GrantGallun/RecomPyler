"""Process-level isolation checks for the portable native execution engine."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


@pytest.fixture
def settings(tmp_path):
    path = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not path:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to a portable Windows exe")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")
    return Path(path).resolve(), env


@pytest.fixture
def engine(settings):
    exe, env = settings
    with NativeEngine(exe, env=env) as worker:
        yield worker


def check_number(result, route, expected):
    assert result.route == route, result
    assert result.returncode == 0 and not result.stderr, result
    # A failed guard must not print a partial or duplicate native result.
    assert result.stdout.splitlines() == [str(expected).encode()]


SQUARE = """\
import sys
def square(x):
    return x * x
print(square(int(sys.argv[1])))
"""


@pytest.mark.parametrize("setting,attached", [(None, True), ("0", False), ("00", True)])
def test_engine_console_mode_preserves_pipes(settings, tmp_path, setting, attached):
    exe, env = settings
    if setting is not None:
        env["RECOMPYLER_ENGINE_CONSOLE"] = setting
    script = tmp_path / "streams.py"
    script.write_text("""\
import ctypes, sys
print(bool(ctypes.windll.kernel32.GetConsoleCP()), sys.stdin.buffer.read())
sys.stderr.buffer.write(b'error')
sys.exit(17)
""")
    native = tmp_path / "native.py"
    native.write_text(SQUARE)
    with NativeEngine(exe, env=env) as worker:
        for route in ("native", "reused", "reused"):
            result = worker.run(script)
            assert result.route == "child" and result.returncode == 17
            assert result.stdout.splitlines() == [f"{attached} b''".encode()]
            assert result.stderr == b"error"
            check_number(worker.run(native, ["6"]), route, 36)


def test_repeat_wide_integer_output_crosses_buffer_limit(engine, tmp_path):
    # Each list element occupies 28 digits and two delimiter bytes. Exercise
    # the last complete list and the first oversized one in the same worker.
    scripts = {}
    for copies in (2184, 2185):
        script = tmp_path / f"wide{copies}.py"
        script.write_text(f"""def balance(values):
    n = 0
    for x in values:
        if x is not None:
            n += x
    return n
out = []
for i in range({copies}):
    out.append(balance([None, 2**90, -3]))
print(out)
""")
        scripts[copies] = script
    for route in ("child", "native", "reused"):
        for copies in (2185, 2184):
            result = engine.run(scripts[copies])
            assert result.route == ("child" if copies == 2185 else route)
            assert result.returncode == 0 and not result.stderr
            assert result.stdout == (str([2**90 - 3] * copies) + "\r\n").encode()


def test_interleaved_images_only_share_code(engine, tmp_path):
    table = tmp_path / "lookup.py"
    table.write_text("""\
import sys
n = int(sys.argv[1])
xs = list(range(n))
d = {}
while len(xs):
    k = xs.pop()
    d[k] = len(xs)
print(len(d))
""")
    text = tmp_path / "text.py"
    text.write_text("""\
import sys
data = sys.argv[1]
count = 0
for c in data:
    count += ord(c)
print(count)
""")
    pid = engine.pid
    for route, size, arg in [
        ("child", 1, "initial"),
        ("native", 10000, "many\U0001f30d" * 600),
        ("reused", 0, ""),
        ("reused", 10001, "\u00e4!\U0001f603"),
        ("reused", 2, "a"),
    ]:
        check_number(engine.run(table, [str(size)]), route, size)
        check_number(engine.run(text, [arg]), route, sum(map(ord, arg)))
        assert engine.pid == pid


def test_resident_image_checks_source_bytes_and_recovers_after_guard_failure(engine, tmp_path):
    script = tmp_path / "job.py"
    script.write_text(SQUARE)
    check_number(engine.run(script, ["3"]), "native", 9)
    check_number(engine.run(script, ["4"]), "reused", 16)
    check_number(engine.run(script, ["5"]), "reused", 25)
    check_number(engine.run(script, ["1_001"]), "child", 1001 ** 2)
    check_number(engine.run(script, [str(2 ** 40)]), "child", 2 ** 80)
    error = engine.run(script, ["bad"])
    assert error.route == "child" and error.returncode == 1
    assert not error.stdout and b"ValueError" in error.stderr
    check_number(engine.run(script, ["-6"]), "reused", 36)

    stamp = script.stat()
    script.write_text(SQUARE.replace("x * x", "x + x"))
    os.utime(script, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert script.stat().st_size == stamp.st_size
    check_number(engine.run(script, ["7"]), "native", 14)
    check_number(engine.run(script, ["8"]), "reused", 16)
    check_number(engine.run(script, ["9"]), "reused", 18)


def test_fallback_is_a_fresh_process_with_private_streams(engine, tmp_path):
    source = """\
import builtins, json, os, sys, peer
assert not hasattr(builtins, "_previous_job")
assert "RECOMPYLER_JOB_MARKER" not in os.environ
assert sys.stdin.buffer.read() == b""
builtins._previous_job = True
os.environ["RECOMPYLER_JOB_MARKER"] = peer.value
print(json.dumps([os.getpid(), os.getcwd(), peer.value, sys.argv[1:]]))
print(peer.value, file=sys.stderr)
with open("visits", "a") as log:
    log.write("x")
os.chdir("..")
raise SystemExit(23)
"""
    apps = [tmp_path / "north office", tmp_path / "south office"]
    for folder, value in zip(apps, ("north", "south")):
        folder.mkdir()
        (folder / "same name.py").write_text(source)
        (folder / "peer.py").write_text(f"value = {value!r}")
    args = ["", '"quoted"', "two words\\", 'slashes\\\\"quote', "\u03b1\U0001f680", "-m"]
    parent = engine.pid
    for folder in [*apps, apps[0]]:
        result = engine.run("same name.py", args, cwd=folder)
        assert result.route == "child" and result.returncode == 23, result
        pid, cwd, value, argv = json.loads(result.stdout)
        assert pid != parent and engine.pid == parent
        assert Path(cwd) == folder and value == folder.name.split()[0]
        assert argv == args and result.stderr.splitlines() == [value.encode()]
    assert [(folder / "visits").read_text() for folder in apps] == ["xx", "x"]


def test_binary_fallback_cannot_desynchronize_subsequent_jobs(engine, tmp_path):
    script = tmp_path / "streams.py"
    script.write_text("""\
import sys
sys.stderr.buffer.write(b'RPR1' + bytes(150000))
sys.stdout.buffer.write(b'RPE1' + bytes(range(256)) * 600)
""")
    result = engine.run(script)
    assert result.route == "child" and result.returncode == 0
    assert result.stderr == b"RPR1" + bytes(150000)
    assert result.stdout == b"RPE1" + bytes(range(256)) * 600
    other = tmp_path / "next.py"
    other.write_text(SQUARE)
    check_number(engine.run(other, ["2"]), "native", 4)
    check_number(engine.run(other, ["3"]), "reused", 9)


def test_first_request_without_runtime_publishes_and_repairs_shared_plan(settings, tmp_path):
    exe, env = settings
    isolated = tmp_path / "alone.exe"
    shutil.copy2(exe, isolated)
    script = tmp_path / "square.py"
    script.write_text(SQUARE)
    with NativeEngine(isolated, env=env) as worker:
        check_number(worker.run(script, ["5"]), "native", 25)
        check_number(worker.run(script, ["-8"]), "reused", 64)
    recipe, = (tmp_path / "cache" / "native-run").iterdir()
    damaged = recipe.read_bytes()[:-1]
    recipe.write_bytes(damaged)
    with NativeEngine(isolated, env=env) as worker:
        check_number(worker.run(script, ["3"]), "native", 9)
        check_number(worker.run(script, ["11"]), "reused", 121)
    repaired = recipe.read_bytes()
    assert repaired != damaged
    result = subprocess.run([isolated, "run", "--native", "--stats", script, "-6"],
                            capture_output=True, env=env, check=True, timeout=20)
    assert result.stdout == b"36\r\n" and b"mode=native-run" in result.stderr
    assert recipe.read_bytes() == repaired


def test_first_request_runtime_decline_retains_code_and_rebinds_input(engine, tmp_path):
    script = tmp_path / "square.py"
    script.write_text(SQUARE)
    check_number(engine.run(script, [str(2**48)]), "child", 2**96)
    check_number(engine.run(script, ["7"]), "reused", 49)
    check_number(engine.run(script, ["1_009"]), "child", 1009**2)
    check_number(engine.run(script, ["-5"]), "reused", 25)


@pytest.mark.parametrize("key,value", [("RECOMPYLER_STENCIL_CACHE", "0"), ("PYTHONPATH", ".")])
def test_first_request_obeys_native_settings(settings, tmp_path, key, value):
    exe, env = settings
    script = tmp_path / "square.py"
    script.write_text(SQUARE)
    with NativeEngine(exe, env=env | {key: value}) as worker:
        check_number(worker.run(script, ["8"]), "child", 64)
        check_number(worker.run(script, ["-9"]), "child", 81)


def test_authenticated_plan_runs_even_without_bundled_python(settings, tmp_path):
    exe, env = settings
    script = tmp_path / "job.py"
    # A coding declaration still requires the Python source reader. Keep
    # the child publication and damaged-recipe recovery checks independent.
    script.write_text("# coding: utf-8\n" + SQUARE)
    with NativeEngine(exe, env=env) as engine:
        check_number(engine.run(script, ["4"]), "child", 16)

    isolated = tmp_path / "isolated.exe"
    shutil.copy2(exe, isolated)
    with NativeEngine(isolated, env=env) as engine:
        check_number(engine.run(script, ["5"]), "native", 25)
        check_number(engine.run(script, ["6"]), "reused", 36)

    # The next worker has to verify disk contents independently before use.
    recipe, = (tmp_path / "cache" / "native-run").iterdir()
    original = recipe.read_bytes()
    recipe.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    with NativeEngine(exe, env=env) as engine:
        check_number(engine.run(script, ["7"]), "child", 49)
        check_number(engine.run(script, ["8"]), "native", 64)


def test_resident_vectors_rebind_input_buffers_and_lengths(engine):
    script = Path(__file__).resolve().parents[1] / "examples" / "particle_batch.py"
    # Build with a short scalar job, then alternate vector and scalar lengths
    # without retaining the previous job's data pointers or transient state.
    for route, size, steps, dt in [
        ("child", 8, 1, 0.25), ("native", 65, 2, -0.031),
        ("reused", 2049, 3, 0.01), ("reused", 63, 4, 0.125),
        ("reused", 4096, 5, -0.011), ("reused", 8, 0, 0.5),
    ]:
        args = [str(size), str(steps), str(dt)]
        expected = subprocess.check_output([sys.executable, "-I", "-B", script, *args], timeout=20)
        result = engine.run(script, args)
        assert result.route == route, result
        assert result.returncode == 0 and not result.stderr and result.stdout == expected, result


def test_resident_recursion_recovers_after_depth_fallback(engine, tmp_path):
    from test_native_run import RECURSIVE

    script = tmp_path / "recursive.py"
    script.write_text(RECURSIVE)
    for route, n in [("child", 1), ("native", 63), ("child", 64),
                     ("reused", 7), ("child", 201), ("reused", 63)]:
        expected = subprocess.check_output([sys.executable, "-I", "-B", script, str(n)], timeout=20)
        result = engine.run(script, [str(n)])
        assert result.route == route, result
        assert result.returncode == 0 and not result.stderr and result.stdout == expected, result


def test_resident_lru_uses_source_identity_across_directories(engine, tmp_path):
    script = tmp_path / "calc.py"
    other = tmp_path / "other"
    other.mkdir()
    copy = other / script.name

    def source(offset):
        return SQUARE.replace("x * x", f"x * x + {offset}")

    for offset in range(16):
        script.write_text(source(offset))
        check_number(engine.run(script, ["2"]), "native", 4 + offset)
        check_number(engine.run(script, ["3"]), "reused", 9 + offset)

    # The same source under a new path refreshes entry zero without taking
    # another slot. Entry one should become the least recently used image.
    copy.write_text(source(0))
    check_number(engine.run(copy.name, ["4"], cwd=other), "reused", 16)
    script.write_text(source(16))
    check_number(engine.run(script, ["5"]), "native", 41)
    check_number(engine.run(script, ["6"]), "reused", 52)

    script.write_text(source(0))
    check_number(engine.run(script, ["7"]), "reused", 49)
    # Entry one was evicted only from memory. Its verified recipe survives.
    script.write_text(source(1))
    check_number(engine.run(script, ["8"]), "native", 65)
    check_number(engine.run(script, ["9"]), "reused", 82)

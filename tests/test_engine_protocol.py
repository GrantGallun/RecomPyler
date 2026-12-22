"""The resident worker must separate framing, process state and application output."""
import os
from pathlib import Path
import struct
import subprocess

import pytest

from recompyler.engine import NativeEngine


@pytest.fixture
def config(tmp_path):
    path = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not path:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to the portable exe")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")
    return Path(path).resolve(), env


def _packet(data, count=2):
    return struct.pack("<4sII", b"RPE1", len(data), count) + data


@pytest.mark.parametrize("data", [b"RP", b"RPE1"+bytes(8), struct.pack("<4sII", b"RPE1", 1048577, 2),
                                  _packet(b"a\0b\0")[:-1], _packet(b"x\0y\0", 4097)])
def test_truncated_or_unbounded_frame_fails_closed(config, data):
    exe, env = config
    p = subprocess.run([exe, "engine"], input=data, capture_output=True, env=env, timeout=15)
    assert p.returncode == 2 and not p.stdout


def test_bad_strings_cannot_consume_another_frame(config, tmp_path):
    exe, env = config
    app = tmp_path / "target.py"
    app.write_text("print(751)")
    valid = f"{tmp_path}\0{app}\0".encode()
    packets = [b"a\0\xff\0", b"a\0b!", valid + b"a\0", b"\0\0", b".\0foo.py\0", valid]
    p = subprocess.run([exe, "engine"], input=b"".join(map(_packet, packets)),
                       capture_output=True, env=env, timeout=20, check=True)
    data = p.stdout
    for i in range(len(packets)):
        magic, status, route, out, err = struct.unpack_from("<4sIIII", data)
        assert magic == b"RPR1"
        if i < len(packets) - 1:
            assert route == 3 and status and not out and err
        else:
            assert route == 0 and not status and not err and data[20:] == b"751\r\n"
        data = data[20+out+err:]
    assert not data


def test_output_limit_no_replay_and_worker_recovers(config, tmp_path):
    exe, env = config
    script = tmp_path / "app.py"
    script.write_text("import sys\nwith open('visits', 'a') as f: f.write('1')\n"
                      "sys.stdout.buffer.write(b'x' * (16 * 1024 * 1024 + 1))\n")
    with NativeEngine(exe, env=env) as worker:
        result = worker.run(script, cwd=tmp_path)
        assert result.route == "error" and result.returncode and not result.stdout
        assert b"223" in result.stderr
        assert (tmp_path / "visits").read_bytes() == b"1"
        script.write_text("print('still here')")
        assert worker.run(script).stdout.strip() == b"still here"


def test_unknown_cwd_and_custom_import_policy(config, tmp_path):
    exe, env = config
    app = tmp_path / "check.py"
    app.write_text("print(541)")
    (tmp_path / "sitecustomize.py").write_text("print('site')")
    env["PYTHONPATH"] = str(tmp_path)
    with NativeEngine(exe, env=env) as worker:
        assert worker.run(app, cwd=tmp_path / "missing").route == "error"
        for _ in range(2):
            result = worker.run(app)
            assert result.route == "child"
            assert result.stdout.splitlines() == [b"site", b"541"]


def test_python_fallback_keeps_native_regions_without_detached_workers(config, tmp_path):
    exe, env = config
    app = tmp_path / "mixed.py"
    app.write_text("""\
import sys
def run(n):
    counts = [0] * 256
    for i in range(n):
        counts[i & 255] += 1
    return counts[0]
print("outside", flush=True)  # An explicit flush requires Python even with staged output.
print(run(int(sys.argv[1])))
""")
    env["RECOMPYLER_STATS"] = "1"
    with NativeEngine(exe, env=env) as worker:
        for n in (65536, 8192, 32768):
            result = worker.run(app, [str(n)])
            assert result.route == "child" and result.returncode == 0
            assert result.stdout.splitlines() == [b"outside", str(n // 256).encode()]
            assert b" hits=1 " in result.stderr, result.stderr
    assert not list((tmp_path / "cache").rglob("feedback"))


def test_timeout_does_not_repeat_side_effects(config, tmp_path):
    exe, env = config
    app = tmp_path / "wait.py"
    app.write_text("import time\nwith open('visits', 'a') as f: f.write('1')\ntime.sleep(30)")
    with NativeEngine(exe, env=env) as worker:
        with pytest.raises(TimeoutError):
            worker.run(app, cwd=tmp_path, timeout=2)
        with pytest.raises(RuntimeError):
            worker.run(app, cwd=tmp_path)
    assert (tmp_path / "visits").read_text() == "1"

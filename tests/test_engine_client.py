"""Exercise the client over actual pipes without requiring the Windows launcher."""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


# Run an independent echo peer. Deliberately split each reply at a non-word
# boundary and return non-UTF-8 data so text-mode pipes fail these tests.
_PEER = r"""
import os, struct, sys, time
src, dst = sys.stdin.buffer, sys.stdout.buffer
while True:
    header = src.read(12)
    if not header:
        break
    magic, size, count = struct.unpack('<4sII', header)
    data = src.read(size)
    assert magic == b'RPE1' and len(data) == size
    assert data.endswith(b'\0') and data.count(b'\0') == count
    fields = data[:-1].decode('utf-8').split('\0')
    assert all(os.path.isabs(s) for s in fields[:2])
    mode = fields[2] if count > 2 else ''
    if mode == 'eof':
        break
    err = b'\xff\x00\r\n'
    route = int(mode) if mode in ('0','1','2','3') else 0
    reply = struct.pack('<4sIIII', b'RPR1', 0xFEDCBA98, route, len(data), len(err)) + data + err
    if mode == 'truncated':
        reply = reply[:-1]
    elif mode == 'magic':
        reply = b'bad!' + reply[4:]
    elif mode == 'oversize':
        reply = struct.pack('<4sIIII', b'RPR1', 0, 0, 16777217, 0)
    elif mode == 'route':
        reply = struct.pack('<4sIIII', b'RPR1', 0, 4, 0, 0)
    dst.write(reply[:7])
    dst.flush()
    if mode in ('stall', 'pause'):
        time.sleep(5 if mode == 'stall' else 0.25)
    dst.write(reply[7:])
    dst.flush()
    if mode == 'stall_next_write':
        time.sleep(5)
    if mode in ('truncated','magic','oversize','route'):
        break
"""


@pytest.fixture
def peer(monkeypatch):
    popen = subprocess.Popen
    workers = []

    def start(cmd, **options):
        assert list(map(os.fspath, cmd)) == ["fake-launcher", "engine"]
        assert options["env"]["TEST_ENGINE"] == "1"
        assert options.get("stderr") != subprocess.STDOUT
        worker = popen([sys.executable, "-I", "-c", _PEER], **options)
        workers.append(worker)
        return worker

    monkeypatch.setattr(subprocess, "Popen", start)
    with NativeEngine("fake-launcher", env=dict(os.environ, TEST_ENGINE="1")) as client:
        yield client
    assert len(workers) == 1
    assert client.pid == workers[0].pid
    assert workers[0].poll() is not None


def test_routes_paths_and_bytes(peer, tmp_path):
    for i, route in enumerate(("child", "native", "reused", "error")):
        args = [str(i), "", "東京 🧪", 'a"b\\', "--flag", "line\nbreak"]
        result = peer.run("some script.py", iter(args), cwd=tmp_path)
        fields = [str(tmp_path), str(tmp_path / "some script.py"), *args]
        assert result.stdout == ("\0".join(fields) + "\0").encode("utf-8")
        assert result.stderr == b"\xff\x00\r\n"
        assert result.returncode == 0xFEDCBA98
        assert result.route == route


def test_calls_are_serialized(peer, tmp_path):
    def send(i):
        data = str(i) * 65536
        return peer.run(tmp_path / "run.py", [data]).stdout.endswith(data.encode() + b"\0")

    with ThreadPoolExecutor(4) as pool:
        assert all(pool.map(send, range(20)))


def test_validation_precedes_writing(peer):
    for args in ("bad", [b"bytes"], ["nul\0"], ["\udfff"], [""] * 4095, ["x" * 1048576]):
        with pytest.raises((TypeError, ValueError)):
            peer.run("app.py", args)
    assert peer.run("app.py", [""] * 4094).stdout.count(b"\0") == 4096


@pytest.mark.parametrize("mode", ["eof", "truncated", "magic", "oversize", "route"])
def test_protocol_failure_never_replays_or_reuses(peer, mode):
    with pytest.raises(ConnectionError):
        peer.run("app.py", [mode])
    with pytest.raises(RuntimeError):
        peer.run("app.py")


def test_close_is_idempotent(peer):
    peer.close()
    peer.close()
    with pytest.raises(RuntimeError):
        peer.run("app.py")


@pytest.mark.parametrize("blocked", ["write", "read", "immediate"])
def test_timeout_discards_worker(peer, blocked):
    if blocked == "write":
        peer.run("app.py", ["stall_next_write"])
    args = ["x" * 800000] if blocked == "write" else ["stall"]
    with pytest.raises(TimeoutError):
        peer.run("app.py", args, timeout=0 if blocked == "immediate" else 0.1)
    with pytest.raises(RuntimeError):
        peer.run("app.py")


def test_timeout_is_local_to_one_serialized_request(peer):
    peer.run("app.py")
    for timeout in (-1, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            peer.run("app.py", timeout=timeout)
    assert peer.run("app.py", ["1"], timeout=0.15).route == "native"
    # This job outlives the previous deadline. A stale timer would kill it.
    assert peer.run("app.py", ["pause"]).route == "child"


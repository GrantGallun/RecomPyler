"""Live image publication, isolation and loss of a compiler worker."""
import ctypes
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType

import pytest

from recompyler import _async_jit as live


def test_only_complete_current_slot_is_read():
    slot = bytearray(100)
    pipe = BytesIO()
    live._send(pipe, slot, 4, b"hello")
    header = pipe.getvalue()
    image = live._receive(BytesIO(header), slot, 4)
    with pytest.raises(ValueError):
        live._receive(BytesIO(header), slot, 5)
    slot[0] = 0
    assert image == b"hello"
    with pytest.raises(ValueError):
        live._receive(BytesIO(header), slot, 4)
    with pytest.raises(EOFError):
        live._receive(BytesIO(), slot, 4)
    with pytest.raises(EOFError):
        live._receive(BytesIO(header[:-1]), slot, 4)
    with pytest.raises(ValueError):
        live._receive(BytesIO(live._HEADER.pack(4, live._CAPACITY + 1, b"")), slot, 4)


@pytest.mark.parametrize("mutation", ["code", "binding", "module", "file", "deleted", "helper"])
def test_stale_reply_never_reaches_installer(tmp_path, monkeypatch, mutation):
    path = tmp_path / "library.py"
    path.write_text("def helper(x): return x + 1\ndef add(x): return helper(x)\n")
    module = ModuleType("sample_library")
    module.__file__ = str(path)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(compile(path.read_text(), str(path), "exec"), vars(module))
    _, ticket = live._prepare(str(path), module, module.add.__code__, 2)
    monkeypatch.setattr(live.typed_loader, "_install_snapshot",
                        lambda *a, **k: pytest.fail("stale native image"))
    if mutation == "code":
        module.add.__code__ = (lambda x: x - 1).__code__
    elif mutation == "binding":
        module.add = lambda x: x - 1
    elif mutation == "helper":
        module.helper.__code__ = (lambda x: x - 2).__code__
    elif mutation == "deleted":
        path.unlink()
    elif mutation == "module":
        sys.modules[module.__name__] = ModuleType(module.__name__)
    else:
        path.write_text("def add(x): return 0\n")
    assert live._install(ticket, b"image") is None


fork = pytest.mark.skipif(sys.platform != "win32" or not hasattr(
    ctypes.pythonapi, "PyUnstable_RPCode_SetNative"), reason="Windows native fork required")


def _run(directory, text, *, flags=("--async-jit",), **extra):
    path = directory / "main.py"
    path.write_text(text)
    env = dict(os.environ, PYTHON_JIT="0", PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               RECOMPYLER_LIBRARY_CACHE=str(directory / "cache"), **extra)
    return subprocess.run([sys.executable, "-m", "recompyler", "run", *flags, "--stats", path],
                          cwd=directory, env=env, text=True, capture_output=True, timeout=30)


@fork
def test_swap_during_first_call_and_reuse_worker(tmp_path):
    (tmp_path / "library.py").write_text("""
print("imported")
def accumulate(n):
    total = 0.0
    for i in range(n):
        total += i * 0.125
    return total
""")
    result = _run(tmp_path, """
import library
from _recompyler_adapter import adapter
def run(n):
    value = 0
    for i in range(n):
        value += i & 127
    return value
print(run(160000000))
assert adapter.runtime_stats()["completions"] > 0
print(sum(library.accumulate(25000) for i in range(4000)))
library.accumulate.__code__ = (lambda n: -n).__code__
print(library.accumulate(3))
""")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["imported", "10160000000", "156243750000.0", "-3"]
    assert "installed=2" in result.stderr and "errors=0" in result.stderr, result.stderr
    assert not list(tmp_path.rglob("*.typed-module"))


@fork
def test_short_program_preserves_exception_and_never_launches(tmp_path):
    result = _run(tmp_path, 'raise LookupError("original")', flags=(), RECOMPYLER_JIT="async")
    assert result.returncode == 1
    assert "LookupError: original" in result.stderr
    assert "mode=async" in result.stderr and "sent=0" in result.stderr


@fork
def test_compiler_loss_is_a_miss_and_shutdown_reaps_worker(tmp_path):
    result = _run(tmp_path, """
import threading
from recompyler import _async_jit as live
started = threading.Event()
original = live._Optimizer._launch
def crash(self):
    original(self)
    self.process.kill()
    started.set()
live._Optimizer._launch = crash
def work(n):
    x = 0
    for i in range(n):
        x += i & 127
    return x
print(work(50000000))
assert started.is_set()
""")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(50000000 * 127 // 2)
    assert "installed=0" in result.stderr and "errors=1" in result.stderr


@fork
def test_shutdown_cancels_blocked_worker(monkeypatch):
    import threading

    optimizer = live._Optimizer(None, __file__, False)
    worker = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW)
    submitted = threading.Event()
    original = live._receive

    def receive(*args):
        submitted.set()
        return original(*args)

    def launch():
        optimizer.process = worker
        optimizer.slot = live.mmap.mmap(-1, 128)

    monkeypatch.setattr(optimizer, "_launch", launch)
    monkeypatch.setattr(live, "_MIN_SAMPLES", 1)
    monkeypatch.setattr(live, "_receive", receive)
    monkeypatch.setattr(live, "_sample", lambda _: (None, launch.__code__, 0))
    monkeypatch.setattr(live, "_prepare", lambda *_: (b"snapshot", None))
    optimizer.ready.set()
    try:
        optimizer.thread.start()
        assert submitted.wait(5)
        optimizer.close()
        assert not optimizer.thread.is_alive()
        assert worker.poll() is not None
        assert not optimizer.errors
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait()

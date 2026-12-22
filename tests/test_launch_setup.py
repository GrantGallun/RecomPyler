"""Foreground launch setup, independently of native compilation speed."""
import marshal
from types import SimpleNamespace

from test_typed_run_cli import WORK, invoke, pytestmark, wait_for_publication


def test_main_stamp_reuse_is_limited_to_initial_foreground_read(tmp_path, monkeypatch):
    import _recompyler_run as run

    script = tmp_path / "main.py"
    script.write_text("print(1)")
    generation = tmp_path / "12"
    generation.mkdir()
    image = generation / "main.typed-module"
    image.write_bytes(b"test image")
    source = run.file_stamp(script)
    inputs = ((str(script), source), (image.name, run.file_stamp(image)))
    names = ("__main__",)
    (tmp_path / "ready").write_bytes(marshal.dumps((source, "12", names, inputs, 0)))

    calls = []
    stamp = run.file_stamp

    def measure(path):
        calls.append(path)
        return stamp(path)

    monkeypatch.setattr(run, "file_stamp", measure)
    monkeypatch.setattr(run, "_run_directory", lambda *args: str(tmp_path))
    monkeypatch.setenv("RECOMPYLER_ARRAY_LOOPS", "0")
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    installed = []
    import atexit
    callbacks = []
    monkeypatch.setattr(atexit, "register", callbacks.append)
    session = SimpleNamespace(watch_main=lambda: installed.append(True), close=lambda: None)
    adapter = SimpleNamespace(open_warm_cache=lambda modules, path: session)
    run.arm(adapter, str(script), None, [], jit="off")
    assert installed == [True]
    assert callbacks[0] == session.close
    assert calls == [str(script), str(image)]

    # The worker can hold an old source stamp. It still checks every input.
    script.write_text("print(234)")
    assert run._ready(str(tmp_path), source) is None
    fresh = run.file_stamp(script)
    assert run._validate_manifest(str(tmp_path), run._read_manifest(str(tmp_path)),
                                  fresh, script=str(script)) is None


def test_warm_session_closes_between_application_and_host_exit_handlers(tmp_path):
    startup = tmp_path / "startup"
    startup.mkdir()
    (startup / "sitecustomize.py").write_text("""\
import atexit, sys
@atexit.register
def host():
    print("host", any(type(f).__name__ == "_TypedCacheSession" for f in sys.meta_path))
""")
    script = tmp_path / "app.py"
    script.write_text(WORK + """\
import atexit, sys
@atexit.register
def finish():
    print("app", hot(2000), any(type(f).__name__ == "_TypedCacheSession" for f in sys.meta_path))
print(hot(2000))
""")
    cold = invoke(tmp_path, script, startup=startup)
    assert cold.returncode == 0, cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script, startup=startup)
    assert warm.returncode == 0, warm.stderr
    result, app, host = warm.stdout.splitlines()
    assert app == b"app " + result + b" True"
    assert b"mode=warm-cache" in warm.stderr and b" hits=2 " in warm.stderr, warm.stderr
    assert host == b"host False"


def test_callback_and_exit_training_keep_original_discovery_bindings(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_ARRAY_LOOPS", "0")
    script = tmp_path / "callback.py"
    script.write_text("""\
import builtins, sys, types
name = "recompyler._native_discovery"
sys.modules[name] = types.SimpleNamespace(_FunctionAnalysis=None)
original = builtins.__import__
seen = []
def observe(module, *args, **kwargs):
    if module in (name, "_weakref"):
        seen.append(module)
        raise RuntimeError(module)
    return original(module, *args, **kwargs)

def transform(i):
    return i * 3

builtins.__import__ = observe
print(sum(map(transform, range(120))), seen)
""")
    result = invoke(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == b"21420 []"
    assert not result.stderr
    wait_for_publication(tmp_path)

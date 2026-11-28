"""Offline paired timing of a repeatable workload, scoped to a warm cache generation."""
import hashlib
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic, perf_counter_ns, sleep


def _sample(command, environment, expected_mode=None):
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        start = perf_counter_ns()
        result = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL,
                                stdout=stdout, stderr=stderr)
        elapsed = (perf_counter_ns() - start) / 1e6
        if result.returncode or expected_mode:
            stderr.seek(max(0, stderr.tell() - 8192))
            tail = stderr.read().decode(errors="replace")
            if result.returncode:
                raise RuntimeError(f"script exited with status {result.returncode}\n{tail}")
            if expected_mode and not any(line.startswith(f"[recompyler] mode={expected_mode} ")
                                         for line in tail.splitlines()):
                raise RuntimeError(f"could not verify {expected_mode} during calibration")
        stdout.seek(0)
        return elapsed, hashlib.file_digest(stdout, "sha256").digest()


def tune_script(script, arguments):
    try:
        from _recompyler_adapter import adapter
    except ImportError:
        adapter = None
    if not hasattr(adapter, "run_cache_build"):
        raise RuntimeError("use the portable RecomPyler runtime to tune a warm cache")
    from _recompyler_run import _ready, _run_directory, _tune_marker, file_stamp

    invocation = [str(script), *arguments]
    script = Path(os.path.abspath(script))
    if not script.is_file():
        raise ValueError(f"script does not exist: {script}")
    source = file_stamp(script)
    directory = _run_directory(adapter, str(script), None)
    if not directory or sys._jit.is_enabled() or os.environ.get("RECOMPYLER_JIT") in ("0", "1"):
        raise RuntimeError("tuning requires the default automatic runner")

    runtime = Path(sys.executable).parent
    launcher = runtime.parent / "recompyler.exe"
    entry = runtime / "Lib/site-packages/_recompyler_entry.py"
    command = [str(launcher), "run"] if entry.is_file() and launcher.is_file() else [
        sys.executable, "-m", "recompyler", "run"]
    environment = dict(os.environ)
    environment.pop("RECOMPYLER_STATS", None)
    environment.pop("_RECOMPYLER_TUNE_TRIAL", None)
    ready = _ready(directory, source)
    if ready is None:
        _sample(command + invocation, environment)
        end = monotonic() + 30
        while (ready := _ready(directory, source)) is None and monotonic() < end:
            if not any(Path(directory).glob("*/feedback")):
                ready = _ready(directory, source)
                break
            sleep(0.05)
    if ready is None or not ready[0]:
        print("No warm native entries available to tune.")
        return 0

    marker = Path(_tune_marker(ready[1], arguments))
    routes = {name: dict(environment, _RECOMPYLER_TUNE_TRIAL=f"{name}:{marker}")
              for name in ("native", "bypass")}
    # Untimed verification also warms filesystem pages for both routes.
    _, expected = _sample(command + ["--stats"] + invocation, routes["native"], "warm-cache")
    _, control = _sample(command + ["--stats"] + invocation, routes["bypass"], "tuned-passthrough")
    if expected != control:
        raise RuntimeError("stdout differs between calibration runs")

    timings = {name: [] for name in routes}
    for pair in range(5):
        for name in (("native", "bypass") if pair % 2 == 0 else ("bypass", "native")):
            elapsed, output = _sample(command + invocation, routes[name])
            if output != expected:
                raise RuntimeError("stdout changed during calibration")
            timings[name].append(elapsed)
    if file_stamp(script) != source or _ready(directory, source) != ready:
        raise RuntimeError("source or warm cache changed during calibration")

    native, bypass = timings["native"], timings["bypass"]
    if all(a > b for a, b in zip(native, bypass)):
        marker.touch()
        result = "selected passthrough"
    elif all(a < b for a, b in zip(native, bypass)):
        marker.unlink(missing_ok=True)
        result = "selected native"
    else:
        result = "mixed timings, retained " + ("passthrough" if marker.is_file() else "native")
    print(f"Five paired launches, median native {median(native):.1f} ms, "
          f"passthrough {median(bypass):.1f} ms, {result}.")
    return 0

"""Offline paired timing of a repeatable workload, scoped to a warm cache generation."""
import hashlib
import marshal
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryFile
from time import monotonic, perf_counter_ns, sleep


from ._source_guard import MAX_WATCHED_SOURCES as _MAX_WATCHED_SOURCES, SourceGuard, stamp_reader
_CHANGED = "source or warm cache changed during calibration"


def _generation(directory, source):
    # Keep the exact manifest whose inputs passed validation. A second
    # open could pick up a replacement with a different dependency set.
    from _recompyler_run import _read_manifest, _validate_manifest
    manifest = _read_manifest(directory)
    return manifest, _validate_manifest(directory, manifest, source)


def _guard_source(path, reader):
    try:
        if not os.path.isfile(path):
            raise RuntimeError(_CHANGED)
        return SourceGuard.read(path, reader)[1]
    except OSError as exc:
        raise RuntimeError(_CHANGED) from exc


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
            trial = environment.get("_RECOMPYLER_TUNE_TRIAL", "")
            count = trial.split(":", 2)[1].count(",") + 1 if trial.startswith("exclude:") else 0
            if expected_mode and not any(line.startswith(f"[recompyler] mode={expected_mode} ")
                                         and (not count or f" excluded={count} " in line)
                                         for line in tail.splitlines()):
                raise RuntimeError(f"could not verify {expected_mode} during calibration")
            # Another argument set can skip every saved layout. Still
            # verify its stdout, but do not tune an inactive candidate.
            if expected_mode == "tier0" and not any(
                    line.startswith("[recompyler] mode=tier0 ") and " layout_hits=" in line
                    and " layout_hits=0 " not in line for line in tail.splitlines()):
                elapsed = None
        stdout.seek(0)
        return elapsed, hashlib.file_digest(stdout, "sha256").digest()


def _candidates(names, pack):
    """Read only verified pack headers. Never import the target program."""
    candidates = {}
    for name in names:
        path = Path(pack) / (hashlib.sha256(name.encode()).hexdigest() + ".typed-module")
        with path.open("rb") as stream:
            size = int.from_bytes(stream.read(4), "little")
            digest = stream.read(32)
            header = stream.read(size)
        if len(header) != size or hashlib.sha256(header).digest() != digest:
            raise RuntimeError(f"damaged cache index for {name}")
        _, module, _, index = marshal.loads(header, allow_code=False)
        if module != name:
            raise RuntimeError(f"cache module changed for {name}")
        for (qualname, line), (code_hash, groups) in index.items():
            # Multiple jump sites can point at the same image.
            records = {record for _, _, entries, _ in groups for _, _, record in entries}
            candidates[code_hash] = (sum(r[1] for r in records), f"{name}.{qualname}:{line}")
    return sorted(candidates.items(), key=lambda item: (-item[1][0], item[1][1]))


def _paired(command, first, second, expected):
    times = ([], [])
    for pair in range(5):
        for side in (pair % 2, 1 - pair % 2):
            elapsed, output = _sample(command, (first, second)[side])
            if output != expected:
                raise RuntimeError("stdout changed during calibration")
            times[side].append(elapsed)
    return times


def _save_route(marker, excluded):
    # Readers should never see a partial exclusion list as an empty bypass.
    if excluded == ():
        marker.unlink(missing_ok=True)
        return
    with NamedTemporaryFile(dir=marker.parent, delete=False) as file:
        tmp = Path(file.name)
        if excluded == "layouts":
            file.write(b"layouts")
        elif excluded:
            file.write(",".join(excluded).encode("ascii"))
    try:
        tmp.replace(marker)
    finally:
        tmp.unlink(missing_ok=True)


def tune_script(script, arguments, *, functions=0):
    if not 0 <= functions <= 32:
        raise ValueError("--functions must be between 0 and 32")
    try:
        from _recompyler_adapter import adapter
    except ImportError:
        adapter = None
    if not hasattr(adapter, "run_cache_build"):
        raise RuntimeError("use the portable RecomPyler runtime to tune a warm cache")
    from _recompyler_run import _run_directory, _tune_marker, file_stamp

    invocation = [str(script), *arguments]
    script = Path(os.path.abspath(script))
    if not script.is_file():
        raise ValueError(f"script does not exist: {script}")
    source = file_stamp(script)
    directory = _run_directory(adapter, str(script), None)
    if not directory or sys._jit.is_enabled() or os.environ.get("RECOMPYLER_JIT") in ("0", "1"):
        raise RuntimeError("tuning requires the default automatic runner")

    # Cover the initial training run as well as the paired launches.
    reader = stamp_reader(True)
    guards = {str(script): _guard_source(str(script), reader)}
    runtime = Path(sys.executable).parent
    launcher = runtime.parent / "recompyler.exe"
    entry = runtime / "Lib/site-packages/_recompyler_entry.py"
    command = [str(launcher), "run"] if entry.is_file() and launcher.is_file() else [
        sys.executable, "-m", "recompyler", "run"]
    environment = dict(os.environ)
    environment.pop("RECOMPYLER_STATS", None)
    environment.pop("_RECOMPYLER_TUNE_TRIAL", None)
    environment.pop("_RECOMPYLER_TUNE_SETUP", None)
    training_output = None
    manifest, ready = _generation(directory, source)
    if ready is None:
        _, training_output = _sample(command + invocation, dict(environment, _RECOMPYLER_TUNE_SETUP="1"))
        end = monotonic() + 30
        manifest, ready = _generation(directory, source)
        while ready is None and monotonic() < end:
            if not any(Path(directory).glob("*/feedback")):
                manifest, ready = _generation(directory, source)
                break
            sleep(0.05)
            manifest, ready = _generation(directory, source)
    if ready is None or not ready[0]:
        print("No warm native entries available to tune.")
        return 0

    # Relative entries are generated packs and stay under manifest checks.
    # Bound OS subscriptions, but still verify every additional source.
    for path, _ in manifest[3]:
        if type(path) is str and os.path.isabs(path) and path not in guards:
            monitor = reader if len(guards) < _MAX_WATCHED_SOURCES else None
            guards[path] = _guard_source(path, monitor)

    marker = Path(_tune_marker(ready[1], arguments))
    routes = {name: dict(environment, _RECOMPYLER_TUNE_TRIAL=f"{name}:{marker}")
              for name in ("native", "bypass")}
    # Untimed verification also warms filesystem pages for both routes.
    _, expected = _sample(command + ["--stats"] + invocation, routes["native"], "warm-cache")
    _, control = _sample(command + ["--stats"] + invocation, routes["bypass"], "tuned-passthrough")
    if expected != control or (training_output is not None and expected != training_output):
        raise RuntimeError("stdout differs between calibration runs")

    excluded = ()
    if functions:
        for digest, (_, label) in _candidates(*ready)[:functions]:
            proposed = (*excluded, digest)
            trial = dict(environment, _RECOMPYLER_TUNE_TRIAL=f"exclude:{','.join(proposed)}:{marker}")
            _, output = _sample(command + ["--stats"] + invocation, trial, "warm-cache")
            if output != expected:
                raise RuntimeError(f"stdout changed when excluding {label}")
            current, candidate = _paired(command + invocation, routes["native"], trial, expected)
            faster = all(b < a for a, b in zip(current, candidate))
            if faster:
                excluded = proposed
                routes["native"] = trial
            print(f"{label} median {median(current):.2f} ms vs {median(candidate):.2f} ms "
                  f"without native entry, {'excluded' if faster else 'kept'}.")

    # Restored layouts and trained functions are independent. Rejecting
    # slow function entries need not throw away profitable regions.
    if (Path(ready[1]) / "layouts").is_file():
        trial = dict(environment, _RECOMPYLER_TUNE_TRIAL=f"layouts:{marker}")
        active_ms, output = _sample(command + ["--stats"] + invocation, trial, "tier0")
        if output != expected:
            raise RuntimeError("stdout changed with layouts alone")
        if active_ms is not None:
            current, candidate = _paired(command + invocation, routes["native"], trial, expected)
            faster = all(b < a for a, b in zip(current, candidate))
            if faster:
                excluded = "layouts"
                routes["native"] = trial
            print(f"Warm entries median {median(current):.2f} ms vs layouts alone "
                  f"{median(candidate):.2f} ms, {'kept layouts alone' if faster else 'kept warm entries'}.")

    native, bypass = _paired(command + invocation, routes["native"], routes["bypass"], expected)
    try:
        if (file_stamp(script) != source or _generation(directory, source) != (manifest, ready)
                or not all(guard.stable() for guard in guards.values())):
            raise RuntimeError(_CHANGED)
    except OSError as exc:
        raise RuntimeError(_CHANGED) from exc

    if all(a > b for a, b in zip(native, bypass)):
        _save_route(marker, None)
        result = "selected passthrough"
    elif all(a < b for a, b in zip(native, bypass)):
        _save_route(marker, excluded)
        result = "selected native"
        if excluded == "layouts":
            result += " with layouts alone"
        elif excluded:
            result += f" with {len(excluded)} function exclusions"
    else:
        result = "mixed timings, retained previous route"
    print(f"Five paired launches, median native {median(native):.1f} ms, "
          f"passthrough {median(bypass):.1f} ms, {result}.")
    return 0

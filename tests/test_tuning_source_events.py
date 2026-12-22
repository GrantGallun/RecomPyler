"""Calibration must keep source and generation stable until route publication."""
import marshal
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import _recompyler_run as runner
from recompyler import _run_tuning as tuning


@pytest.fixture
def workload(tmp_path, monkeypatch):
    directory = tmp_path / "cache"
    pack = directory / "123"
    pack.mkdir(parents=True)
    script = tmp_path / "app.py"
    helper = tmp_path / "pricing.py"
    artifact = pack / "pricing.typed-module"
    script.write_bytes(b"import pricing\nprint(1)\n")
    helper.write_bytes(b"rate = 1\n")
    artifact.write_bytes(b"pack")
    inputs = tuple((str(path), runner.file_stamp(path)) for path in (script, helper, helper))
    inputs += ((artifact.name, runner.file_stamp(artifact)),)
    manifest = (runner.file_stamp(script), pack.name, ("pricing",), inputs, 0)
    ready = directory / "ready"
    ready.write_bytes(marshal.dumps(manifest))
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    monkeypatch.setattr(sys, "_jit", SimpleNamespace(is_enabled=lambda: False), raising=False)
    adapter = SimpleNamespace(run_cache_build=lambda: "test")
    monkeypatch.setitem(sys.modules, "_recompyler_adapter", SimpleNamespace(adapter=adapter))
    monkeypatch.setattr(runner, "_run_directory", lambda *a: str(directory))
    marker = Path(runner._tune_marker(str(pack), []))
    marker.write_bytes(b"keep")
    return SimpleNamespace(script=script, helper=helper, artifact=artifact,
                           manifest=manifest, ready=ready, marker=marker)


def _replace_digit(path):
    stamp = path.stat()
    path.write_bytes(path.read_bytes().replace(b"1", b"2"))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))


@pytest.mark.parametrize("change", ["script", "helper", "removed", "inputs", "pack", "unchanged"])
def test_stable_output_alone_cannot_authorize_route(workload, change, monkeypatch):
    samples = 0

    def sample(command, env, expected_mode=None):
        nonlocal samples
        samples += 1
        if samples == 5:
            if change in ("script", "helper"):
                target = getattr(workload, change)
                previous = runner.file_stamp(target)
                _replace_digit(target)
                assert previous == runner.file_stamp(target)
            elif change == "removed":
                workload.helper.unlink()
            elif change == "inputs":
                source, generation, names, inputs, retry = workload.manifest
                workload.ready.write_bytes(marshal.dumps((source, generation, names, inputs[:1], retry)))
            elif change == "pack":
                workload.artifact.write_bytes(b"different")
        elapsed = 2 if env["_RECOMPYLER_TUNE_TRIAL"].startswith("native:") else 1
        return elapsed, b"unchanged"

    monkeypatch.setattr(tuning, "_sample", sample)
    if change == "unchanged":
        assert tuning.tune_script(workload.script, []) == 0
        assert workload.marker.read_bytes() == b""
    else:
        with pytest.raises(RuntimeError, match="changed during calibration"):
            tuning.tune_script(workload.script, [])
        assert workload.marker.read_bytes() == b"keep"


def test_training_source_is_guarded_before_first_launch(workload, monkeypatch):
    workload.ready.unlink()

    def sample(command, env, expected_mode=None):
        if "_RECOMPYLER_TUNE_TRIAL" not in env:
            _replace_digit(workload.script)
            workload.ready.write_bytes(marshal.dumps(workload.manifest))
        return 1, b"unchanged"

    monkeypatch.setattr(tuning, "_sample", sample)
    with pytest.raises(RuntimeError, match="changed during calibration"):
        tuning.tune_script(workload.script, [])
    assert workload.marker.read_bytes() == b"keep"


def test_source_limits_deduplicate_and_fall_back_to_content(workload, monkeypatch):
    reader = object()
    monkeypatch.setattr(tuning, "stamp_reader", lambda enabled: reader)
    monkeypatch.setattr(tuning, "_MAX_WATCHED_SOURCES", 1)
    seen = []
    original = tuning._guard_source

    def record(path, monitor):
        seen.append((path, monitor))
        return original(path, None)

    def sample(command, env, expected_mode=None):
        _replace_digit(workload.helper)
        return 1, b"unchanged"

    monkeypatch.setattr(tuning, "_guard_source", record)
    monkeypatch.setattr(tuning, "_sample", sample)
    with pytest.raises(RuntimeError, match="changed during calibration"):
        tuning.tune_script(workload.script, [])
    assert seen == [(str(workload.script), reader), (str(workload.helper), None)]
    assert workload.marker.read_bytes() == b"keep"

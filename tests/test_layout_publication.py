"""A layout-only generation must reopen discovery when its only artifact is lost."""
import marshal
import os
import sys
import subprocess
from _sha2 import sha256
from types import SimpleNamespace

import pytest

import _recompyler_run as runner
from recompyler import _run_cache_worker as worker, _run_training as training


def stage(root):
    folder = root / "123"
    folder.mkdir()
    source = root / "helper.py"
    source.write_text("value = 1")
    inputs = ((str(source), runner.file_stamp(source)),)
    return folder, source, training._write_layouts(folder, ("site",), inputs)


@pytest.mark.parametrize("damage", ["missing", "changed"])
@pytest.mark.parametrize("before", [False, True])
def test_required_layout_loss(tmp_path, damage, before):
    folder, source, inputs = stage(tmp_path)
    stamp = runner.file_stamp(source)
    task = str(folder / "feedback")
    if not before:
        worker.publish(task, stamp, {}, inputs)
        assert runner._ready(tmp_path, stamp) == ((), str(folder))
        assert runner._read_manifest(tmp_path)[3] == inputs
    path = folder / "layouts"
    if damage == "missing":
        path.rename(folder / "aside")
    else:
        path.write_bytes(b"")
    if before:
        (tmp_path / "ready").write_bytes(b"previous")
        worker.publish(task, stamp, {}, inputs)
        assert (tmp_path / "ready").read_bytes() == b"previous"
    assert runner._ready(tmp_path, stamp) is None


@pytest.mark.parametrize("typed", [True, False])
def test_optional_hint_loss_keeps_other_entry_points(tmp_path, typed, monkeypatch):
    folder, source, inputs = stage(tmp_path)
    stamp = runner.file_stamp(source)
    job = {}
    if typed:
        pack = folder / (sha256(b"helper").hexdigest() + ".typed-module")
        pack.write_bytes(b"typed")
        code = (lambda x: x + 1).__code__
        functions = {1: (code, ((code, ((1, 0),), code.co_code),))}
        job["helper"] = (str(source), stamp, functions, {})
        monkeypatch.setattr(worker, "_has_training_input", lambda _: True)
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    else:
        (tmp_path / "use-tier0").touch()
    (folder / "layouts").rename(folder / "aside")
    worker.publish(str(folder / "feedback"), stamp, job, inputs)
    names = ("helper",) if typed else ()
    assert runner._ready(tmp_path, stamp) == (names, str(folder))
    assert "layouts" not in dict(runner._read_manifest(tmp_path)[3])
    source.write_text("value = 100")
    assert runner._ready(tmp_path, stamp) is None


def test_validated_artifact_avoids_redundant_probe(tmp_path, monkeypatch):
    folder, source, inputs = stage(tmp_path)
    assert runner._has_layouts(folder, inputs[1:])
    assert not runner._has_layouts(tmp_path, ())
    stamp = runner.file_stamp(source)
    assert runner._validate_manifest(tmp_path, (stamp, "123", (), inputs, 0), stamp)
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "isfile", lambda _: pytest.fail("duplicate layout probe"))
        assert runner._has_layouts(folder, inputs)


@pytest.mark.parametrize("monitor", [False, True])
@pytest.mark.parametrize("worker_path", [False, True])
def test_generation_owns_route(tmp_path, monitor, worker_path, monkeypatch):
    folder, source, inputs = stage(tmp_path)
    stamp = runner.file_stamp(source)
    # A previous generation chose the opposite route.
    marker = tmp_path / "use-tier0"
    if not monitor:
        marker.touch()
    if worker_path:
        task = folder / "feedback"
        task.write_bytes(marshal.dumps((stamp, sys.path, {}, "auto", inputs, monitor)))
        monkeypatch.setattr(sys, "path", list(sys.path))
        worker._publish_once(str(task))
    else:
        training._publish_untrained(str(tmp_path), stamp, "124", ("site",),
                                     inputs[1:], monitor=monitor)
    assert marker.exists() == (not monitor)
    record = runner._read_manifest(tmp_path)
    names, pack = runner._ready(tmp_path, stamp)
    assert not names and record[5] == ()
    assert ("layouts" in dict(record[3])) == (not monitor)
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "isfile", lambda _: pytest.fail("redundant route probe"))
        assert runner._empty_route(tmp_path, pack, record) == ("monitor" if monitor else "layouts")
    source.write_bytes(b"changed source")
    assert runner._ready(tmp_path, stamp) is None


def test_legacy_routes_remain_readable(tmp_path):
    folder, source, inputs = stage(tmp_path)
    stamp = runner.file_stamp(source)
    record = stamp, folder.name, (), inputs[1:], 0
    assert runner._validate_manifest(tmp_path, record, stamp) == ((), str(folder))
    assert runner._empty_route(tmp_path, folder, record) == "layouts"
    (tmp_path / "use-tier0").touch()
    assert runner._empty_route(tmp_path, folder, record) == "monitor"
    watch = record + ((bytes(32),),)
    assert runner._validate_manifest(tmp_path, watch, stamp) == ((), str(folder))
    assert runner._empty_route(tmp_path, folder, watch) == "monitor"


def test_route_rejects_inconsistent_or_malformed_records(tmp_path):
    folder, source, inputs = stage(tmp_path)
    stamp = runner.file_stamp(source)
    for names, deps, mode in [
        ((), inputs, "unknown"), ((), inputs, "passthrough"), ((), inputs, "monitor"),
        ((), inputs[1:], "layouts"), ((), ((),), "layouts"), (("helper",), inputs, "layouts"),
    ]:
        record = stamp, folder.name, names, deps, 0, (), mode
        assert runner._validate_manifest(tmp_path, record, stamp) is None


def test_losing_monitor_request_cannot_redirect_published_layout(tmp_path, monkeypatch):
    folder, source, inputs = stage(tmp_path)
    stamp = runner.file_stamp(source)
    worker.publish(str(folder / "feedback"), stamp, {}, inputs, False)
    original = (tmp_path / "ready").read_bytes()
    other = tmp_path / "456"
    other.mkdir()
    task = other / "feedback"
    task.write_bytes(marshal.dumps((stamp, sys.path, {}, "auto", (), True)))
    monkeypatch.setattr(sys, "path", list(sys.path))
    worker._publish_once(str(task))
    assert original == (tmp_path / "ready").read_bytes()
    assert runner._read_manifest(tmp_path)[6] == "layouts"
    assert not (tmp_path / "use-tier0").exists()

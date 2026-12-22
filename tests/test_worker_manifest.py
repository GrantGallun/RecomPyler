"""A new worker generation must not replace ready with a damaged manifest."""
import marshal
from contextlib import contextmanager
from pathlib import Path

import pytest

from recompyler import _run_cache_worker as worker


@pytest.mark.parametrize("damage", ["truncated", "extended", "changed", "dependency", None])
def test_worker_verifies_staged_manifest_before_replacement(tmp_path, monkeypatch, damage):
    from _recompyler_run import file_stamp

    ready = tmp_path / "ready"
    ready.write_bytes(b"previous")
    directory = tmp_path / "123"
    directory.mkdir()
    dependency = tmp_path / "dep.py"
    dependency.write_text("x = 1")
    stamp = file_stamp(dependency)
    job = {"dep": (str(dependency), stamp, {}, {})}
    pruned = []
    monkeypatch.setattr(worker, "_prune", lambda *args: pruned.append(args))

    @contextmanager
    def staged_open(path, mode):
        with open(path, mode) as stream:
            yield stream
        if Path(path) == directory / "manifest" and mode == "wb":
            staged = Path(path)
            data = staged.read_bytes()
            if damage == "truncated":
                staged.write_bytes(data[:-1])
            elif damage == "extended":
                staged.write_bytes(data + b"x")
            elif damage == "changed":
                staged.write_bytes(bytes([data[0] ^ 1]) + data[1:])
            elif damage == "dependency":
                dependency.write_text("x = 123")

    monkeypatch.setattr(worker, "open", staged_open, raising=False)
    worker.publish(str(directory / "feedback"), stamp, job)
    if damage is not None:
        assert ready.read_bytes() == b"previous"
        assert not pruned
    else:
        assert marshal.loads(ready.read_bytes()) == (
            stamp, "123", (), ((str(dependency), stamp),), 0)
        assert pruned == [(str(tmp_path), "123")]

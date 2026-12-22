import marshal
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows runner")
SOURCE = Path(__file__).resolve().parents[1] / "src"
WORKER = SOURCE / "recompyler" / "_run_cache_worker.py"
RUN_PUBLISHER = """
import runpy
import sys
import time
from pathlib import Path

worker, task, hold = sys.argv[1:]
publish_once = runpy.run_path(worker)["_publish_once"]

def publish(task, source_stamp, job, layout_inputs=(), monitor=None, cold_generators=()):
    marker = Path(task).with_name("started")
    marker.touch()
    if hold == "hold":
        time.sleep(30)
    if hold == "fail":
        raise RuntimeError("compiler failed")

publish_once.__globals__["publish"] = publish
publish_once(task)
"""


def test_worker_lease_survives_age_and_releases_on_exit(tmp_path):
    from _recompyler_run import _build_in_progress

    def task_for(generation):
        task = tmp_path / str(generation) / "feedback"
        task.parent.mkdir()
        task.write_bytes(marshal.dumps(((0, 0, 0), [str(SOURCE)], {})))
        return task

    def command(task, mode="exit"):
        return [sys.executable, "-I", "-S", "-c", RUN_PUBLISHER, str(WORKER), str(task), mode]

    first = task_for(1)
    assert not _build_in_progress(tmp_path)
    owner = subprocess.Popen(command(first, "hold"))
    try:
        deadline = time.monotonic() + 5
        while not first.with_name("started").exists():
            assert owner.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.01)
        lease = tmp_path / "building.lease"
        old = time.time() - 120
        os.utime(lease, (old, old))
        assert _build_in_progress(tmp_path)
        contender = task_for(2)
        subprocess.run(command(contender), check=True, timeout=5)
        assert not contender.with_name("started").exists()
        assert _build_in_progress(tmp_path)
    finally:
        owner.kill()
        owner.wait(timeout=5)

    assert lease.is_file()
    assert not _build_in_progress(tmp_path)
    failed = task_for(3)
    result = subprocess.run(command(failed, "fail"), capture_output=True, timeout=5)
    assert result.returncode == 1 and b"compiler failed" in result.stderr
    assert not _build_in_progress(tmp_path)

    retry = task_for(4)
    subprocess.run(command(retry), check=True, timeout=5)
    assert retry.with_name("started").is_file()
    assert not _build_in_progress(tmp_path)

    # A delayed contender sees a valid publication after acquiring the lease.
    (tmp_path / "ready").write_bytes(marshal.dumps(((0, 0, 0), "4", (), (), 0)))
    duplicate = task_for(5)
    subprocess.run(command(duplicate), check=True, timeout=5)
    assert not duplicate.with_name("started").exists()

    # An expired retry marker lets a subsequent worker try again.
    (tmp_path / "ready").write_bytes(marshal.dumps(((0, 0, 0), "4", (), (), 1)))
    expired = task_for(6)
    subprocess.run(command(expired), check=True, timeout=5)
    assert expired.with_name("started").is_file()

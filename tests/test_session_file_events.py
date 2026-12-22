"""Auto sessions must notice real edits even while no jobs are being submitted."""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys

import pytest

from recompyler._session_policy import SessionPolicy


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    directory = tmp_path / "project" / "src"
    directory.mkdir(parents=True)
    main = directory / "job.py"
    helper = directory / "local_rate.py"
    main.write_bytes(b"import local_rate\nprint(local_rate.cost + 1)\n")
    helper.write_bytes(b"cost = 1\n")
    return main, helper


def _start(main):
    raw, guard = SessionPolicy.read_source(str(main), native=True)
    policy = SessionPolicy(raw, str(main), guard=guard)
    assert policy.choose([])[0] == "local"
    return policy


# Run edits in a separate interpreter while the session is idle. A watcher
# which requires a job to release a writer will time out instead of deadlocking.
_EDITOR = r"""
import os
from pathlib import Path
import sys
path = Path(sys.argv[1])
stamp = path.stat()
new = path.read_bytes().replace(b"1", b"2")

def save(target):
    target.write_bytes(new)
    os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
"""


def _command(path, edit):
    return [sys.executable, "-I", "-S", "-c", _EDITOR + edit, str(path)]


def _edit(path, edit):
    subprocess.run(_command(path, edit), check=True, timeout=10)


def test_ancestor_renamed_and_original_path_repopulated(project):
    main, _ = project
    policy = _start(main)
    _edit(main, """
root = path.parent.parent
root.rename(root.with_name("previous"))
path.parent.mkdir(parents=True)
save(path)
path.with_name("local_rate.py").write_bytes(b"cost = 1\\n")
""")
    assert policy.choose([])[0] == "process"


def test_steady_native_validation_needs_no_reads_or_directory_scans(project, monkeypatch):
    from recompyler import _session_policy, _source_guard

    main, helper = project
    policy = _start(main)
    inputs = [policy.guard, policy.analysis.helpers[helper.stem][1], policy.analysis.imports]
    if not all(item.watch and item.watch() for item in inputs):
        pytest.skip("requires native file and directory notifications")

    def unexpected(*args):
        pytest.fail("steady validation touched the filesystem")

    monkeypatch.setattr(_source_guard, "open", unexpected, raising=False)
    monkeypatch.setattr(policy.guard.reader, "stamp", unexpected)
    with monkeypatch.context() as patch:
        patch.setattr(_session_policy, "_nearby", unexpected)
        for _ in range(50):
            assert policy.choose([])[0] == "local"
    # Breaking only the directory decision must not invalidate source bytes.
    main.with_name("notes.txt").write_bytes(b"unrelated")
    assert policy.choose([])[0] == "local"


@pytest.mark.parametrize("existing", [False, True])
def test_package_shadows_unchanged_source(project, existing):
    main, helper = project
    package = helper.with_suffix("")
    if existing:
        package.mkdir()
    policy = _start(main)
    package.mkdir(exist_ok=True)
    (package / "__init__.py").write_bytes(b"raise AssertionError('never execute')\n")
    assert policy.choose([])[0] == "process"


def test_new_local_module_shadows_previously_absent_dependency(project):
    main, _ = project
    main.write_bytes(b"import numpy\nprint(numpy.sum([1, 2]))\n")
    raw, guard = SessionPolicy.read_source(str(main), native=True)
    policy = SessionPolicy(raw, str(main), guard=guard)
    assert policy.choose([])[0] == "shared"
    main.with_name("numpy.py").write_bytes(b"raise AssertionError('never execute')\n")
    assert policy.choose([])[0] == "process"


def test_writable_mapping_is_visible_before_flush(project):
    import mmap

    main, helper = project
    policy = _start(main)
    with helper.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapping:
        mapping[mapping.find(b"1")] = ord("2")
        assert policy.choose([])[0] == "process"


def test_existing_writable_mapping_cannot_certify_future_reads(project):
    import mmap

    main, helper = project
    with helper.open("r+b") as stream:
        mapping = mmap.mmap(stream.fileno(), 0)
    with mapping:
        policy = _start(main)
        mapping[mapping.find(b"1")] = ord("2")
        assert policy.choose([])[0] == "process"


def test_registering_notifications_does_not_block_concurrent_replace(project):
    from recompyler._source_guard import stamp_reader, subscribe

    main, _ = project
    reader = stamp_reader(True)
    token = subscribe(reader, str(main))
    if token is None:
        pytest.skip("requires native file notifications")
    edit = """
tmp = path.with_suffix(".pending")
for i in range(100):
    tmp.write_bytes(new)
    tmp.replace(path)
"""
    with subprocess.Popen(_command(main, edit)) as writer:
        try:
            for _ in range(2000):
                if writer.poll() is not None:
                    break
                subscribe(reader, str(main))
            assert writer.wait(timeout=10) == 0
        finally:
            if writer.poll() is None:
                writer.kill()
                writer.wait(timeout=10)
    assert not token()


@pytest.mark.parametrize("index", [0, 1])
def test_hardlink_write_outside_project(project, tmp_path, index):
    alias = tmp_path / "other.py"
    try:
        os.link(project[index], alias)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"hard links unavailable on the test volume ({exc})")
    policy = _start(project[0])
    _edit(alias, "save(path)")
    assert policy.choose([])[0] == "process"


def test_hardlink_created_after_source_validation(project, tmp_path):
    # A watcher might reject multiply linked files only at installation.
    main, helper = project
    try:
        os.link(helper, tmp_path / "probe")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"hard links unavailable on the test volume ({exc})")
    (tmp_path / "probe").unlink()
    policy = _start(main)
    _edit(helper, """
alias = path.parents[2] / "other.py"
os.link(path, alias)
save(alias)
alias.unlink()
""")
    assert policy.choose([])[0] == "process"


@pytest.mark.parametrize("index", [0, 1])
def test_rapid_atomic_saves_preserve_length_and_mtime(project, index):
    policy = _start(project[0])
    _edit(project[index], """
temporary = path.with_suffix(".new")
for _ in range(16):
    save(temporary)
    temporary.replace(path)
assert path.stat().st_size == stamp.st_size
assert path.stat().st_mtime_ns == stamp.st_mtime_ns
""")
    for _ in range(3):
        assert policy.choose([])[0] == "process"


@pytest.mark.parametrize("index", [0, 1])
def test_deleted_source_recreated_between_jobs(project, index):
    policy = _start(project[0])
    _edit(project[index], "path.unlink()\nsave(path)")
    assert policy.choose([])[0] == "process"


def test_long_session_sees_helper_write_before_writer_closes(project):
    main, helper = project
    policy = _start(main)
    for _ in range(100):
        assert policy.choose([])[0] == "local"

    edit = """
with path.open("r+b") as stream:
    stream.write(new)
    stream.flush()
    print("ready", flush=True)
    sys.stdin.buffer.read(1)
"""
    # Use a pipe for synchronization. A marker file could deliver an
    # unrelated directory event and hide a missed change to the helper.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with subprocess.Popen(_command(helper, edit), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as writer:
            try:
                assert pool.submit(writer.stdout.readline).result(timeout=10).strip() == b"ready"
                assert policy.choose([])[0] == "process"
                writer.stdin.close()
                assert writer.wait(timeout=10) == 0
            finally:
                if writer.poll() is None:
                    writer.kill()
                    writer.wait(timeout=10)
    assert policy.choose([])[0] == "process"

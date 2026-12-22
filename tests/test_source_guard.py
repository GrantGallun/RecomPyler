"""Check the notification contract independently of filesystem capabilities."""
import pytest

from recompyler import _source_guard as guards


class Reader:
    def __init__(self):
        self.version = 0
        self.opens = 0
        self.stamps = 0

    def __call__(self, path):
        self.stamps += 1
        return (1, 1, 1, 1, 3)  # Intentionally stale across events.

    def watch(self, path, directory):
        self.opens += 1
        generation = self.version
        return lambda: self.version == generation


def test_event_overrides_stamp_and_rearms_only_on_matching_content(tmp_path, monkeypatch):
    path = tmp_path / "script.py"
    path.write_bytes(b"x=1")
    reader = Reader()
    raw, guard = guards.SourceGuard.read(str(path), reader)
    assert raw == b"x=1"
    reader.version += 1
    path.write_bytes(b"x=2")
    assert not guard.matches()
    path.write_bytes(raw)
    assert guard.matches()
    assert reader.opens == 3 and reader.stamps == 2
    monkeypatch.setattr(guards, "open", lambda *a: pytest.fail("steady read"), raising=False)
    assert all(guard.matches() for _ in range(100))
    assert reader.opens == 3 and reader.stamps == 2


@pytest.mark.parametrize("initial", [True, False])
def test_break_between_open_and_verification_cannot_certify_a_snapshot(tmp_path, monkeypatch, initial):
    path = tmp_path / "app.py"
    path.write_bytes(b"x=1")
    reader = Reader()
    if not initial:
        _, guard = guards.SourceGuard.read(str(path), reader)
        reader.version += 1

    def raced(*args):
        reader.version += 1
        return open(*args)

    monkeypatch.setattr(guards, "open", raced, raising=False)
    if initial:
        _, guard = guards.SourceGuard.read(str(path), reader)
    else:
        assert not guard.matches()
    assert guard.watch is guard.stamp is None
    path.write_bytes(b"x=2")
    assert not guard.matches()


def test_broken_watch_can_resume_session_but_cannot_certify_timing_interval(tmp_path):
    path = tmp_path / "lib.py"
    path.write_bytes(b"x=1")
    reader = Reader()
    _, guard = guards.SourceGuard.read(str(path), reader)
    reader.version += 1
    assert not guard.stable()
    assert guard.matches()


def test_unsupported_watch_is_not_retried_per_job(tmp_path):
    path = tmp_path / "app.py"
    path.write_bytes(b"x=1")
    calls = []

    def reader(path):
        return None

    def unsupported(*args):
        calls.append(args)
        raise OSError

    reader.watch = unsupported
    _, guard = guards.SourceGuard.read(str(path), reader)
    assert guard.matches()
    path.write_bytes(b"x=2")
    assert not guard.matches()
    assert len(calls) == 1

"""Whole-process comparisons keep cache reuse and after-exit waits distinct."""
from hashlib import sha256
from pathlib import Path

import pytest


@pytest.fixture
def panel(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/kernel_lab"))
    import compare_release_processes
    return compare_release_processes


def test_process_order_and_private_caches(panel, tmp_path, monkeypatch):
    calls = []
    expected = sha256(b"result").hexdigest()

    def launch(tree, command, env, work):
        assert command[-1].read_bytes() == b"program" and not list(work.iterdir())
        calls.append((command[0], env["RECOMPYLER_CACHE"], env["RECOMPYLER_LIBRARY_CACHE"]))
        return dict(process_ms=7, tail_ms=40, stdout=expected, stderr=sha256(b"").hexdigest(), files={})

    monkeypatch.setattr(panel, "observe", launch)
    commands = {lane: [lane] for lane in ("stock", "baseline", "candidate", "bundled")}
    for rep in (0, 1):
        target = tmp_path / str(rep)
        target.mkdir()
        row = panel.measure(None, commands, target, b"program", dict(stdout_sha256=expected), 0, rep)
        assert len(row) == 6
        assert row["candidate_repeat"] == dict(process_ms=7, tail_ms=40)
    assert [c[0] for c in calls[:6]] == [c[0] for c in reversed(calls[6:])]
    for field in (1, 2):
        assert len({c[field] for c in calls}) == 8
    for offset in (0, 6):
        assert calls[offset + 1] == calls[offset + 2]
        assert calls[offset + 3] == calls[offset + 4]


@pytest.mark.parametrize("change", ["stdout", "stderr", "files", "source"])
def test_process_observation_rejects_divergence(panel, tmp_path, monkeypatch, change):
    expected = sha256(b"").hexdigest()

    def launch(tree, command, env, work):
        sample = dict(process_ms=1, tail_ms=0, stdout=expected, stderr=expected, files={})
        if change == "source":
            command[-1].write_bytes(b"changed")
        else:
            sample[change] = "unexpected"
        return sample

    monkeypatch.setattr(panel, "observe", launch)
    with pytest.raises(RuntimeError, match="changed output or files"):
        panel.measure(None, {"stock": ["python"]}, tmp_path, b"script", dict(stdout_sha256=expected), 0, 0)


def test_speedups_use_program_medians_without_adding_waits(panel):
    def row(ms):
        return {key: dict(process_ms=t, tail_ms=100 if key == "candidate" else 0)
                for key, t in zip(("stock", "bundled", "baseline", "baseline_repeat", "candidate",
                                   "candidate_repeat"), (8, 10, 12, 4, ms, 2))}

    records = {"a": dict(group="added", samples=[row(4), row(99), row(4)]),
               "b": dict(group="shared", samples=[row(16)])}
    result = panel.summarize(records)
    assert result["added"]["candidate"]["stock"]["speedup"] == pytest.approx(2)
    assert result["all"]["candidate"]["stock"]["speedup"] == pytest.approx(1)
    assert result["all"]["candidate"]["candidate_tail_ms"] == 400
    assert result["all"]["candidate_repeat"]["baseline_repeat"]["speedup"] == pytest.approx(2)

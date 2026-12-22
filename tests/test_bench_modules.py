"""Check benchmark scheduling and validation independently of process noise."""
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import bench_modules
    return bench_modules


def test_runtime_order_and_medians(harness, monkeypatch, tmp_path):
    launches = []
    times = []
    commands = [sys.executable, "launcher", "runtime"]
    for mode in (0, 2, 1, 1, *(i for order in permutations(range(3)) for i in order)):
        times.extend((0, (4, 2, 3)[mode]))
    clock = iter(times)
    monkeypatch.setattr(harness, "time", SimpleNamespace(perf_counter=lambda: next(clock)))

    def run(cmd, **kw):
        launches.append(commands.index(cmd[0]))
        assert cmd[-3:] == ["-m", "base64", "README.md"]
        assert ("run" in cmd) == (cmd[0] == "launcher")
        assert ("--stats" in cmd) == (len(launches) == 4)
        return SimpleNamespace(returncode=0, stdout=b"ok", stderr=b"mode=cold")

    monkeypatch.setattr(harness, "subprocess", SimpleNamespace(run=run))
    assert harness.benchmark("base64", "launcher", 6, tmp_path, runtime="runtime") == [2.0, 1.5]
    assert launches[:4] == [0, 2, 1, 1]
    orders = [tuple(launches[i:i + 3]) for i in range(4, len(launches), 3)]
    assert sorted(orders) == list(permutations(range(3)))


@pytest.mark.parametrize("bad_launch", [2, 3, 4, 5, 22])
def test_checks_every_output(harness, monkeypatch, tmp_path, bad_launch):
    attempts = 0

    def run(cmd, **kw):
        nonlocal attempts
        attempts += 1
        output = b"ok!" if attempts == bad_launch else b"ok"
        return SimpleNamespace(returncode=0, stdout=output, stderr=b"mode=cold")

    monkeypatch.setattr(harness, "subprocess", SimpleNamespace(run=run))
    with pytest.raises(ValueError, match="at byte 2"):
        harness.benchmark("base64", "launcher", 6, tmp_path, runtime="runtime")
    assert attempts == bad_launch

"""Checks for the portable, stock and runtime performance comparison."""
import itertools
import json
import sys

import pytest

from tools.kernel_lab import bench_field as field


def test_sources_strip_the_harness_and_keep_the_benchmark(tmp_path):
    source = tmp_path / "bm_pidigits" / "run_benchmark.py"
    source.parent.mkdir()
    source.write_text('import itertools\nimport pyperf\ndef calc_ndigits(n): return n\n'
                      'if __name__ == "__main__":\n    raise ValueError\n')
    [(name, text)] = field.sources(tmp_path, ["pidigits"])
    assert name == "pidigits"
    assert "import itertools" in text and "def calc_ndigits" in text
    assert "pyperf" not in text and "raise" not in text
    assert "print(calc_ndigits(" in text
    source.write_text("import pyperf\n")
    with pytest.raises(ValueError, match="harness"):
        list(field.sources(tmp_path, ["pidigits"]))


def test_control_orders_and_output_checks(tmp_path, monkeypatch):
    script = tmp_path / "case.py"
    script.write_text("print(1)")
    exe = tmp_path / "test.exe"
    runtime = tmp_path / "runtime" / "python.exe"
    calls = []

    def launch(cmd, path, env, expected=None):
        assert path == script
        assert env["PYTHON_JIT"] == env["PYTHONHASHSEED"] == "0"
        assert expected == (b"1" if calls else None)
        side = [sys.executable, runtime, exe].index(cmd[0])
        calls.append(side)
        return (120, 90, 60)[side], b"1", "[recompyler] mode=warm-cache"

    monkeypatch.setattr(field, "launch", launch)
    monkeypatch.setattr(field, "wait_for_worker", lambda path: (1.0, True))
    row = field.run_case(script, exe, 6)
    assert calls[:4] == [0, 1, 2, 2] and calls[-1] == 2
    assert set(zip(*[iter(calls[4:-1])]*3)) == set(itertools.permutations(range(3)))
    assert row["vs_stock"] == 2 and row["vs_runtime"] == 1.5
    assert row["mode"] == ["warm-cache"]*2 and row["wins"] == 6


def test_failed_case_is_recorded_and_cannot_shadow_a_package(tmp_path, monkeypatch):
    exe = tmp_path / "test.exe"
    exe.touch()
    output = tmp_path / "report.json"

    def fail(script, *args):
        assert script.name != "numpy.py"
        raise ValueError("output differs")

    monkeypatch.setattr(field, "run_case", fail)
    monkeypatch.setattr(sys, "argv", ["field", "--launcher", str(exe), "--cases", "numpy",
                                      "--output", str(output)])
    assert field.main() == 1
    assert json.loads(output.read_text())["cases"]["numpy"]["error"] == "output differs"
    with pytest.raises(SystemExit):
        field.main()


def test_unpublished_cache_is_optional_only_when_no_job_started(tmp_path):
    from tools.bench_suite import wait_ready

    assert wait_ready(tmp_path, timeout=0, allow_uncached=True) is False
    with pytest.raises(TimeoutError):
        wait_ready(tmp_path, timeout=0)
    (tmp_path / "feedback").touch()
    with pytest.raises(TimeoutError):
        wait_ready(tmp_path, timeout=0, allow_uncached=True)
    (tmp_path / "ready").touch()
    assert wait_ready(tmp_path, allow_uncached=True) is True


def test_cache_pairing_checks_route_before_counting_wins(tmp_path, monkeypatch):
    (tmp_path / "module.typed-module").touch()
    trials = []

    def launch(cmd, script, env, expected):
        assert expected == b"out"
        bypass = "_RECOMPYLER_TUNE_TRIAL" in env
        mode = "tuned-passthrough" if bypass else "warm-cache"
        if "--stats" not in cmd:
            trials.append(bypass)
        return 50 if bypass else 100, expected, f"[recompyler] mode={mode} hits=0"

    monkeypatch.setattr(field, "launch", launch)
    args = (tmp_path / "script.py", ["launcher"], tmp_path, {}, b"out", 2)
    result = field.compare_cache(*args)
    assert result["wins"] == 0 and result["vs_bypass"] == 0.5
    assert trials == [False, True, True, False]
    monkeypatch.setattr(field, "launch", lambda *a: (50, b"out", "[recompyler] mode=warm-cache hits=1"))
    with pytest.raises(ValueError, match="tuned-passthrough"):
        field.compare_cache(*args)

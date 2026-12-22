"""Guard the automated coverage search against misleading recommendations."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from tools.kernel_lab import coverage_search as search


def variants(s, budget=12):
    rows = [dict(name="score@1#1", remaining_ms=5)]
    return [(tuple(e.rule for e in group), text)
            for group, text in search.proposals(s, rows, budget)]


def test_search_composes_overlapping_edits_and_preserves_utf8():
    s = """def score(data):
    résultat = 0
    for i in range(0, 7):
        section = data[i:i+4]
        for x in section:
            résultat += x
    return résultat
"""
    choices = variants(s)
    assert any("résultat += sum((data[i:i+4]))" in text for _, text in choices)
    assert any("range(7)" in text for _, text in choices)
    assert len(variants(s, 2)) == 2
    assert len({text for _, text in choices}) == len(choices)
    for _, text in choices:
        ns = {}
        exec(text, ns)
        assert ns["score"](list(range(12))) == 126


def test_no_inline_of_captured_or_reused_values():
    for tail in ("return sum(i + x for i in data)", "return lambda: x",
                 "y = x + 1\n    return x + y"):
        s = "def score(data):\n    x = data[0]\n    " + tail + "\n"
        assert all("x = data[0]" in text for _, text in variants(s))
    s = "def score(data):\n    x = data\n    return sum(i*i for i in x)\n"
    assert any("in (data)" in text for _, text in variants(s))


def test_hot_function_selection_and_ambiguous_names():
    rows = [dict(name="score@1#1", remaining_ms=0), dict(name="score@3#2", remaining_ms=15)]
    assert search.function_keys(rows) == {("score", 3): "score@3#2"}
    with pytest.raises(ValueError, match="ambiguous"):
        search.work({"builds": [dict(rows=rows)]}, "score@1#1")


def test_gate_requires_wins_speed_and_stock_advantage():
    assert search.decision([10]*4, [5]*4, [9]*4, 1.1)["passed"]
    assert not search.decision([10]*4, [9.5]*4, [12]*4, 1.1)["passed"]
    assert not search.decision([10]*4, [5]*4, [4]*4, 1.1)["passed"]
    assert not search.decision([10]*4, [2, 2, 11, 12], [9]*4, 1.1)["passed"]


def test_output_mismatch_and_holdout_cannot_produce_a_patch(tmp_path, monkeypatch):
    script = tmp_path / "input.py"
    original = "def score(a):\n    x = a\n    return sum(x)\nprint(score([1]))\n"
    script.write_text(original)
    out = tmp_path / "out"
    out.mkdir()
    args = SimpleNamespace(inputs=[["train"], ["unseen"]], output=out, screen=1,
                           budget=1, finalists=1, timeout=10, pairs=4, min_gain=1.1)
    monkeypatch.setattr(search, "check_run", lambda *a: (SimpleNamespace(stdout=b"1"), 1))

    def mock_audit(path, launchers, options, tmp):
        new = path.name == "candidate.py"
        row = dict(name="score@1#1", remaining_ms=10, regions=int(new))
        stdout = b"2" if new and options.args == ["unseen"] else b"1"
        return dict(stdout_sha256=sha256(stdout).hexdigest(),
                    builds=[dict(rows=[row], process=[1 if new else 9])])

    monkeypatch.setattr(search, "audit", mock_audit)
    monkeypatch.setattr(search, "confirm", lambda *a: dict(passed=True))
    report = search.search(script, script, args, tmp_path)
    assert report["selected"] is None
    assert "differs" in report["candidates"][0]["reason"]
    assert script.read_text() == original
    assert not list(out.iterdir())


def test_replay_rejects_changed_source_before_execution(tmp_path):
    source = tmp_path / "input.py"
    source.write_text("raise RuntimeError()")
    report = tmp_path / "report.json"
    report.write_text(json.dumps(dict(sha256="different")))
    with pytest.raises(ValueError, match="changed"):
        search.replay(source, source, SimpleNamespace(recheck=report), tmp_path)


def test_work_and_speed_are_independent():
    from tools.kernel_lab.coverage_audit import performance_flags

    def record(times, work):
        return dict(stock_process=[10]*4, builds=[
            dict(process=[12]*4, rows=[dict(regions=0)]),
            dict(process=times, rows=[dict(regions=work)])])

    flags = performance_flags(dict(slow=record([14]*4, 1), flat=record([11]*4, 1),
                                   fast=record([6]*4, 1), noisy=record([14, 9, 9, 14], 0)))
    assert [(r["case"], r["reason"]) for r in flags] == [
        ("slow", "possible regression"), ("flat", "extra work without a confirmed win")]


def test_regression_exit_status_is_opt_in(monkeypatch, tmp_path):
    from tools.kernel_lab import coverage_audit as ca

    script = tmp_path / "probe.py"
    script.write_text("print(1)")
    sample = dict(stock_process=[10]*4, builds=[
        dict(process=[12]*4, rows=[]), dict(process=[16]*4, rows=[])])
    monkeypatch.setattr(ca, "audit", lambda *a: sample)
    monkeypatch.setattr(ca, "report", lambda *a: None)
    args = ["audit", "--launcher", str(script), "--previous", str(script),
            "--samples", "4", str(script)]
    monkeypatch.setattr(ca.sys, "argv", args)
    assert ca.main() == 0
    monkeypatch.setattr(ca.sys, "argv", args + ["--fail-regressions"])
    assert ca.main() == 1

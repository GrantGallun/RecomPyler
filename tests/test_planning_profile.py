"""Deterministic standalone planner diagnostics and baseline retention."""
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/kernel_lab/profile_native_planning.py"
profile = runpy.run_path(str(TOOL))


def test_grouped_ignores_insertion_order_and_collapses_callers():
    cause = profile["fallback"]("lowering", "unsupported store")
    records = {"z": {"fallback": cause}, "accepted": {"payload": "yes"},
               "a": {"fallback": dict(cause, function="f", source_line=17)},
               "b": {"fallback": profile["fallback"]("input", "empty or oversized source")}}
    groups = profile["grouped"](records)
    assert groups == profile["grouped"](dict(reversed(records.items())))
    assert [group["programs"] for group in groups] == [["b"], ["a", "z"]]
    assert groups[1]["loss"] == "NO_NATIVE_PLAN"


def test_retention_catches_loss_even_when_counts_increase(tmp_path, monkeypatch):
    def result(folder, args):
        records = {}
        for name in ("a", "b", "c"):
            accepted = (folder.name == "old") == (name == "a")
            row = dict.fromkeys(profile["COUNTS"], 0)
            row.update(source=name, payload="hash" if accepted else None, ns=[1])
            if not accepted:
                row["fallback"] = profile["fallback"]("admission", "cannot lower")
            records[name] = row
        return dict(programs=records, fallbacks=profile["grouped"](records))

    main = profile["main"]
    monkeypatch.setitem(main.__globals__, "run", result)
    argv = [str(TOOL), "--baseline", "old", "--candidate", "new"]
    monkeypatch.setattr(sys, "argv", argv)
    main()  # The default remains diagnostic only.
    output = tmp_path / "report.json"
    argv.extend(["--output", str(output), "--require-retention"])
    with pytest.raises(SystemExit, match="Lost baseline plans for a"):
        main()
    assert json.loads(output.read_text())["candidate"]["fallbacks"][0]["programs"] == ["a"]


def test_reject_different_inputs_before_comparing():
    with pytest.raises(ValueError, match="Different source inputs"):
        profile["compare"]({"x": {"source": "old"}}, {"x": {"source": "new"}})


def test_explain_unexecuted_sources_in_isolated_profiler(tmp_path):
    # CPython audit hooks are permanent, so run the actual counter pass
    # in a disposable interpreter, as the CLI does with portable releases.
    script = """
import json, pathlib, runpy, sys
root = pathlib.Path(sys.argv[1])
sys.path[:0] = [str(root / 'tools'), str(root / 'src')]
import _native_run as planner
tool = runpy.run_path(str(root / 'tools/kernel_lab/profile_native_planning.py'))
sources = {
    'valid': b'print(1)',
    'empty': b'',
    'invalid': b'if False',
    'effect': b'open("unexpected", "w")\\nprint(1)',
    'lower': b'def fail(x):\\n    return x.hex()\\nprint(fail(1))',
}
rows = tool['timed'](planner, sources, 1)
tool['counters'](planner, sources, rows)
print(json.dumps(rows))
"""
    rows = json.loads(subprocess.check_output(
        [sys.executable, "-I", "-B", "-c", script, str(ROOT)], cwd=tmp_path))
    assert not (tmp_path / "unexpected").exists()
    assert "fallback" not in rows["valid"] and rows["valid"]["payload"]
    assert rows["empty"]["fallback"]["pass"] == "input"
    assert rows["invalid"]["fallback"]["source_line"] == 1
    assert rows["invalid"]["fallback"]["pass"] == "syntax"
    assert rows["effect"]["fallback"]["pass"] == "admission"
    assert rows["lower"]["fallback"]["loss"] == "NO_NATIVE_PLAN"
    assert rows["lower"]["fallback"]["pass"] == "lowering"
    assert rows["lower"]["fallback"]["function"] == "fail"
    assert rows["lower"]["fallback"]["source_line"] == 2
    assert "LOAD_ATTR" in rows["lower"]["fallback"]["reason"]
    assert all(r["fallback"]["reason"] and r["fallback"]["site"]
               for r in rows.values() if not r["payload"])



def test_usage_separates_no_repeat_from_unconsumed_plans(tmp_path):
    path = tmp_path / "requests.jsonl"
    rows = {}
    with path.open("w", encoding="utf-8") as log:
        for name, routes in (("a", "cnr"), ("b", "cn"), ("c", "cc"), ("d", "c"), ("e", "cc")):
            rows[name + ".py"] = {"source": name, "payload": None if name == "e" else "plan"}
            for i, route in enumerate(routes):
                result = [0, str(i), []]
                print(json.dumps(dict(case=name, source=name, arg=str(i), ok=True,
                                      expected=result, got=result, route={"c": "child", "n": "native",
                                                                         "r": "reused"}[route])), file=log)
    usage, traces = profile["observed_use"](rows, path)
    assert usage == {"reused": ["a.py"], "executed_without_reuse": ["b.py"],
                     "never_native": ["c.py"], "no_successful_repeat": ["d.py"],
                     "declined": ["e.py"]}
    old = traces["a.py"]
    lost = [*old[:-1], (*old[-1][:2], "child")]
    assert profile["lost_reuse"](traces, {**traces, "a.py": lost}) == ["a.py"]
    with pytest.raises(ValueError, match="Different worker inputs"):
        profile["lost_reuse"](traces, {**traces, "a.py": list(reversed(old))})
    rows["a.py"]["source"] = "changed"
    with pytest.raises(ValueError, match="Different request source"):
        profile["observed_use"](rows, path)


@pytest.mark.parametrize("route, ok", [("native", True), ("child", False), ("unknown", True)])
def test_usage_requires_verified_cold_requests(tmp_path, route, ok):
    path = tmp_path / "requests.jsonl"
    path.write_text(json.dumps(dict(case="a", source="id", arg="0", ok=ok, route=route,
                                    expected=[0, "", []], got=[0, "", []])))
    with pytest.raises(ValueError, match="Invalid worker observation"):
        profile["observed_use"]({"a": {"source": "id", "payload": "plan"}}, path)

"""Correctness and reuse are gates, including on previously admitted cases."""
from pathlib import Path
import runpy

import pytest


def loop():
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/kernel_lab/native_coverage_loop.py"))


def test_partial_reuse_is_a_regression_and_never_a_win():
    trials = [{"routes": ["child", "native", "reused"], "ms": [30, 2, 1]}]
    unstable = [*trials, {"routes": ["child"] * 3, "ms": [20, 1, 1]}]
    comparison = loop()["summarize"]({"example": {"before": trials, "after": unstable}})
    assert comparison["lost"] == ["example"]
    assert comparison["gained"] == []


def test_first_request_native_requires_immediate_and_continued_reuse():
    api = loop()
    first = [{"routes": ["native", "reused", "reused"], "ms": [5, 1, 1]}]
    delayed = [{"routes": ["child", "native", "reused"], "ms": [25, 2, 1]}]
    result = api["summarize"]({"job": {"before": delayed, "after": first}})
    assert result["reused"] == ["job"] and not result["lost"] and not result["gained"]
    for invalid in (["native", "native", "reused"], ["native", "reused", "child"],
                    ["reused"] * 3, ["child", "native"], ["child", "native", "reused", "native"]):
        assert not api["resident_history"](invalid)


def test_uncovered_families_rank_by_total_warm_time():
    def trials(t):
        return [{"routes": ["child"] * 3, "ms": [500, 500, t]}]
    rows = {name: {"before": trials(t), "after": trials(t)}
            for name, t in [("a.x", 5), ("b.y", 9), ("a.z", 6)]}
    assert loop()["summarize"](rows)["remaining_ms"] == [("a", 11), ("b", 9)]


def test_variants_have_the_same_output_as_controls(capsys):
    cases = loop()["programs"](13)
    answers = {}
    for name, source in cases.items():
        exec(source, {})
        output = capsys.readouterr().out
        family, consumer = name.split(".")
        assert output == answers.setdefault(consumer, output)
    assert len(answers) >= 4



def test_loop_variants_consume_the_same_sequence_and_break_early(capsys):
    cases = loop()["programs"](8)
    for form in ("inline", "named", "returned", "delegated", "forwarded", "bound", "mapped"):
        for label, expected in (("fold", "500\n"), ("early", "37\n")):
            exec(cases[form + "." + label], {})
            assert capsys.readouterr().out == expected



def test_context_cases_are_equivalent_to_the_original_workload(capsys):
    cases = loop()["programs"](8, contexts=True)
    for context in ("main", "setup", "sequence_list", "sequence_tuple"):
        for form in ("inline", "named", "returned", "bound", "mapped"):
            exec(cases[f"{context}.{form}"], {"__name__": "__main__"})
            assert capsys.readouterr().out == "500\n"



def test_panel_index_separates_fallback_examples_from_successes():
    routes = {"a": ["child"] * 3, "b": ["child"] * 3, "c": ["child", "native", "reused"]}
    examples = {"Yield": ["a.py", "b.py"], "Name": ["a.py", "b.py", "c.py"], "other": ["else.py"]}
    ranking = loop()["panel_gaps"](routes, examples)
    assert ranking == [{"feature": "Yield", "fallback": ["a.py", "b.py"], "resident_count": 0}]



def test_context_cases_include_a_separate_result_assignment(capsys):
    cases = loop()["programs"](8, contexts=True)
    for form in ("inline", "named", "returned", "forwarded", "delegated", "mapped"):
        exec(cases[f"assigned.{form}"], {})
        assert capsys.readouterr().out == "500\n"


def test_rank_prefers_discriminating_features_over_common_syntax():
    routes = {str(i): ["child"] * 3 if i < 3 else ["child", "native", "reused"] for i in range(10)}
    examples = {"Add": [f"{i}.py" for i in range(9)], "Yield": ["0.py", "1.py"]}
    assert loop()["panel_gaps"](routes, examples)[0]["feature"] == "Yield"



def test_per_family_report_separates_new_reuse_from_existing_cases():
    slow = [{"routes": ["child"] * 3, "ms": [50, 20, 20]}]
    fast = [{"routes": ["child", "native", "reused"], "ms": [55, 2, 0.5]}]
    rows = {"named.one": {"before": slow, "after": fast},
            "named.control": {"before": fast, "after": fast}}
    gains = loop()["summarize"](rows)["improvements"]
    assert gains["named"] == {"count": 1, "before_cold_ms": 50, "after_cold_ms": 55,
                              "before_warm_ms": 20, "after_warm_ms": 0.5, "warm_wins": 1}



def test_select_only_pinned_baseline_misses(tmp_path):
    from hashlib import sha256
    pick = loop()["fallback_sources"]
    source = b"print(1)"
    proof = {key: {"source_sha256": sha256(source).hexdigest()} for key in ("a", "b")}
    routes = {"a": ["child"] * 3, "b": ["child", "native", "reused"]}
    path = tmp_path / "a.py"
    path.write_bytes(source)
    assert pick(routes, proof, tmp_path) == {"a": source}
    path.write_bytes(b"print(2)")
    with pytest.raises(ValueError, match="changed fixture"):
        pick(routes, proof, tmp_path)
    with pytest.raises(ValueError, match="complete"):
        pick({"a": []}, proof, tmp_path)

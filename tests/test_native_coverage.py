"""Accounting checks independent of clock speed and the fork adapter."""
from collections import Counter
import sys

import pytest

from tools.kernel_lab.bench_native_coverage import baseline, functions


def test_native_scope_absorbs_inlined_and_recursive_children():
    root = compile("""
def helper(x):
    return x + 1

def parent(x):
    return parent(x - 1) + helper(x) if x else 0

def run():
    return parent(3) + helper(1)

print(run())
""", "scope.py", "exec")
    ids = {c.co_name: id(c) for c in functions(root)}
    expected = Counter({ids["run"]: 1, ids["parent"]: 1, ids["helper"]: 1})
    result, times, calls, nested = baseline(root, Counter({ids["parent"]: 1, ids["helper"]: 4}))
    assert result == "11\n"
    assert calls == expected
    assert set(times) == set(expected)
    assert nested == Counter({ids["helper"]: 3})
    assert sys.monitoring.get_tool(4) is None
    _, _, calls, _ = baseline(root, Counter())
    assert calls == Counter({ids["run"]: 1, ids["parent"]: 4, ids["helper"]: 4})


def test_profiler_releases_hook_on_error():
    with pytest.raises(ZeroDivisionError):
        baseline(compile("def fail(): return 1 / 0\nfail()", "fail.py", "exec"), Counter())
    assert sys.monitoring.get_tool(4) is None


def test_audit_partitions_nested_time_and_reports_changes():
    from tools.kernel_lab.coverage_audit import attribute, opportunities
    trace = dict(nodes=[
        dict(parent=-1, name="<module>@1#0", calls=1, ns=10),
        dict(parent=0, name="outer", calls=2, ns=20),
        dict(parent=1, name="outer", calls=8, ns=30),
        dict(parent=2, name="inner", calls=6, ns=40),
    ], signatures={"outer": ["list[int]", "list[float]"]})
    old = attribute(trace, {"outer": dict(installed=True, hits=1)}, 100)
    new = attribute(trace, {"outer": dict(installed=True, hits=2)}, 100)
    assert sum(r["gap_ms"] for r in old) == 55
    assert sum(r["gap_ms"] for r in new) == 10
    ranked = opportunities({"job": dict(builds=[dict(rows=old), dict(rows=new)])})
    assert sum(r["gap_removed_ms"] for r in ranked) == 45
    assert all(not r["gap_ms"] for r in ranked)
    assert not opportunities({"job": dict(builds=[dict(rows=new)])})


def test_audit_does_not_credit_region_or_zero_hits():
    from tools.kernel_lab.coverage_audit import attribute
    trace = dict(nodes=[dict(parent=-1, name="f", calls=3, ns=100)], signatures={})
    for counter, reason in [({}, "not probed"), (dict(installed=False), "no plan installed"),
                            (dict(installed=True, hits=0), "installed, zero hits"),
                            (dict(installed=True, regions=20), "region only")]:
        rows = attribute(trace, {"f": counter} if counter else {}, 5)
        assert rows[0]["reason"] == reason and rows[0]["gap_ms"] == 5


def test_audit_profiles_exceptions_and_generator_resumes():
    from tools.kernel_lab.coverage_audit import Codes, profile
    root = compile("""
def values(items):
    for x in items:
        yield x

def fail():
    raise ValueError

try:
    fail()
except ValueError:
    pass
assert sum(values([1, 2])) == 3
assert sum(values([1., 2.])) == 3.
""", "probe.py", "exec")
    trace = profile(Codes(root), lambda: exec(root, {}))
    assert list(trace["signatures"].values()) == [["list[int]", "list[float]"]]
    assert len(trace["nodes"]) == 3
    assert sys.monitoring.get_tool(4) is None


def test_audit_rejects_inconsistent_stdout():
    import os
    from tools.kernel_lab.coverage_audit import check_run
    with pytest.raises(ValueError, match="byte 1"):
        check_run([sys.executable, "-c", "print('abc')"], os.environ, 15, b"axc")


def test_audit_replays_decline_without_invoking_script_function():
    from tools.kernel_lab.coverage_audit import trace_decline
    from recompyler import _stencil_compile as compiler

    def generator(n):
        for i in range(n):
            yield i

    def supported(n):
        total = 0
        for i in range(n):
            total += i
        return total

    previous = sys.getprofile()
    sites = trace_decline(compiler, generator, 5)
    assert sites[0]["stage"] == "_prepare_stencil"
    assert sites[0]["compiler_line"] > 0
    assert trace_decline(compiler, supported, 5) == []
    assert sys.getprofile() is previous


def test_audit_reports_script_line_on_unsupported_operation():
    from tools.kernel_lab.coverage_audit import trace_decline
    from recompyler import _stencil_compile as compiler

    def unsupported(n):
        for i in range(n):
            print(i, file=None, flush=True)

    sites = trace_decline(compiler, unsupported, 5)
    assert any(s.get("script_line") == unsupported.__code__.co_firstlineno + 2
               and s.get("opcode") for s in sites)


def test_case_selection_rejects_missing_names_and_deduplicates():
    from tools.kernel_lab.coverage_audit import select_cases

    inputs = [("a", "first"), ("b", "second"), ("a", "first")]
    assert list(select_cases(inputs, [])) == inputs[:2]
    assert list(select_cases(inputs, ["b", "b"])) == [inputs[1]]
    with pytest.raises(ValueError, match="missing"):
        select_cases(inputs, ["a", "missing"])


def test_region_progress_is_separate_from_whole_call_coverage(capsys):
    from tools.kernel_lab.coverage_audit import attribute, opportunities, report

    def build(hits, elapsed):
        trace = dict(nodes=[dict(parent=-1, name="rows", calls=2, ns=50)], signatures={})
        rows = attribute(trace, {"rows": dict(installed=bool(hits), regions=hits)}, 10)
        return dict(rows=rows, coverage=0, process=[elapsed+1], job=[elapsed])

    records = dict(case=dict(stock_process=[11], builds=[build(0, 10), build(150, 5)]))
    row, = opportunities(records)
    assert row["previous_regions"] == 0 and row["regions"] == 150
    assert row["gap_removed_ms"] == 0
    report(records, 1)
    output = capsys.readouterr().out
    assert "0 -> 150" in output and "150 region hits" in output
    assert "job vs previous 2.000x" in output


def test_audit_ranks_only_unfused_remainder():
    from tools.kernel_lab.coverage_audit import attribute, opportunities

    trace = dict(nodes=[dict(parent=-1, name="producer", calls=100, ns=90),
                        dict(parent=-1, name="other", calls=1, ns=10)], signatures={})
    rows = attribute(trace, {"producer": dict(fused=99)}, 100)
    first, second = opportunities({"demo": dict(builds=[dict(rows=rows)])})
    assert first["name"] == "other"
    assert second["gap_ms"] == 90
    assert second["remaining_ms"] == pytest.approx(0.9)
    with pytest.raises(ValueError, match="more fused"):
        attribute(trace, {"producer": dict(fused=101)}, 100)


def test_indexed_variants_hold_input_and_result_fixed():
    from tools.kernel_lab.coverage_audit import indexed_variants

    results = {}
    for name, source in indexed_variants():
        _, family, form = name.split("_")
        output = []
        exec(source.replace("data * 600", "data * 2"), {"print": output.append})
        assert len(output) == 1
        results.setdefault(family, {})[form] = output[0]
    assert set(results) == {"sum", "distinct", "gather"}
    for cases in results.values():
        assert set(cases) == {"range", "tuple", "list", "comprehension"}
        assert len(set(cases.values())) == 1


def test_variant_summary_retains_misses_and_separates_fused_entries():
    from tools.kernel_lab.coverage_audit import variant_groups

    def sample(n):
        rows = [dict(hits=0, regions=n, fused=0), dict(hits=0, regions=0, fused=n*4)]
        return dict(stock_process=[30], stdout_sha256="ok",
                    builds=[dict(rows=[], process=[80]), dict(rows=rows, process=[10, 20])])
    groups = variant_groups(dict(variant_sum_list=sample(0), variant_sum_range=sample(5),
                                 variant_sum_tuple={"error": "bad output"}, other=sample(1)))
    assert set(groups) == {"sum"}
    assert set(groups["sum"]) == {"list", "range"}
    assert groups["sum"]["list"]["regions"] == 0
    assert groups["sum"]["range"] == dict(stdout="ok", hits=0, regions=5, fused=20, vs_stock=2)


def test_discovery_reasons_do_not_grant_native_credit():
    from tools.kernel_lab.coverage_audit import entry_stage, attribute
    discovery = dict(active=True, inventory={2, 3, 4, 5}, attempted={4, 5})
    keys = [entry_stage(k, discovery, k != 2, {5}) for k in range(1, 6)]
    assert keys == ["outside inventory", "filtered", "call not observed", "deferred", "probed"]
    assert entry_stage(1, dict(active=False), True, set()) == "session inactive"
    trace = dict(nodes=[dict(parent=-1, name="f", calls=1, ns=100)], signatures={})
    row, = attribute(trace, {"f": dict(entry=keys[1], candidate=False, available_regions=1)}, 9)
    assert row["remaining_ms"] == 9 and row["reason"] == "not probed"
    assert row["entry"] == "filtered" and row["available_regions"] == 1


def test_discovery_audits_unobserved_regions_without_running_code():
    from tools.kernel_lab.coverage_audit import Codes, entry_diagnostics
    codes = Codes(compile("""
def work(n, *, extra=0):
    raise_if_called()
    total = extra
    for i in range(n):
        total += i * i
    return total
""", "unseen.py", "exec"))
    discovery = dict(active=True, inventory=set(), attempted=set())
    data = {}
    entry_diagnostics(codes, discovery, set(), data)
    row, = data.values()
    assert row["entry"] == "outside inventory"
    assert row["available_regions"] == 1


def test_entry_matrix_checks_the_kernel_and_rejects_partial_results():
    from tools.kernel_lab.entry_coverage import entry_cases, entry_checks
    records = {}
    for name, _, counter in entry_cases():
        kernel = dict(name="C.score@3#2", hits=0, regions=0)
        kernel[counter] = 1
        records[name] = dict(stdout_sha256="same", builds=[dict(rows=[
            kernel, dict(name="outer@1#1", hits=1, regions=1)])])
    assert len(records) == 19 and all(r["passed"] for r in entry_checks(records).values())
    records["entry_range_plain"]["builds"][0]["rows"][0]["regions"] = 0
    assert not entry_checks(records)["entry_range_plain"]["passed"]
    records["entry_sequence_context"]["stdout_sha256"] = "different"
    assert not any(r["passed"] for r in entry_checks(records).values())


def test_offline_admission_removes_loop_requirement_without_installing():
    from tools.kernel_lab.coverage_audit import Codes
    from tools.kernel_lab.entry_coverage import probe_stencils
    root = compile("""
def add(n):
    return n + 1

def cold(n):
    return n - 1

calls = [add(1), add(2)]
""", "probe.py", "exec")
    namespace = {}
    codes = Codes(root)
    attempts = probe_stencils(codes, lambda: exec(root, namespace))
    assert attempts == {codes[id(namespace["add"].__code__)]: "plan"}
    assert namespace["calls"] == [2, 3]
    assert sys.monitoring.get_tool(4) is None
    with pytest.raises(RuntimeError):
        probe_stencils(codes, lambda: (_ for _ in ()).throw(RuntimeError()))
    assert sys.monitoring.get_tool(4) is None


def test_audit_explains_decline_inside_inlined_helper():
    from tools.kernel_lab.coverage_audit import trace_decline
    from recompyler import _stencil_compile as compiler

    ns = {}
    exec("""def helper(i):
    return str(i).capitalize()

def outer(n):
    for i in range(n):
        helper(i)
""", ns)
    sites = trace_decline(compiler, ns["outer"], 10)
    assert any(site.get("callee") == "helper" and site["script_line"] == 2 for site in sites)

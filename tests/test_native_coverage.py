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


def test_priorities_bound_cost_and_separate_unresolved_children():
    from tools.kernel_lab.coverage_audit import attribute
    from tools.kernel_lab.work_profile import priorities

    trace = dict(nodes=[dict(name="loop", parent=-1, calls=1, ns=2),
                        dict(name="method", parent=0, calls=80, ns=6),
                        dict(name="miss", parent=-1, calls=1, ns=2)], signatures={})
    rows = attribute(trace, {"loop": dict(installed=True, hits=1)}, 100)
    current = dict(rows=rows, job=[7, 9], compile_ms=[3, 5], process=[23, 27])
    record = dict(source_sha256="same", builds=[dict(rows=[]), current])
    result = priorities(dict(one=record, copy=record, error=dict(error="failed")))
    assert result["duplicates"] == ["copy"] and result["errors"] == ["error"]
    case, = result["programs"]
    assert case["execution_ms"] == 4 and case["outside_ms"] == 17
    assert case["setup_ms"] == 4
    assert [(s["name"], s["weight_ms"]) for s in result["sites"]] == [
        ("method", 3), ("miss", 1)]
    assert result["sites"][0]["lane"] == "under native caller"
    assert result["sites"][1]["lane"] == "exposed"
    assert sum(g["weight_ms"] for g in result["groups"]) == 4


def test_priorities_keep_covered_jobs_and_measure_concentration():
    from tools.kernel_lab.work_profile import priorities

    def case(ms):
        row = dict(name="fn", calls=10, remaining_ms=ms, reason="not probed", entry="filtered")
        return dict(builds=[dict(rows=[row], job=[10], process=[12])])

    report = priorities(dict(a=case(1), b=case(3), covered=case(0)))
    group, = report["groups"]
    assert group["sources"] == 2 and group["largest_share"] == 0.75
    assert group["constraint"] == "filtered" and group["weight_ms"] == 4
    assert len(report["programs"]) == 3 and report["programs"][0]["setup_ms"] is None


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


def test_recursive_leaf_hits_do_not_absorb_python_children():
    from tools.kernel_lab.coverage_audit import attribute

    trace = dict(nodes=[
        dict(parent=-1, name="walk", calls=1, ns=20),
        dict(parent=0, name="walk", calls=9, ns=40),
        dict(parent=1, name="child", calls=4, ns=40),
    ], signatures={})
    rows = attribute(trace, {"walk": dict(installed=True, hits=5, regions=5)}, 100)
    walk, child = sorted(rows, key=lambda r: r["name"], reverse=True)
    assert (walk["calls"], walk["hits"], walk["gap_ms"]) == (10, 5, 30)
    assert child["gap_ms"] == 40 and walk["reason"] == "partial hits and regions"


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
    # Losing whole-call entry while retaining the loop is still a regression.
    records["entry_range_plain"]["builds"][0]["rows"][0].update(hits=0, regions=1)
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


def test_decline_names_global_and_constructor_without_calling_them():
    from tools.kernel_lab.coverage_audit import trace_decline
    from recompyler import _stencil_compile as compiler

    ns = {"config": object()}
    exec("""
class State:
    def __init__(self, value):
        raise AssertionError("diagnostics must not instantiate classes")

def allocate(n):
    state = State(3)
    for i in range(n):
        state.step()

def global_read(n):
    for i in range(n):
        if config:
            return i
    return n
""", ns)
    assert any(s.get("operand") == "config" for s in trace_decline(compiler, ns["global_read"], 8))
    assert any(s.get("constructor") == "State" for s in trace_decline(compiler, ns["allocate"], 8))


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


def test_execution_summary_uses_hits_instead_of_rounded_scope():
    from tools.kernel_lab.coverage_audit import execution_summary

    def case(hits, regions, scope):
        return dict(builds=[dict(rows=[dict(hits=hits, regions=regions)], coverage=scope)])

    cases = dict(a=case(0, 0, 1e-16), b=case(1, 2, 0.), c=case(0, 3, 0.),
                 d=case(0, 0, 0.), e=dict(error="failed"))
    assert execution_summary(cases) == dict(whole=1, region_only=1, no_hits=2, errors=1)


def test_setup_time_distinguishes_no_session_from_missing_counter():
    from tools.kernel_lab.coverage_audit import setup_time

    assert setup_time(b"[recompyler] job=1 array_loops=0 wall_ms=0.1") == 0.
    assert setup_time(b"[recompyler] job=1 native_hits=0 compile_ms=2.5 wall_ms=3") == 2.5
    with pytest.raises(ValueError):
        setup_time(b"[recompyler] job=1 native_hits=1 wall_ms=3")


def test_session_comparisons_distinguish_startup_and_job_cost():
    from tools.kernel_lab.coverage_audit import session_comparisons

    def record(times):
        n = len(times)
        return dict(builds=[dict(rows=[dict(hits=0, regions=7)], plain_job=[10]*n, job=times,
                                 plain_process=[50]*n, process=[48]*n, compile_ms=[2]*n)])

    rows = session_comparisons(dict(slow=record([12, 9, 13, 11]), fast=record([7]*4),
                                    short=record([25]), failed={"error": "mismatch"}))
    assert [r["case"] for r in rows] == ["short", "slow", "fast"]
    assert [r["job"]["slowdown"] for r in rows] == [False, True, False]
    assert rows[1]["job"]["delta_ms"] == 1.5 and rows[1]["job"]["losses"] == 3
    assert rows[1]["regions"] == 7 and not rows[1]["process"]["slowdown"]
    assert rows[1]["compile_ms"] == 2 and rows[1]["residual_ms"] == -0.5


def test_consumer_work_must_belong_to_the_right_function():
    from tools.kernel_lab.coverage_audit import consumer_checks

    call = dict(name="maximize@39#6", hits=1, regions=0, slice_views=1, stream_steps=99999)
    loop = dict(name="count@2#1", hits=1, regions=0, slice_views=30720, stream_steps=476160)
    samples = dict(name="MonteCarlo@200#25", hits=1, regions=0, stream_steps=120000)
    transfers = dict(name="Plan.execute@505#75", hits=700, regions=0, stream_steps=60800)
    walk = dict(name="schedule@361#51", hits=1, regions=0, stream_steps=106604)
    records = {name: {"builds": [{"rows": [row]}]}
               for name, row in (("float", call), ("bpe_pairs", loop),
                                 ("scimark_mc", samples), ("deltablue", transfers),
                                 ("richards", walk))}
    checks = consumer_checks(records)
    assert checks.keys() == records.keys() and all(c["passed"] for c in checks.values())
    walk["regions"] += 1
    samples["stream_steps"] -= 1
    transfers["name"] = "Other.execute@505#75"
    call["name"] = "Point.maximize@31#5"
    loop["stream_steps"] -= 1
    checks = consumer_checks(records)
    assert not any(c["passed"] for c in checks.values())


def test_generator_pair_requires_all_activations_including_exhaustion():
    from tools.kernel_lab.coverage_audit import consumer_checks

    producer = dict(name="permutations@9#1", hits=40321, regions=0, projections=40320,
                    native_yields=40320, native_resumes=40320)
    consumer = dict(name="n_queens@40#2", hits=93, regions=0, stream_steps=40320,
                    native_yields=92, native_resumes=92)
    rows = [producer, consumer]
    case = {"nqueens": {"builds": [{"rows": rows}]}}
    assert consumer_checks(case)["nqueens"]["passed"]
    for row in rows:
        for field in row.keys() - {"name"}:
            row[field] += 1 if field == "regions" else -1
            assert not consumer_checks(case)["nqueens"]["passed"]
            row[field] += -1 if field == "regions" else 1
    rows.pop()
    assert not consumer_checks(case)["nqueens"]["passed"]


def test_stock_parity_keeps_native_work_and_hashes_per_case():
    from tools.kernel_lab.coverage_audit import parity_checks
    identity = dict(source_sha256="abc", stdout_sha256="def")
    work = dict(hits=7, regions=2, stream_steps=12)
    old = dict(**identity, native={"f": work})
    row = dict(name="f", **work)
    native = dict(process=[10, 9, 11, 10], rows=[row])
    new = dict(**identity, stock_process=[10, 10, 10, 10], builds=[native])

    def check():
        return parity_checks({"case": new}, {"case": old})["case"]

    assert check()["failures"] == [] and check()["wins"] == 1
    assert not parity_checks({"case": new}, {"case": new})["case"]["failures"]
    native["process"][0] = 10.001
    assert check()["failures"] == ["slower than stock CPython"]
    native["process"][0] = 10
    native["rows"].append(dict(name="g", **work))
    for key in work:
        row[key] -= 1
        assert check()["failures"][0].startswith("f " + key)
        row[key] += 1
    for key in identity:
        new[key] = "other"
        assert check()["failures"] == [key + " changed"]
        new[key] = identity[key]
    native["rows"].clear()
    assert "no native execution" in check()["failures"]
    assert parity_checks({}, {"case": old})["case"]["failures"]
    assert parity_checks({"case": new}, {})["case"]["failures"]


def test_older_session_owners_remain_visible_to_comparisons():
    from types import SimpleNamespace
    from tools.kernel_lab.bench_native_coverage import _active_entries

    profile, missed, owner = object(), object(), object()
    previous = SimpleNamespace(
        profiles={(1, "shape", 0): profile, (2, "shape", 0): missed},
        trials={profile: SimpleNamespace(owner=owner), missed: None},
        region_trials={profile},
    )
    assert list(_active_entries(previous)) == [(1, owner, True)]


def test_parity_credits_only_complete_region_replacement():
    from tools.kernel_lab.coverage_audit import parity_checks
    hashes = dict(source_sha256="abc", stdout_sha256="def")
    old = dict(**hashes, native={"f": dict(hits=0, regions=17, stream_steps=32)})
    row = dict(name="f", hits=3, calls=3, regions=0, stream_steps=34)
    case = dict(**hashes, stock_process=[10], builds=[dict(rows=[row], process=[7])])

    def failures():
        return parity_checks({"demo": case}, {"demo": old})["demo"]["failures"]

    assert not failures()
    for change in (dict(hits=2), dict(calls=None), dict(regions=1), dict(stream_steps=31)):
        before = row.copy()
        row.update(change)
        assert failures()
        row.update(before)


def test_require_whole_rejects_unchanged_regions_even_with_new_native_helpers():
    from tools.kernel_lab.coverage_audit import parity_checks

    hashes = dict(source_sha256="src", stdout_sha256="out")
    region = dict(hits=0, regions=4, stream_steps=100)
    old = {"case": dict(**hashes, native={"target": region})}
    row = dict(name="target", calls=5, **region)
    helper = dict(name="helper", calls=5, hits=5, regions=0)
    case = {"case": dict(**hashes, stock_process=[2], builds=[dict(rows=[row, helper], process=[1])])}
    assert not parity_checks(case, old)["case"]["failures"]
    assert parity_checks(case, old, require_whole=True)["case"]["failures"]
    row.update(hits=5, regions=0)
    assert not parity_checks(case, old, require_whole=True)["case"]["failures"]


def test_dynamic_instruction_events_cover_nested_and_skipped_paths():
    import sys
    import pytest
    from tools.kernel_lab.coverage_audit import Codes
    from tools.kernel_lab.work_profile import bytecodes

    if not hasattr(sys, "monitoring") or not hasattr(sys.monitoring, "clear_tool_id"):
        pytest.skip("requires the 3.14 monitoring API")
    code = compile("""def twice(n):
    result = 1
    for i in range(n):
        result *= 2
    return result
def unused():
    return 0
twice(43)
""", "probe.py", "exec")
    rows = bytecodes(Codes(code), lambda: exec(code, {}))
    assert len(rows) == 2
    row = next(value for name, value in rows.items() if name.startswith("twice@"))
    assert row["opcodes"]["BINARY_OP"] == 43
    assert row["lines"]["4"] >= 43
    assert row["events"] == sum(row["opcodes"].values()) == sum(row["lines"].values())
    with pytest.raises(ZeroDivisionError):
        bytecodes(Codes(code), lambda: 1 / 0)
    assert sys.monitoring.get_tool(4) is None


def test_work_profile_distinguishes_native_time_from_instruction_volume():
    from tools.kernel_lab.work_profile import summarize, ranked_work

    def record(ms, events):
        build = dict(job=[ms], plain_job=[5], process=[ms+31], compile_ms=[1])
        sampled = dict(samples=4, locations=[
            dict(function="f", line=3, external_callee=False, samples=1),
            dict(function="f", line=4, external_callee=False, samples=2),
            dict(function="f", line=4, external_callee=True, samples=1)])
        return dict(work_profile=summarize(build, {"f": dict(events=events)}, sampled))

    result = ranked_work({"error": {"error": "failed"}, "cheap": record(1, 999),
                          "costly": record(7, 30)})
    assert [r["case"] for r in result] == ["costly", "cheap"]
    assert result[0]["saved_ms"] == -2 and result[0]["process_overhead_ms"] == 31
    assert result[0]["hottest"]["share"] == 0.75
    assert result[1]["baseline_instructions"] == 999


def test_result_volume_uses_only_exact_containers_and_tracks_caller():
    import sys
    import pytest
    from tools.kernel_lab.coverage_audit import Codes
    from tools.kernel_lab.work_profile import bytecodes

    if not hasattr(sys, "monitoring") or not hasattr(sys.monitoring, "clear_tool_id"):
        pytest.skip("requires the 3.14 monitoring API")
    root = compile("""class Custom(list):
    def __len__(self):
        raise AssertionError
def build(value):
    return value
def consume():
    for i in range(4):
        build([1, 2, 3])
    build(Custom())
consume()
""", "volume.py", "exec")
    rows = bytecodes(Codes(root), lambda: exec(root, {}))
    row = next(value for name, value in rows.items() if name.startswith("build@"))
    site, = row["returns"]
    assert site["kind"] == "list" and site["calls"] == 4 and site["elements"] == 12
    assert site["caller"].startswith("consume@")

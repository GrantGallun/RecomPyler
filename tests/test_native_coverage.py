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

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

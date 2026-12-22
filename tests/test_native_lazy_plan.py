"""Finish the scalar fallback only after all guarded variants decline."""
import ast
from pathlib import Path
import runpy

import pytest

from recompyler import _native_mapping_views as views


MAPPING = """def score(data):
    return sum(data[k] for k in data)
data = {i:i*i for i in range(19)}
print(score(data))
"""
STREAM = """import sys
def emit(n):
    for i in range(n):
        yield i*i+1
print(sum(emit(int(sys.argv[1]))))
"""


@pytest.mark.parametrize("source", [MAPPING, STREAM])
@pytest.mark.parametrize("outcome", ["hit", "miss", "raise", "both_raise"])
def test_deferred_scalar(monkeypatch, source, outcome):
    retry = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["_retry_reduction"]
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    fixed, copied, attempts = [], [], []
    fix = ast.fix_missing_locations
    clone = views.clone
    def track(node):
        fixed.append(node)
        return fix(node)
    def copy(node, **kw):
        copied.append(node)
        return clone(node, **kw)
    def lower(candidate):
        assert candidate is fixed[-1]
        compile(candidate, "variant", "exec")
        attempts.append(candidate)
        if len(attempts) == 1:
            # Simulate a planner mutating its private copy before declining.
            candidate.body.clear()
            if outcome in ("raise", "both_raise"):
                raise ValueError("preferred")
            return b"preferred" if outcome == "hit" else None
        assert candidate.body
        if outcome == "both_raise":
            raise ValueError("scalar")
        return b"scalar"
    monkeypatch.setattr(ast, "fix_missing_locations", track)
    monkeypatch.setattr(views, "clone", copy)
    monkeypatch.setitem(retry.__globals__, "_plan_tree", lower)
    if outcome == "both_raise":
        with pytest.raises(ValueError, match="scalar"):
            retry(tree, mapping=source == MAPPING)
    else:
        result = retry(tree, mapping=source == MAPPING)
        assert result == (b"preferred" if outcome == "hit" else b"scalar")
    assert fixed == attempts
    assert len(attempts) == (1 if outcome == "hit" else 2)
    assert copied == ([tree] * len(attempts) if source == MAPPING else [])
    assert ast.dump(tree, include_attributes=True) == before

"""A successful original-scope compile belongs to one planning attempt."""
import ast
from pathlib import Path
import runpy

import pytest


LOCAL = """def get(n):
    data = {i:i+1 for i in range(n)}
    return sum(data[k] for k in data)
print(get(53))
"""
WRAPPED = """def get(data):
    return sum(data[k] for k in data)
data = {i:i+1 for i in range(17)}
print(get(data))
"""
GLOBAL = """def get():
    return sum(data[k] for k in data)
data = {i:i+1 for i in range(17)}
print(get())
"""


@pytest.fixture
def planner():
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/_native_run.py'))['plan'].__globals__


@pytest.mark.parametrize("source,wrapper", [(LOCAL, False), (WRAPPED, True), (GLOBAL, False)])
def test_original_validated_once_per_attempt(planner, monkeypatch, source, wrapper):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    seen = []
    def trace(candidate, *args, **kwargs):
        code = compile(candidate, *args, **kwargs)
        if candidate is tree:
            seen.append("original")
        elif candidate.body[:len(tree.body)] == tree.body:
            seen.append("wrapper")
        else:
            seen.append("generated")
        return code
    monkeypatch.setitem(planner, "compile", trace)
    for _ in range(2):
        seen.clear()
        assert planner["_plan_program"](tree)
        assert [s for s in seen if s != "generated"] == ["wrapper" if wrapper else "original"]
        assert "generated" in seen
        assert ast.dump(tree, include_attributes=True) == before
    args = tree.body[0].args.args
    args.extend([ast.arg(arg="taken", lineno=1, col_offset=1) for _ in range(2)])
    ast.fix_missing_locations(tree)
    with pytest.raises(SyntaxError, match="duplicate argument"):
        planner["_plan_program"](tree)


@pytest.mark.parametrize("raises", [True, False])
def test_decline_before_check_keeps_scope_errors(planner, monkeypatch, raises):
    tree = ast.parse(LOCAL)
    def check(candidate, *args, **kwargs):
        assert candidate is tree
        raise SyntaxError("original scope")
    def decline(candidate, *args, **kwargs):
        assert candidate is tree
        if raises:
            raise ValueError("entry declined")
    monkeypatch.setitem(planner, "_plan_tree", decline)
    monkeypatch.setitem(planner, "compile", check)
    with pytest.raises(SyntaxError, match="original scope"):
        planner["_plan_program"](tree)


@pytest.mark.parametrize("source", [LOCAL, WRAPPED])
def test_failed_compile_cannot_authorize_a_retry(planner, monkeypatch, source):
    tree = ast.parse(source)
    seen = []
    def fail(candidate, *args, **kwargs):
        seen.append(candidate)
        if len(seen) == 1:
            raise ValueError("declined")
        assert candidate is tree
        raise SyntaxError("original validation")
    monkeypatch.setitem(planner, "compile", fail)
    with pytest.raises(SyntaxError, match="original validation"):
        planner["_plan_program"](tree)
    assert len(seen) == 2


def test_validation_callback_unchanged(planner, monkeypatch):
    def validate():
        raise SyntaxError("source callback")
    monkeypatch.setitem(planner, "compile", lambda *a, **kw: pytest.fail("unexpected compilation"))
    with pytest.raises(SyntaxError, match="source callback"):
        planner["_plan_program"](ast.parse(LOCAL + "print(1//0)"), validation=validate)

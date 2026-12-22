"""Source rewrites operate on validated node identities and preserve caller trees."""
import ast
from pathlib import Path
import runpy

import pytest

from recompyler._native_cleanup import normalize as flatten
from recompyler._native_driver import driver
from recompyler._native_generators import normalize as materialize
from recompyler._native_methods import normalize as methods
from recompyler._native_tree import clone, walk


planner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))


def test_copy_substitutes_only_selected_nodes_and_detaches_reused_children():
    tree = ast.parse("try:\n    a = x + x\nfinally:\n    pass\nb = x")
    before = ast.dump(tree, include_attributes=True)
    suite, other = tree.body
    target = suite.body[0].value.left
    # Reuse an original node in the replacement. The result must share
    # its own copy of the child, with no reference back to the input.
    value = ast.copy_location(ast.UnaryOp(op=ast.USub(), operand=other.value), target)
    result = clone(tree, replacements={suite: suite.body, target: value})
    expr = result.body[0].value
    assert expr.left.operand is result.body[1].value
    assert expr.left.col_offset == target.col_offset
    assert expr.right.id == "x"
    assert set(walk(result)).isdisjoint(walk(tree))
    assert set(walk(result)).isdisjoint(walk(value))
    expr.left.operand.id = "different"
    assert ast.dump(tree, include_attributes=True) == before
    assert value.operand.id == "x"


def test_nested_cleanup_and_materialization_share_no_input_nodes():
    source = """\
def f(n):
    try:
        try:
            'never a docstring'
            a = list(x + 1 for x in range(n))
            b = tuple(x * x for x in range(n))
        finally:
            pass
    finally:
        ...
    return a, b
"""
    tree = ast.parse(source)
    cleaned = flatten(tree)
    candidate = materialize(cleaned)
    assert set(walk(cleaned)).isdisjoint(walk(tree))
    assert set(walk(candidate)).isdisjoint(walk(cleaned))
    assert sum(isinstance(n, ast.ListComp) for n in walk(candidate)) == 2
    for module in tree, cleaned, candidate:
        ns = {}
        exec(compile(module, "<source>", "exec"), ns)
        assert ns["f"].__doc__ is None
        assert ns["f"](3) == ([1, 2, 3], (0, 1, 4))


def test_unconsumed_generator_ends_analysis_before_binding_inputs():
    source = "a = list(i for i in range(int(sys.argv[1])))\nb = sum(i for i in range(7))"
    def unexpected(*args):
        pytest.fail("partially consumed program should decline before input discovery")

    assert materialize(ast.parse(source), input_fn=unexpected) is None


def test_nested_keyword_rewrites_and_input_order():
    tree = ast.parse("""\
def f(x, y): return 10*x + y
v = f(x=f(x=int(sys.argv[3]), y=int(sys.argv[1])), y=int(sys.argv[2]))
print(f(v, y=int(sys.argv[3])))
""")
    before = ast.dump(tree, include_attributes=True)
    name, params, wrapper = driver(tree.body[1:], {"f"}, True, planner["_input"], definitions=tree.body[:1])
    assert [index for _, index, _ in params] == [3, 1, 2]
    assert not any(isinstance(n, ast.keyword) for n in walk(wrapper))
    namespace = {}
    exec(compile(ast.Module(body=[tree.body[0], wrapper], type_ignores=[]), "<driver>", "exec"), namespace)
    assert namespace[name](3, 1, 2) == 3123
    assert ast.dump(tree, include_attributes=True) == before


@pytest.mark.parametrize("arg, ok", [("op(2)", True), ("op", False), ("op(y=2)", False), ("C().f", False)])
def test_method_walk_checks_surviving_nested_references(arg, ok):
    tree = ast.parse(f"class C:\n    def f(self, x): return x+1\nop = C().f\nprint(op(x={arg}))")
    result = methods(tree)
    assert (result is not None) == ok
    if ok:
        assert not any(isinstance(n, ast.Name) and n.id in {"C", "op"} for n in walk(result))

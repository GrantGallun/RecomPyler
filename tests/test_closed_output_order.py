"""Cold planner dispatch without a launcher or backend."""
import ast
from pathlib import Path
import runpy

import pytest


@pytest.fixture
def planner():
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/_native_run.py'))['plan'].__globals__


@pytest.mark.parametrize('source', [
    "data = {2: 3}\nfor key in data:\n    print(data[key])",
    "try:\n    print('one')\n    raise ValueError('e')\nexcept ValueError:\n    print('two')",
    "def show(values):\n    print(values)\nvalues = {1: 2}\nshow(values)",
    "if __name__ == '__main__':\n    a = {3: 7}\n    print(a)\n    print(a[3])",
])
def test_nested_output_skips_scalar_rewrites(planner, monkeypatch, source):
    expected = planner['_closed_script'](ast.parse(source))
    assert expected
    monkeypatch.setitem(planner, '_plan_reductions', lambda *a, **k: pytest.fail('scalar attempt'))
    assert planner['plan'](source) == expected


@pytest.mark.parametrize('source', [
    "a = {1: 2}\nprint(a[1])",
    "if __name__ == '__main__':\n    a = {1: 2}\n    print(a[1])",
    "def show(x):\n    return print\na = {1: 2}\nprint(a)",
    "import sys\nif sys.argv:\n    print({1: 2})",
    "def show(n):\n    return (lambda x: print(x))(n)\nshow({1: 2})",
])
def test_existing_scalar_precedence(planner, monkeypatch, source):
    monkeypatch.setitem(planner, '_closed_script', lambda *a, **k: pytest.fail('early closed attempt'))
    marker = object()
    monkeypatch.setitem(planner, '_plan_reductions', lambda *a, **k: marker)
    assert planner['plan'](source) is marker


def test_decline_reuses_original_tree_and_validation(planner, monkeypatch):
    tree = ast.parse("a = {1: 4}\nfor i in a:\n    print(i, end='!')")
    facts = planner['_PlanFacts'](tree)
    original = ast.dump(tree, include_attributes=True)
    attempts = []
    lower = planner['_closed_script']
    marker = object()

    def capture(node):
        attempts.append('closed')
        assert node is tree
        return lower(node)

    def retry(node, seen, *, validation):
        attempts.append('scalar')
        assert seen is facts and node is tree and validation is marker
        assert ast.dump(node, include_attributes=True) == original
        raise ValueError('unsupported output')

    monkeypatch.setitem(planner, '_closed_script', capture)
    monkeypatch.setitem(planner, '_plan_reductions', retry)
    with pytest.raises(ValueError, match='unsupported output'):
        planner['_plan_program'](tree, facts, validation=marker)
    assert attempts == ['closed', 'scalar']

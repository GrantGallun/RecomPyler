"""Private procedure calls and loops keep their position across declarations."""
import ast
from pathlib import Path
import runpy

import pytest

from recompyler._native_order import normalize


planner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
RECORD = """\
class Tally:
    def __init__(self, n):
        self.n = n
    def increase(self, step):
        self.n += step
        return self.n
"""


def reorder(tree):
    return normalize(tree, record_layout=planner["_record_layout"])


@pytest.mark.parametrize("source", [
    "xs = [2, 1]\na = xs\na.reverse()\na.append(xs.pop(0))\na.pop()\n"
    "def result(): return xs[0] + xs[-1]\nprint(result())",
    "def build(): return [2, 6]\nxs = build()\nxs.clear()\nxs.append(12)\n"
    "def result(): return xs[0]\nprint(result())",
    "xs = [2, 1]\ndef push(i): xs.append(i); return len(xs)\n"
    "def relay(j): return push(i=j)\nrelay(j=3)\ndef result(): return sum(xs)\nprint(result())",
    "xs = [2, 1]\ndef result(): return len(xs) + bias\nif __name__ == '__main__':\n"
    " xs.append(4)\n bias = 3\n print(result())",
    RECORD + "def make(n): return Tally(n)\nm = make(3)\na = m\na.increase(2)\n"
    "def result(): return m.n\nprint(result())",
    "xs = [1]\ndef push(v): xs.append(v)\nfor j in range(5): push(j)\n"
    "def result(): return sum(xs)\nprint(result())",
    "xs = {}\nfor j in range(5): xs[j] = j\n"
    "def result(): return xs[3]\nprint(result())",
    "xs = set()\nfor j in range(5): xs.add(j)\n"
    "def result(): return len(xs)\nprint(result())",
    "xs = {1: 2}\nxs[1] += 3\ndef result(): return xs[1]\nprint(result())",
])
def test_procedure_order_and_live_owners(source, capsys):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    candidate = reorder(tree)
    assert candidate and planner["plan"](source)
    assert ast.dump(tree, include_attributes=True) == before
    exec(compile(tree, "<original>", "exec"), {"__name__": "__main__"})
    expected = capsys.readouterr()
    exec(compile(candidate, "<candidate>", "exec"), {"__name__": "__main__"})
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("setup", [
    "xs = [1]\nxs.append(late())",
    "xs = [1]\ndef push(): xs.append(late())\ndef relay(): push()\nrelay()",
    "def push(): xs.append(3)\npush()\nxs = [2]",
    "xs = [1]\ndef push(): xs.append(3)\ndef relay(xs): push()\nrelay([2])",
    "xs = [1]\ndef push(v): xs.append(v)\npush(*xs)",
    "xs = [1]\nxs.append(*xs)",
    "xs = [1]\nxs.append(**{})",
    "xs = [1]\nxs.sort()",
    "xs = [1]\nprint(*xs)",
    "xs = [1]\nprint(xs, end='')",
    "xs = [1]\nprint(print(xs))",
    "xs = [1]\nprint(late())",
    "import sys\nxs = sys.argv\nxs.append('bad')",
    "xs = {1, 2}\nxs[1] = 4",
    "xs = {**{1: 2}}",
    "xs = {*[1, 2]}",
    RECORD + "xs = [1]\nxs.increase(2)",
    RECORD + "x = Tally(2)\nx.append(1)",
    RECORD + "x = Tally(2)\nx.n()",
    "xs = [1]\nfor i in range(i): xs.append(i)",
    "xs = [1]\nfor xs in range(2): xs.append(xs)",
    "xs = [1]\nfor i in range(0): xs.append(i)\ndef bad(): return i",
    "xs = [1]\nfor i in range(0): xs.append(i)\nxs.append(i)",
    "xs = [1]\nfor i in range(2): xs = [i]",
    "xs = [1]\nfor i in range(2): xs.append(late())",
    "xs = [1]\nfor i in range(2): print(i)",
])
def test_decline_unproven_effect_or_binding(setup):
    assert reorder(ast.parse(setup + "\ndef late(): return 3\nprint(late())")) is None


def test_output_observes_live_map_before_and_after_setup(capsys):
    tree = ast.parse("xs = {}\na = xs\nprint(len(xs))\nfor j in range(5): a[j] = j\n"
                     "def result(): return xs[3]\nprint(result(), len(xs))")
    candidate = reorder(tree)
    assert candidate
    for module in tree, candidate:
        exec(compile(module, "<setup>", "exec"), {})
        assert capsys.readouterr().out == "0\n3 5\n"


def test_discarded_helper_failure_preserves_prior_mutations():
    tree = ast.parse("xs = [2]\ndef visit(v): xs.append(v); return 3 // v\n"
                     "for i in range(2, -2, -1): visit(i)\n"
                     "def result(): return len(xs)\nprint(result())")
    candidate = reorder(tree)
    assert candidate
    for module in tree, candidate:
        namespace = {}
        with pytest.raises(ZeroDivisionError):
            exec(compile(module, "<setup>", "exec"), namespace)
        assert namespace["xs"] == [2, 2, 1, 0]

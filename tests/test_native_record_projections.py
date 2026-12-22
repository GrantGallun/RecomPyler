"""A record may disappear only when every use resolves to its stored field."""
import ast
from pathlib import Path
import runpy

import pytest

from recompyler._native_references import normalize


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


def declined(source):
    # Check the projection proof directly, before normal driver rejection.
    api = plan.__globals__
    assert normalize(ast.parse(source), literal=api["_literal_number"], record_layout=api["_record_layout"]) is None
    try:
        return plan(source) is None
    except ValueError as exc:
        return str(exc) in ("observable driver statement", "shadowed module binding")


BASE = """class Box:
    def __init__(self, v):
        self.value = v

class Compact:
    __slots__ = ('value',)
    def __init__(self, value):
        self.value = value

mark = object()
pool = (None, mark, False, [], {}, 0)
rows = [(Compact if j & 1 else Box)(pool[j % 6]) for j in range(30)] * 5
copies = [Box(x) for x in rows[2:14]] * 2
cells = [(b.value,) if j & 2 else [b.value] for j, b in enumerate(rows[:12])] * 7
types = [type('Alias' + str(i), (Box,), {}) for i in range(6)]
derived = [cls(pool[i]) for i, cls in enumerate(types)] * 4
indices = [1, -1, 3, -4] * 3
table = dict.fromkeys(range(16), mark)
"""
DRIVER = """
def collect(data):
    return [entry.value for entry in data]
chosen = collect(rows)
print((len(chosen), chosen[1] is mark, chosen[-1] is False))
"""


@pytest.mark.parametrize("arg, element", [
    ("rows", "entry.value"), ("copies", "entry.value.value"), ("cells", "entry[0]"),
    ("derived", "entry.value"),
])
def test_private_record_projection(arg, element):
    source = BASE + DRIVER.replace("collect(rows)", f"collect({arg})").replace("entry.value", element)
    assert plan(source)
    api = plan.__globals__
    tree = normalize(ast.parse(source), literal=api["_literal_number"], record_layout=api["_record_layout"])
    returned = tree.body[0].body[0].value
    assert isinstance(returned, ast.Name) and returned.id == "data"


def test_forwarding_requires_unfiltered_private_leaves():
    api = plan.__globals__
    filtered = BASE + DRIVER.replace("in data]", "in data if entry.value is not None]")
    tree = normalize(ast.parse(filtered), literal=api["_literal_number"], record_layout=api["_record_layout"])
    assert isinstance(tree.body[0].body[0].value, ast.ListComp)
    assert plan(filtered)
    for escape in ("chosen", "chosen is rows", "chosen[0]", "chosen[0] is rows[0]"):
        assert declined((BASE + DRIVER).split("print(")[0] + f"print({escape})")


def test_private_record_indexing():
    source = BASE + DRIVER.replace("collect(data)", "collect(data, indices)").replace(
        "collect(rows)", "collect(rows, indices)").replace("entry.value for entry in data",
                                                          "data[i].value for i in indices")
    assert plan(source)
    api = plan.__globals__
    tree = normalize(ast.parse(source), literal=api["_literal_number"], record_layout=api["_record_layout"])
    assert isinstance(tree.body[0].body[0].value, ast.ListComp)
    assert declined(source.replace("data[i].value", "data[i]"))


def test_private_uniform_table_requires_covered_keys():
    source = BASE + DRIVER.replace("collect(data)", "collect(data, ids)").replace(
        "collect(rows)", "collect(table, [1, 9, 14])").replace("entry.value for entry in data", "data[k] for k in ids")
    assert plan(source)
    for keys in ("[-1, 1]", "[0, 16]", "[1, mark]", "[missing()]"):
        assert declined(source.replace("[1, 9, 14]", keys))


@pytest.mark.parametrize("before,after", [
    ("self.value = v\n", "self.value = self\n"),
    ("self.value = v\n", "self.value = v\n        print(v)\n"),
    ("class Box:", "class Box(metaclass=Meta):"),
    ("class Box:", "class Box:\n    def __init_subclass__(cls): print(cls)"),
    ("class Box:", "@patch\nclass Box:"),
    ("__slots__ = ('value',)", "__slots__ = ('other',)"),
    ("__slots__ = ('value',)", "__slots__ = ('value',)\n    def __getattribute__(self, key): return None"),
    ("(Box,), {}", "(Box,), {'__init__': print}"),
    ("'Alias' + str(i)", "'bad\\x00' + str(i)"),
    ("range(6)]", "range(7)]"),
    ("j % 6", "j % 7"),
    ("j % 6", "j % 0"),
    ("rows[:12]", "rows[::0]"),
    ("b.value,", "b.missing,"),
    ("Compact if j & 1", "Compact if hidden()"),
    ("Compact if j & 1", "Compact if j & unknown"),
    ("for j in range(30)", "for Box in range(30)"),
    ("for entry in data", "for entry in data if entry is not None"),
    ("entry.value for", "entry for"),
    ("entry.value for", "entry.missing for"),
    ("entry.value for", "entry.value.value for"),
    ("entry.value for", "entry.value() for"),
])
def test_decline_unproven_setup_or_observer(before, after):
    src = BASE + DRIVER
    assert before in src
    assert declined(src.replace(before, after))


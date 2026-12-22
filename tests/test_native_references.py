"""Closed reference flows must never expose their internal representation."""
import ast
from pathlib import Path
import runpy

import pytest


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
SOURCE = """sentinel = object()
alias = sentinel
unrelated = []
items = [None, False, 0, {}, alias, sentinel, unrelated] * 13
flags = (0, 1, False, None, alias, unrelated, sentinel) * 15
def count(xs, ys):
    total = 0
    for x, y in zip(xs, ys):
        total += x is not y
    return total
answers = []
for j in range(4):
    measured = count(items, flags)
    answers.append(measured)
print(answers)
"""


def test_private_identity_plan():
    assert plan(SOURCE)


@pytest.mark.parametrize("before, after", [
    ("alias = sentinel", "alias = missing"),
    ("alias = sentinel", "alias = object(1)"),
    ("unrelated = []", "unrelated = []\nunused = [1 // 0]"),
    ("unrelated = []", "unrelated = []\nunused = {[]: 1}"),
    ("unrelated = []", "unrelated = []\nunused = [None] * 2**61"),
    ("sentinel = object()", "object = []\nsentinel = object()"),
    ("total += x is not y", "total += x == y"),
    ("total += x is not y", "total += x"),
    ("total += x is not y", "total += bool(y)"),
    ("total += x is not y", "total += x is not y\n        xs.append(y)"),
    ("total += x is not y", "total += x is not y\n        total += y"),
    ("{}, alias", "'large text', alias"),
    ("range(4)", "range(0)"),
    ("answers.append(measured)", "answers.append(items[0])"),
    ("count(items, flags)", "count(items, items[:])"),
    ("count(xs, ys)", "count(xs, ys=object())"),
])
def test_decline_observable_reference_flows(before, after):
    source = SOURCE.replace(before, after)
    if before == "{}, alias":
        source = source.replace("False, None, alias", "False, 'large text', alias")
    assert plan(source) is None


def test_identity_proof_preserves_parser_tree_and_call_count():
    from recompyler._native_references import normalize
    tree = ast.parse(SOURCE)
    before = ast.dump(tree, include_attributes=True)
    result = normalize(tree, literal=plan.__globals__["_literal_number"])
    assert result and ast.dump(tree, include_attributes=True) == before
    calls = [n for n in ast.walk(result) if isinstance(n, ast.Call) and
             isinstance(n.func, ast.Name) and n.func.id == "count"]
    assert len(calls) == 1 and calls[0] is result.body[-3].value
    assert isinstance(result.body[-2], ast.For)
    assert not any(isinstance(n, (ast.Is, ast.IsNot)) for n in ast.walk(result))


GUARDED = """unused = {}
xs = [False, None, unused, None] * 7
weights = 5 * (-5, unused, 256, unused)
def tally(items, values):
    acc = 0
    for item, weight in zip(items, values):
        if None is item:
            acc += 1
        else:
            acc += weight
    return acc
print(tally(xs, weights))
"""


def test_guard_proves_integer_operands_on_only_the_taken_lanes():
    assert plan(GUARDED)
    assert plan(GUARDED.replace("256, unused", "unused, 256")) is None
    assert plan(GUARDED.replace("-5, unused", "False, unused")) is None
    assert plan(GUARDED.replace("256, unused", "256")) is None


def test_reference_driver_supports_direct_calls_and_keyword_binding():
    simple = SOURCE.split("answers =")[0] + "print(count(ys=flags, xs=items))"
    # Reversed keyword order stays in Python to preserve argument evaluation.
    assert plan(simple) is None
    assert plan(simple.replace("ys=flags, xs=items", "xs=items, ys=flags"))
    assert plan(SOURCE.replace("measured = count(items, flags)\n    answers.append(measured)",
                               "answers.append(count(items, flags))"))


@pytest.mark.parametrize("extra", [
    "items = [sentinel]", "zip = sentinel", "bad = [] * -100", "lost = dict(x=1)",
    "lost = [object(3)]", "a = {'a': sentinel, 'a': alias}", "unsafe = missing()",
])
def test_skipped_setup_still_requires_proof(extra):
    assert plan(SOURCE.replace("def count", extra + "\ndef count")) is None


FILTER = """token = 100000
alias = token
data = [None, {}, 0.5, alias, True, 1] * 11
def collect(xs):
    return [x for x in xs if x is not None]
out = collect(data)
print((len(out), out[8] is token, out[-4] is alias))
"""


def lower(source):
    from recompyler._native_references import normalize
    return normalize(ast.parse(source), literal=plan.__globals__["_literal_number"])


@pytest.mark.parametrize("token", ["100000", "-6", "0.5", "-0.0", "1.0", "257", "9223372036854775810"])
def test_numeric_identity_preserves_aliases_without_using_payloads(token):
    source = FILTER.replace("0.5", "[]").replace("100000", token)
    assert plan(source)
    assert lower(source.replace("alias = token", f"alias = {token}")) is None
    assert lower(source.replace("out[8] is token", "out[8]")) is None
    numeric = lower(GUARDED.replace("256, unused", f"{token}, unused"))
    assert (numeric is not None) == (token in ("100000", "-6", "257"))


def test_filtered_period_rewrites_only_safe_observations():
    tree = lower(FILTER)
    assert tree and plan(FILTER) == plan(ast.unparse(tree))
    assert sum(isinstance(node, ast.Mod) for node in ast.walk(tree)) == 2
    assert "len(out) * 11" in ast.unparse(tree)
    for index in ("11", "-12", "55", "-56"):
        tree = lower(FILTER.replace("out[8]", f"out[{index}]"))
        assert tree and "len(out) * 11" not in ast.unparse(tree)
        assert " * 11" in ast.unparse(tree)


def test_zip_scales_the_increment_of_aligned_inputs_only():
    source = GUARDED.replace("acc = 0", "acc = -17")
    assert "return -17 + (acc - -17) * 5" in ast.unparse(lower(source))
    uneven = SOURCE.replace("None, alias, unrelated, sentinel", "None, alias, unrelated")
    assert "return total" in ast.unparse(lower(uneven))
    assert "total *" not in ast.unparse(lower(uneven))


def test_direct_and_indexed_parameter_keeps_full_extent():
    source = FILTER.replace("x for x in xs", "xs[15] for x in xs")
    tree = lower(source)
    assert tree and "len(out) *" not in ast.unparse(tree)
    assert " * 11" in ast.unparse(tree)


def test_checked_indexing_requires_bounds_on_the_original_column():
    source = FILTER.replace("collect(xs)", "collect(xs, ids)").replace(
        "x for x in xs if x is not None", "xs[i] for i in ids").replace(
        "collect(data)", "collect(data, [-5, 10, -1])").replace("out[8]", "out[0]").replace("out[-4]", "out[-1]")
    assert "xs[i % 6]" in ast.unparse(lower(source))
    assert "xs[i]" in ast.unparse(lower(source.replace("10, -1", "66, -1")))


WIDE = """def total(items):
    value = -7
    for x in items:
        if x is not None:
            value += x
    return value
items = [2**90, -30, None, 4] * 3
print(total(items))
"""


def test_exact_wide_columns_do_not_replace_identity_tags_with_payloads():
    original = ast.parse(WIDE)
    before = ast.dump(original)
    assert plan(WIDE) and plan(WIDE.replace("2**90", "-123456789012345678901234"))
    from recompyler._native_references import normalize
    tree = normalize(original, literal=plan.__globals__["_literal_number"])
    assert tree and ast.dump(original) == before
    assert any(isinstance(n, ast.Name) and n.id == ".wide_integer" for n in ast.walk(tree))


@pytest.mark.parametrize("before, after", [
    ("-30", "False"), ("-30", "{}"), ("-30", "1.0"),
    ("2**90", "2**1000000000"), ("2**90", "2**110"), ("2**90", "2**-1"),
    ("value += x", "value += x\n            value += 5"),
    ("value += x", "value += x\n            items.append(x)"),
    ("if x is not None", "if x is None"),
    ("print(total(items))", "print((total(items), items[0]))"),
    ("return value", "return x"),
])
def test_unproven_wide_reference_paths_decline(before, after):
    assert lower(WIDE.replace(before, after)) is None

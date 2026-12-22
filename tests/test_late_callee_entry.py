"""A later call can reach a function absent from a layout-only generation."""
import pytest

from test_generator_callee_entry import _compare

BODY = """\
import sys
def first(a):
    return sum(i * i for i in a)
def second(a):
    return max(i * 3 for i in a)
values = range(-23, 3100)
n = int(sys.argv[1])
funcs = (first, second)
"""


@pytest.mark.parametrize("selector", ["first if i < n else second", "funcs[i >= n]"])
def test_extra_target_after_layout_publication(tmp_path, selector):
    initial, mixed, other, original = _compare(tmp_path, BODY + f"""
print(sum(({selector})(values) for i in range(150)))
""", ("150", "85", "0", "150"))
    assert b"hits=150" in initial
    assert b"layout_hits=149" in mixed
    assert b"layout_hits=149" in other
    assert b"stencil_reused=1" in other
    assert b"layout_hits=150" in original


def test_guarded_helper_is_not_a_late_candidate(tmp_path):
    cold, warm = _compare(tmp_path, """\
def bump(xs, i):
    xs[i & 255] += 1

def score(xs):
    result = 0
    for item in xs:
        result += item * item
    return result

def run(n):
    counts = [0] * 256
    for i in range(n):
        bump(counts, i)
    return score(counts)

def other(n):
    return n - 3

out = 0
for j in range(20):
    out += (run if j < 20 else other)(65536)
print(out)
""", ("cold", "warm"))
    assert b"hits=20" in cold
    assert b"hits=20" in warm and b"stencil_reused=1" in warm


@pytest.mark.parametrize("body", [
    "return sum(a)",
    "return sum(a) + sum(a)",
    "acc = 0\n    for v in a:\n        acc += v * v\n    return acc",
])
def test_late_non_generator_loop(tmp_path, body):
    _, first, again = _compare(tmp_path, BODY + f"""
def other(a):
    {body}
print(sum((first if j < n else other)(values) for j in range(120)))
""", ("120", "50", "50"))
    assert b"layout_hits=119" in first
    assert b"layout_hits=119" in again and b"stencil_reused=2" in again


def test_late_user_iterator_and_import_hook(tmp_path):
    _, hooked, custom, original = _compare(tmp_path, BODY + """
import builtins
events = []
class Source(list):
    def __len__(self):
        raise AssertionError("unexpected length")
    def __iter__(self):
        events.append("iter")
        yield 9
        yield 2
old = builtins.__import__
def hook(*args, **kwargs):
    events.append(args[0])
    return old(*args, **kwargs)
if n == 60:
    builtins.__import__ = hook
try:
    print(sum((first if i < n else second)(Source() if n == 20 and i >= n else values)
              for i in range(150)))
finally:
    builtins.__import__ = old
print(events)
""", ("150", "60", "20", "150"))
    assert b"layout_hits=60" in hooked
    assert b"layout_hits=20" in custom
    assert b"layout_hits=150" in original


def test_indexed_function_change_after_many_calls(tmp_path):
    cold, repeat = _compare(tmp_path, BODY + """
print(sum(funcs[i // n](values) for i in range(2 * n)))
""", ("90", "90"))
    assert b"hits=179" in cold
    assert b"layout_hits=179" in repeat


def test_unused_and_one_shot_do_not_create_recipes(tmp_path):
    _, one, original = _compare(tmp_path, BODY + """
print(sum((first if i < n else second)(values) for i in range(150)))
""", ("150", "149", "150"))
    assert b"layout_hits=149" in one and b"stencil_reused=1" in one
    assert b"layout_hits=150" in original

"""Guard the boundary between a variable binding and its allocation."""
from pathlib import Path
import runpy

import pytest


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = "import sys\nn = int(sys.argv[1])\na = list(range(n))\n"


@pytest.mark.parametrize("body", [
    """\
for i in a:
    a = list(range(i))
print(a)
""",
    """\
if n:
    a = [1.25, 4.25]
print(a)
""",
    """\
if n:
    a = list(range(n + 1))
b = a
view = a[1:]
b.append(n)
print(sum(view))
""",
    """\
if n:
    a = list(range(n + 1))
b = a
view = b[:2]
a[0] = n
print(sum(view))
""",
])
def test_ambiguous_layout_cursor_or_snapshot_declines(body):
    assert plan(PREFIX + body) is None


def test_over_capacity_declines():
    body = "for i in range(n):\n    current = list(range(i))\n"
    for j in range(9):
        body += f"    if i == {j}: saved{j} = current\n"
    assert plan(PREFIX + body + "print(" + ", ".join(f"saved{j}" for j in range(9)) + ")") is None


@pytest.mark.parametrize("expr", ["sum(view)", "view[0]", "sum(reversed(view))"])
@pytest.mark.parametrize("bounds", [":", "::-1", "1::2"])
def test_immutable_slice_cannot_follow_a_rebound_descriptor(expr, bounds):
    assert plan(f"""\
import sys
n = int(sys.argv[1])
a = tuple(range(n))
view = a[{bounds}]
a = tuple(range(10, 10 + n))
print({expr})
""") is None


@pytest.mark.parametrize("value, access", [("P(i)", "saved.x"), ("[P(i)]", "saved[0].x")])
def test_binding_flag_cannot_preserve_reused_record_fields(value, access):
    assert plan(f"""\
import sys
class P:
    def __init__(self, x):
        self.x = x
total = 0
for i in range(int(sys.argv[1])):
    current = {value}
    if i == 0:
        saved = current
    total += {access}
print(total)
""") is None

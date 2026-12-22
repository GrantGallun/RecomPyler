import ast
import runpy
from pathlib import Path

import pytest

plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
APP = """class Stream:
    step = 1.25
    period = 4 * step
    def __init__(self, n):
        self.start(n)
        self.count = 0
    def start(self, seed):
        self.value = seed * 0.5
    def take(self):
        self.value = (self.value + self.step) % self.period
        self.count += 1
        if self.value < 1:
            return self.count * 0.5
        else:
            return self.value
def run(n):
    stream = Stream(n)
    total = 0.0
    for i in range(n):
        first = stream.take()
        second = stream.take()
        total += first - second
    return total
print(run(37))
"""


def test_state_survives_two_calls_per_iteration(capsys):
    assert plan(APP)
    from recompyler._native_private_state import normalize
    for n in (0, 1, 12, 125):
        source = APP.replace("run(37)", f"run({n})")
        exec(source, {})
        expected = capsys.readouterr().out
        exec(compile(normalize(ast.parse(source)), "<normalized>", "exec"), {})
        assert capsys.readouterr().out == expected


@pytest.mark.parametrize("old,new", [
    ("return total", "return stream"), ("stream.take()", "stream.take(11)"),
    ("self.count = 0", "self.take = 3"), ("self.count = 0", "self.count = log()"),
    ("self.count = 0", "self.count = self"), ("self.value = seed", "self.value = unknown"),
    ("class Stream:", "class Stream:\n    def __del__(self): print(1)"),
    ("class Stream:", "class Stream(list):"),
    ("step = 1.25", "step = print(1)"), ("self.start(n)", "self.start(n, 1)"),
    ("first = stream.take()", "first = stream.take"), ("stream = Stream(n)", "stream = Stream(n)\n    alias = stream"),
    ("def take(self)", "@property\n    def take(self)"),
    ("self.count += 1", "if self.count: return 0"),
    ("self.count += 1", "self.step += 1"),
    ("total = 0.0", "total = 0.0\n    Stream = None"),
])
def test_escaping_or_dynamic_state_declines(old, new):
    from recompyler._native_private_state import normalize
    assert normalize(ast.parse(APP.replace(old, new, 1))) is None

"""Stepped numeric slices preserve Python clipping, order and snapshot rules."""
import os
from pathlib import Path
import random
import runpy
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]

FOLD = """\
import sys
def fold(xs, low, high, step):
    part = xs[low:high:step]
    result = 0
    for item in part:
        result = result * 3 + item
    return result + 13 * len(part) + sum(part)
size = int(sys.argv[1])
data = {constructor}(range(-4, size - 4))
print(fold(data, int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])))
"""

ZIP = """\
import sys
def combine(left, right):
    total = 0
    for x, y in zip(left, right):
        total = total * 3 + x - y
    return total
step = int(sys.argv[1])
data = list(range(11))
first = data[::step]
second = data[-2::-2]
print(combine(first, second))
"""

INDEX = """\
import sys
def pick(xs, step, k):
    part = xs[1::step]
    return part[k]
data = [i * 0.25 for i in range(14)]
print(pick(data, int(sys.argv[1]), int(sys.argv[2])))
"""


@pytest.mark.parametrize("constructor", ["tuple", "list"])
def test_cross_call_dynamic_bounds(constructor):
    assert plan(FOLD.format(constructor=constructor))


@pytest.mark.parametrize("program", [ZIP, INDEX])
def test_zip_and_floating_index(program):
    assert plan(program)


@pytest.mark.parametrize("expr", [
    "len(data[::-1])", "data[1:-2:3][-1]", "tuple(data[::2])[1]",
    "list(data[9:1:-3])[-2]", "sum(data[:-1:-1])", "min(data[::-3])",
    "max(data[20:-40:-2])", "any(data[3::4])", "all(data[:6:2])",
])
def test_literal_step_and_omitted_bounds(expr):
    assert plan(f"data = list(range(12))\nprint({expr})")


@pytest.mark.parametrize("effect", [
    "alias[2] = 50", "alias.reverse()", "alias.clear()", "alias.pop()",
    "alias.append(7)", "part[0] = 23", "part.reverse()",
])
def test_write_to_snapshot_or_original_declines(effect):
    assert plan(f"""\
data = list(range(10))
alias = data
part = data[8:1:-2]
{effect}
print(sum(part))
""") is None


def test_snapshot_analysis_distinguishes_owners_on_backedges():
    source = """\
data = list(range(10))
other = list(range(10))
part = data[::2]
total = 0
for value in part:
    total += value
    other[4] = 42
print(total)
"""
    assert plan(source)
    assert plan(source.replace("other[4]", "data[4]")) is None


@pytest.fixture
def run(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    script = tmp_path / "strides.py"
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        def check(source, cases, expected):
            script.write_text(source)
            for i, args in enumerate(cases):
                result = engine.run(script, list(map(str, args)), timeout=20)
                try:
                    value = expected(*args)
                except (IndexError, ValueError) as exc:
                    assert result.route == "child" and result.returncode and not result.stdout, (args, result)
                    assert result.stderr.count((type(exc).__name__ + ":").encode()) == 1, (args, result)
                    if isinstance(exc, ValueError):
                        assert str(exc).encode() in result.stderr
                else:
                    route = "child" if i == 0 else "native" if i == 1 else "reused"
                    if any(abs(x) >= sys.maxsize for x in args):
                        assert result.route in (route, "child"), (args, result)
                    else:
                        assert result.route == route, (args, result)
                    assert not result.returncode and not result.stderr, (args, result)
                    assert result.stdout.splitlines() == [str(value).encode()], (args, result)

        yield check


@pytest.mark.parametrize("constructor", ["list", "tuple"])
def test_portable_signed_step_matrix(run, constructor):
    def expected(size, low, high, step):
        part = list(range(-4, size - 4))[low:high:step]
        total = 0
        for item in part:
            total = total * 3 + item
        return total + 13 * len(part) + sum(part)

    last = sys.maxsize
    cases = [(12, 2, 10, 2), (11, 9, -12, -3), (0, -1, 9, 1), (0, 0, 0, 0),
             (8, 7, -1, -1), (8, 7, -9, -1), (5, -last-1, last, 3),
             (5, last, -last-1, -last-1), (8, 0, 8, last), (6, 4, 1, 0)]
    rng = random.Random(2481)
    cases.extend((rng.randrange(15), rng.randint(-25, 25), rng.randint(-25, 25),
                  rng.choice((-17, -5, -2, -1, 1, 2, 3, 19))) for _ in range(80))
    run(FOLD.format(constructor=constructor), cases, expected)


def test_portable_zipped_reverse_windows(run):
    def expected(step):
        data = list(range(11))
        result = 0
        for x, y in zip(data[::step], data[-2::-2]):
            result = result * 3 + x - y
        return result

    run(ZIP, [(step,) for step in (1, -1, 3, -3, -5, 15, 0, 2, -2)], expected)


def test_portable_index_normalizes_against_window_length(run):
    data = [i * 0.25 for i in range(14)]
    cases = [(3, 1), (-1, -1), (2, -7), (2, -8), (-1, 2), (3, 5),
             (-3, 0), (0, 0), (2, sys.maxsize), (2, -sys.maxsize-1), (2, -2)]
    run(INDEX, cases, lambda step, k: data[1::step][k])


@pytest.mark.parametrize("consumer", [len, sum, min, max, any, all])
def test_portable_scalar_and_empty_reductions(run, consumer):
    source = f"""\
import sys
data = tuple(range(-5, 6))
lo = int(sys.argv[1])
hi = int(sys.argv[2])
step = int(sys.argv[3])
print({consumer.__name__}(data[lo:hi:step]))
"""
    cases = [(1, 10, 2), (8, 0, -3), (9, 2, 1), (5, 6, 4), (3, 3, -2),
             (-40, 60, 5), (4, 7, 0), (-2, -14, -2)]
    run(source, cases, lambda lo, hi, step: consumer(tuple(range(-5, 6))[lo:hi:step]))

"""An immediate reverse traversal cannot escape or outlive its source."""
import os
from pathlib import Path
import random
import runpy
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]

ORDER = """\
import sys
def fold(a, b, c):
    result = 0
    for value in reversed({source}):
        result = (result * 31 + value) % 100003
    return result
print(fold(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
"""

SOURCES = {
    "range(a)": lambda a, b, c: range(a),
    "range(a, b)": lambda a, b, c: range(a, b),
    "range(a, b, c)": range,
    "list(range(a, b, c))": lambda a, b, c: list(range(a, b, c)),
    "tuple(range(a, b, c))": lambda a, b, c: tuple(range(a, b, c)),
    "list(range(20))[a:b]": lambda a, b, c: list(range(20))[a:b],
    "list(range(20))[a:b:c]": lambda a, b, c: list(range(20))[a:b:c],
}


@pytest.mark.parametrize("source", SOURCES)
def test_reverse_order(source):
    assert plan(ORDER.format(source=source))


@pytest.mark.parametrize("consumer", ["sum", "min", "max", "any", "all"])
@pytest.mark.parametrize("source", ["[4.0, -0.0, 0.0]", "range(15, 2, -3)", "tuple(range(6))"])
def test_reverse_reductions(consumer, source):
    assert plan(f"print({consumer}(reversed({source})))")


@pytest.mark.parametrize("body", [
    "cursor = reversed(xs)\nprint(sum(cursor) + sum(cursor))",
    "print(len(reversed(xs)))",
    "print(reversed(xs)[0])",
    "print(sum(reversed(reversed(xs))))",
    "print(sum(reversed(xs, xs)))",
    "print(sum(reversed(sequence=xs)))",
    "print(sum(reversed(3)))",
    "print(sum(reversed(set(xs))))",
])
def test_unsupported_or_escaping_cursor(body):
    assert plan(f"xs = list(range(10))\n{body}") is None


@pytest.mark.parametrize("source", ["xs", "xs[1:]", "xs[1::2]"])
@pytest.mark.parametrize("effect", ["ys.clear()", "ys[0] = 42", "ys.reverse()", "ys.append(8)"])
def test_reverse_loop_snapshot_requires_no_intervening_writes(source, effect):
    assert plan(f"""\
def fold(xs, ys):
    total = 0
    for x in reversed({source}):
        total += x
        {effect}
    return total
xs = list(range(7))
print(fold(xs, xs))
""") is None


def test_reversal_does_not_reset_snapshot_proof_across_calls():
    source = """\
def fold(window):
    return sum(reversed(window))
xs = list(range(10))
part = xs[::-2]
print(fold(part))
"""
    assert plan(source)
    assert plan(source.replace("print(", "xs[3] = 100\nprint(")) is None


def test_mutation_in_inlined_helper_reaches_reverse_loop_backedge():
    source = """\
def change(ys):
    ys.append(2)
    return 1
xs = list(range(10))
ys = list(range(10))
for x in reversed(xs):
    change(ys)
print(sum(ys))
"""
    assert plan(source)
    assert plan(source.replace("    change(ys)", "    change(xs)")) is None


@pytest.fixture
def check(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    script = tmp_path / "reverse.py"
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        def run(source, cases, expected):
            script.write_text(source)
            for i, args in enumerate(cases):
                result = engine.run(script, list(map(str, args)), timeout=20)
                try:
                    value = expected(*args)
                except ValueError as exc:
                    assert result.route == "child" and result.returncode and not result.stdout
                    assert result.stderr.count(f"ValueError: {exc}".encode()) == 1
                else:
                    route = "child" if i == 0 else "native" if i == 1 else "reused"
                    if any(abs(x) >= sys.maxsize for x in args):
                        assert result.route in (route, "child"), (args, result)
                    else:
                        assert result.route == route, (args, result)
                    assert not result.returncode and not result.stderr, (args, result)
                    assert result.stdout.splitlines() == [str(value).encode()], (args, result)
        yield run


@pytest.mark.parametrize("source", SOURCES)
def test_portable_reverse_order(check, source):
    def expected(a, b, c):
        result = 0
        for value in reversed(SOURCES[source](a, b, c)):
            result = (result * 31 + value) % 100003
        return result

    rng = random.Random(34)
    cases = [(2, 15, 4), (9, -7, -3), (0, 0, 1), (-2, 8, 0), (8, 4, 1)]
    cases.extend((rng.randint(-30, 30), rng.randint(-30, 30), rng.randint(-9, 9))
                 for _ in range(48))
    if source in ("range(a, b, c)", "list(range(20))[a:b:c]"):
        cases.extend([(4, -1, -sys.maxsize - 1), (1, 2, sys.maxsize),
                      (-sys.maxsize - 1, -sys.maxsize + 1, 1),
                      (-sys.maxsize, sys.maxsize, sys.maxsize), (3, 12, 2)])
    check(ORDER.format(source=source), cases, expected)


def test_portable_reversed_extrema_keep_first_equal_float(check):
    check("xs = [-0.0, 0.0]\nprint(min(reversed(xs)).hex())", [()] * 3,
          lambda: min(reversed([-0.0, 0.0])).hex())


def test_portable_reverse_indices_permit_writes_and_break(check):
    source = """\
import sys
xs = list(range(int(sys.argv[1])))
for i in reversed(range(len(xs))):
    if i == 3:
        break
    xs[i] *= i + 1
print(sum(xs))
"""

    def expected(size):
        return sum(i if i <= 3 and size > 3 else i * (i + 1) for i in range(size))

    check(source, [(7,), (5,), (0,), (1,), (3,), (4,), (19,)], expected)

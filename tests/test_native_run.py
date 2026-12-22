"""Checks for the optional interpreter-free Windows launcher."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
plan = runpy.run_path(str(ROOT / "tools/_native_run.py"))["plan"]
LOOP = """\
import sys
n = int(sys.argv[1])
s = 0
for i in range(n):
    s += (i*i) % 47
print(s)
"""
SQUARE = """\
def square(x):
    return x * x
if __name__ == '__main__':
    import sys
    print(square(int(sys.argv[1])))
"""


@pytest.mark.parametrize("source", [
    LOOP, SQUARE, "def f(): return -42\nprint(f())",
    "def f(x): return x\nprint(f(-9223372036854775808))",
    (ROOT / "examples/prime_sieve.py").read_text() + "\nprint(main(5000))",
    (ROOT / "examples/linked_checksum.py").read_text() + "\nprint(main(10000, 42))",
])
def test_plan_does_not_execute_driver(source, capsys):
    binary = plan(source)
    assert binary is not None and binary == plan(source.encode())
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("source", [
    "import os\n" + LOOP,
    "print('first')\n" + LOOP,
    LOOP + "print('second')",
    LOOP.replace("s = 0", "range = 42\ns = 0"),
    LOOP.replace("s = 0", "s = open('absent')"),
    LOOP.replace("s = 0", "s = 0\nprint = len"),
    LOOP.replace("int(sys.argv[1])", "int(sys.argv[0])"),
    SQUARE.replace("def square", "@print\ndef square"),
    SQUARE.replace("square(x)", "square(x=print(1))"),
    SQUARE.replace("x * x", "str(x) + str(x)"),
    SQUARE.replace("x * x", "globals()"),
    SQUARE.replace("import sys", "pass"),
    SQUARE.replace("x * x", "[x]"),
    SQUARE.replace("def square", "def print(x): pass\ndef square"),
])
def test_python_effects_have_no_plan(source, capsys):
    try:
        payload = plan(source)
    except ValueError:
        payload = None
    assert payload is None
    assert capsys.readouterr().out == ""


@pytest.fixture
def launch(tmp_path):
    path = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not path:
        pytest.skip("set RECOMPYLER_TEST_LAUNCHER to a portable Windows exe")
    exe = Path(path).resolve()
    isolated = tmp_path / "only-launcher.exe"
    shutil.copy2(exe, isolated)
    script = tmp_path / "numeric job.py"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1")

    def run(source, *args, bare=False, flags=("--native", "--stats"), settings=None, shorthand=False):
        script.write_text(source, encoding="utf8")
        program = isolated if bare else exe
        command = [] if shorthand else ["run", *flags]
        return subprocess.run([program, *command, script, *map(str, args)], cwd=tmp_path,
                              capture_output=True, env={**env, **(settings or {})}, timeout=20)
    return run


def test_standalone_uses_live_args_and_recovers_from_damage(launch, tmp_path):
    cold = launch(SQUARE, 3)
    assert cold.returncode == 0 and cold.stdout.strip() == b"9", cold.stderr
    assert b"native_plan=saved" in cold.stderr
    assert b"mode=native-cold" in cold.stderr
    warm = launch(SQUARE, -12, bare=True)
    assert warm.returncode == 0 and warm.stdout.strip() == b"144", warm.stderr
    assert b"mode=native-run" in warm.stderr
    [recipe] = (tmp_path / "cache/native-run").iterdir()
    blob = recipe.read_bytes()
    recipe.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
    repaired = launch(SQUARE, 4)
    assert repaired.stdout.strip() == b"16" and b"mode=native-run" not in repaired.stderr
    assert b"mode=native-cold" in repaired.stderr
    assert launch(SQUARE, 5, bare=True).stdout.strip() == b"25"
    new = SQUARE.replace("x * x", "x + x")
    assert len(new) == len(SQUARE)
    changed = launch(new, 7)
    assert changed.stdout.strip() == b"14" and b"mode=native-run" not in changed.stderr
    assert launch(new, 8, bare=True).stdout.strip() == b"16"


def test_big_int_invalid_input_and_options_fall_back(launch):
    launch(SQUARE, 3)
    for arg in ("1_234", 2**40, 2**100):
        result = launch(SQUARE, arg)
        assert result.stdout.strip() == str(int(arg)**2).encode()
        assert b"mode=native-run" not in result.stderr
    for args, err in [(("oops",), b"ValueError"), ((), b"IndexError")]:
        result = launch(SQUARE, *args)
        assert result.returncode and err in result.stderr and not result.stdout
    for options in (dict(flags=("--stats",)), dict(flags=("--native", "--no-jit", "--stats")),
                    dict(settings={"RECOMPYLER_STENCIL_CACHE": "0"}),
                    dict(settings={"PYTHONPATH": str(ROOT / "tools")})):
        result = launch(SQUARE, 9, **options)
        assert result.stdout.strip() == b"81" and b"mode=native-run" not in result.stderr


def test_module_loop_and_env_switch(launch):
    launch(LOOP, 0)
    for n in (-3, 0, 1, 10000):
        result = launch(LOOP, n, bare=True, shorthand=True, settings={"RECOMPYLER_NATIVE_RUN": "1"})
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == str(sum(i*i % 47 for i in range(n))).encode()
    effect = launch(LOOP + "print('done')", 1)
    assert effect.stdout.splitlines() == [b"0", b"done"]


def test_shared_list_growth_and_reuse(launch):
    source = (ROOT / "examples/prime_sieve.py").read_text() + "\nimport sys\nprint(main(int(sys.argv[1])))"
    launch(source, 0)
    result = launch(source, 1000000, bare=True)
    assert result.returncode == 0 and result.stdout.strip() == b"37550402023", result.stderr
    assert b"mode=native-run" in result.stderr


ECHO = """\
import sys
def echo(x):
    return x
print(echo(float(sys.argv[1])))
"""
STRIDED = """\
import sys
def last(xs):
    if len(xs):
        return xs[-1]
    return 0

def run(start, stop, step):
    values = list(range(start, stop, step))
    return last(values)

print(run(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
"""


def test_native_float_spelling_and_fallback(launch):
    import math
    import random
    import struct

    rng = random.Random(706)
    values = [0.0, -0.0, 1e-4, 1e-5, 1e16, 1e15, 5e-324, 1.7976931348623157e308,
              2.2250738585072014e-308, 0.1, 1.2345678901234567, 0.00010000000000000002]
    values.extend(struct.unpack("<d", rng.randbytes(8))[0] for _ in range(32))
    launch(ECHO, 1)
    texts = [repr(x) for x in values if math.isfinite(x)] + ["+.125", "-0", "1.", "1e+02"]
    for text in texts:
        result = launch(ECHO, text, bare=True)
        assert result.returncode == 0 and b"mode=native-run" in result.stderr, (text, result.stderr)
        assert result.stdout == (str(float(text)) + os.linesep).encode()
    for text in ("1_000.5", "inf", "-nan", "1e999", " 12 ", "1e-999", "１２.０"):
        result = launch(ECHO, text)
        assert result.returncode == 0 and b"mode=native-run" not in result.stderr, (text, result.stderr)
        assert result.stdout.strip() == str(float(text)).encode()
    for text in ("+-1", "1e", "--0", "0x12"):
        result = launch(ECHO, text)
        assert result.returncode and b"ValueError" in result.stderr and not result.stdout


def test_mixed_numeric_module_loop(launch):
    source = """\
import sys
n = int(sys.argv[1])
x = float(sys.argv[2])
for i in range(n):
    x = x * 0.5 + i
print(x)
"""
    launch(source, 1, 1)
    assert launch(source, 0, "-0.0", bare=True).stdout.strip() == b"-0.0"
    assert launch(source, 3, "0.125", bare=True).stdout.strip() == b"2.515625"
    signed = "def echo(x): return x\nprint(echo(-0.0))"
    launch(signed)
    assert launch(signed, bare=True).stdout.strip() == b"-0.0"


def test_nested_helpers_share_float_list_storage(launch):
    source = """\
import sys
def store(values, x):
    values.append(x)

def put(values, i, x):
    store(values, i * x)

def total(values):
    s = 0.0
    for v in values:
        s += v
    return s

def run(n, x):
    values = []
    for i in range(n):
        put(values, i, x)
    return total(values)
print(run(int(sys.argv[1]), float(sys.argv[2])))
"""
    launch(source, 0, 0)
    result = launch(source, 4000, -2.375, bare=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(sum(i * -2.375 for i in range(4000))).encode()


def test_native_range_capacity_and_extreme_steps(launch):
    peak = 2**63 - 1
    launch(STRIDED, 1, 20, 3)
    for args in [(0, 10_000, 1), (100_000, -13, -7), (5, 4, 1), (0, 5, -1),
                 (-peak-1, peak, peak), (peak, -peak-1, -peak-1), (1, 2, peak)]:
        result = launch(STRIDED, *args, bare=True)
        assert result.returncode == 0, (args, result.stderr)
        values = range(*args)
        assert result.stdout.strip() == str(values[-1] if values else 0).encode()
    failed = launch(STRIDED, 1, 2, 0)
    assert failed.returncode and b"ValueError" in failed.stderr and not failed.stdout
    for expression in ("range(stop)", "range(start, stop)"):
        source = STRIDED.replace("range(start, stop, step)", expression)
        launch(source, 0, 0, 0)
        assert launch(source, 20, 10001, 0, bare=True).stdout.strip() == b"10000"


def test_nested_calls_allow_siblings_but_decline_cycles(launch):
    source = """\
def scale(x): return x * 3
def add(x): return scale(x) + scale(x + 1)
def sub(x): return add(x) - add(x - 1)
def evaluate(x): return sub(x) * add(x)
print(evaluate(2.5))
"""
    launch(source)
    result = launch(source, bare=True)
    assert result.returncode == 0 and result.stdout.strip() == b"108.0", result.stderr
    recursive = "def a(x): return b(x)\ndef b(x): return c(x)\ndef c(x): return b(x)\nprint(a(5))"
    assert plan(recursive) is None


def test_substitution_depth_is_bounded():
    def chain(n):
        links = [f"def f{i}(x): return f{i+1}(x)" for i in range(n)]
        return "\n".join([*links, f"def f{n}(x): return x + 1", "print(f0(41))"])
    assert plan(chain(8)) is not None
    assert plan(chain(9)) is None


def test_first_launch_can_decline_after_publication(launch):
    result = launch(SQUARE, 2**40)
    assert result.returncode == 0 and result.stdout.strip() == str(2**80).encode()
    assert b"native_plan=saved" in result.stderr and b"mode=native-cold" not in result.stderr
    assert launch(SQUARE, 4, bare=True).stdout.strip() == b"16"


def test_integral_matches_real_python_driver(launch):
    import sys

    script = ROOT / "examples/integral.py"
    source = script.read_text()
    first = launch(source, 10, 1)
    assert first.stdout == subprocess.check_output([sys.executable, script, "10", "1"])
    assert b"mode=native-cold" in first.stderr
    for size, upper in [(1, "-0.0"), (10, ".75"), (100000, "-1.75")]:
        reference = subprocess.check_output([sys.executable, script, str(size), upper])
        result = launch(source, size, upper, bare=True)
        assert result.returncode == 0 and result.stdout == reference, result.stderr


def test_float_checked_division(launch):
    source = ECHO.replace("return x", "return 1.0 / x")
    launch(source, 10)
    assert launch(source, 4, bare=True).stdout.strip() == b"0.25"
    result = launch(source, "-0.0")
    assert result.returncode and b"ZeroDivisionError" in result.stderr and not result.stdout


SPARSE = (ROOT / "examples/sparse_counts.py").read_text()
COLLECTIONS = """\
import sys
def update(seen, weights, key, weight):
    if key not in seen:
        seen.add(key)
    weights[key] = weights.get(key, 0.0) + weight

def f(n, weight):
    keys = list(range(n))
    seen = set()
    weights = dict()
    for i in keys:
        k = (i * 43) % 521 - 260
        update(seen, weights, k, weight)
    total = 0.0
    for k in weights.keys():
        if k in seen:
            total += weights[k] * k
    for v in weights.values():
        total += v
    return total + len(seen) + len(weights)
print(f(int(sys.argv[1]), float(sys.argv[2])))
"""
REPEATED = """\
import sys
def compute(n):
    d = {n: 3, -1: 4, n: 5}
    for i in range(n):
        d[i] = i
    x = 0
    for k, v in d.items():
        x = (x * 31 + k + v) & 65535
    return x + len(d)

def run(n):
    total = 0
    for i in range(n):
        total += compute(i % 50)
    return total
print(run(int(sys.argv[1])))
"""


@pytest.mark.parametrize("source,args", [
    (SPARSE, (100000,)), (COLLECTIONS, (4097, -2.125)), (REPEATED, (174,)),
    ((ROOT / "examples/graph_walk.py").read_text(), (100000,)),
])
def test_private_maps_grow_preserve_order_and_reset(launch, source, args):
    import sys

    assert plan(source) is not None
    for bare, inputs in [(False, (0, *args[1:])), (True, args)]:
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, inputs)])
        result = launch(source, *inputs, bare=bare)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("body", [
    "d = {1: 3.0, 2: 4}\nreturn d[n]",
    "d = {1: 3}\nreturn d",
    "d = {1: 3}\na = d\nreturn a[n]",
    "d = {}\nfor i in range(n):\n    if i:\n        n = d[0]\n    d[0] = 1.5\nreturn n",
    "s = set()\ns.add(n)\nfor i in s:\n    n = i\nreturn n",
    "a = {}\nb = {}\nc = {}\nd = {}\ne = {}\nreturn len(e)",
])
def test_unrepresentable_maps_decline(body):
    assert plan("def f(n):\n    " + body.replace("\n", "\n    ") + "\nprint(f(2))") is None


def test_map_fallback_before_print_and_recovery(launch):
    source = """\
import sys
def f(n):
    d = {}
    for i in range(200):
        d[i] = i
    d[0] = d.get(0, 0) + n
    d[0] = d.get(0, 0) + 1
    return d[0]
print(f(int(sys.argv[1])))
"""
    assert b"mode=native-cold" in launch(source, 5).stderr
    wide = launch(source, 2**63 - 1)
    assert wide.stdout.splitlines() == [str(2**63).encode()] and b"mode=native-run" not in wide.stderr
    assert launch(source, 2, bare=True).stdout.splitlines() == [b"3"]
    for statement, error in [
        ("return d[n]", b"KeyError"),
        ("for k in d:\n        d[n] = k\n    return 1", b"RuntimeError"),
    ]:
        failing = source.replace("return d[0]", statement)
        assert b"mode=native-cold" in launch(failing, 2).stderr
        failed = launch(failing, 201)
        assert failed.returncode and error in failed.stderr and not failed.stdout, failed.stderr


def test_fused_float_map_add_preserves_zero_sign(launch):
    source = """\
import sys
def f(x):
    d = {}
    d[0] = d.get(0, 0.0) + x
    return d[0]
print(f(float(sys.argv[1])))
"""
    assert b"mode=native-cold" in launch(source, 1).stderr
    assert launch(source, "-0.0", bare=True).stdout.strip() == b"0.0"


STACK = """\
import sys
def take(xs, index):
    xs.reverse()
    x = xs.pop(index)
    return x + xs.pop()

def run(n, index):
    data = []
    alias = data
    for i in range(n):
        data.append(i * 0.125)
    x = take(alias, index)
    y = data[0] + data[-1]
    alias.clear()
    data.append(x)
    return alias.pop() + y + len(data)

print(run(int(sys.argv[1]), int(sys.argv[2])))
"""


def test_private_list_mutations_through_aliases(launch):
    import sys

    assert plan(STACK) is not None
    for n, index in [(4, 0), (5, 2), (10000, -10000), (10000, -1), (1999, 741)]:
        result = launch(STACK, n, index, bare=n != 4)
        expected = subprocess.check_output([sys.executable, "-c", STACK, str(n), str(index)])
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-cold" if n == 4 else b"mode=native-run") in result.stderr
    for n, index in [(0, 0), (1, 0), (4, 4), (4, -5), (4, -(1 << 63))]:
        result = launch(STACK, n, index)
        assert result.returncode and b"IndexError" in result.stderr and not result.stdout


def test_module_loop_pops_integer_list_into_dict(launch):
    source = """\
import sys
n = int(sys.argv[1])
xs = list(range(n))
d = {}
while len(xs):
    k = xs.pop()
    d[k] = len(xs)
print(d.get(n - 1, -1))
"""
    assert b"mode=native-cold" in launch(source, 0).stderr
    assert launch(source, 5000, bare=True).stdout.strip() == b"4999"


PARTICLE = (ROOT / "examples/particle.py").read_text()
COUNTER = """\
import sys
class Counter:
    def __init__(self, x):
        self.value = x
        self.changes = 0

    def bump(self, step):
        self.value += step
        self.changes += 1
        return self.value

    def pair(self, other):
        return self.value * 3 + other.bump(2)

def run(n):
    c = Counter(n)
    alias = c
    first = c.value + alias.bump(1)
    second = c.pair(alias)
    return first + second + c.value + alias.changes

print(run(int(sys.argv[1])))
"""
RECORD_LOOP = """\
import sys
class Pair:
    __slots__ = ('y', 'x')
    def __init__(self, x, y):
        self.x = x + y
        self.y = self.x * 2

    def swap(self):
        self.x, self.y = self.y, self.x

def change(p, q):
    p.swap()
    q.y += p.x
    return q

def run(n):
    total = 0
    for i in range(n):
        a = Pair(i, 3)
        b = Pair(i, 7)
        c = change(a, b)
        total += a.x + a.y + b.y + c.x
    return total

print(run(int(sys.argv[1])))
"""


@pytest.mark.parametrize("source,inputs", [
    (PARTICLE, [(0, "0.0"), (1, "-0.0"), (1000000, "0.001"), (17, "-0.25")]),
    (COUNTER, [(1,), (-13,), (2222,)]),
    (RECORD_LOOP, [(0,), (1,), (10000,)]),
])
def test_native_records_match_python(launch, source, inputs):
    import sys

    assert plan(source) is not None and plan(source) == plan(source.encode())
    for i, args in enumerate(inputs):
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
        result = launch(source, *args, bare=bool(i))
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("source", [
    COUNTER.replace("class Counter:", "@print\nclass Counter:"),
    COUNTER.replace("class Counter:", "class Counter(object):"),
    COUNTER.replace("class Counter:", "class Counter:\n    print('class body')"),
    COUNTER.replace("class Counter:", "class Counter:\n    __slots__ = ('value',)"),
    COUNTER.replace("def bump", "@property\n    def bump"),
    COUNTER.replace("def bump", "def __del__(self): print('deleted')\n    def bump"),
    COUNTER.replace("def bump", "def __getattr__(self, name): return 1\n    def bump"),
    COUNTER.replace("self.value = x", "self.value = print(x)"),
    COUNTER.replace("self.value = x", "if x: self.value = x"),
    COUNTER.replace("self.value = x", "self.value = self.changes"),
    COUNTER.replace("self.value += step", "self.value = 0.5"),
    COUNTER.replace("self.value += step", "self.extra = step"),
    COUNTER.replace("self.value += step", "self.bump(step)"),
    COUNTER.replace("return first + second + c.value + alias.changes", "return c"),
])
def test_dynamic_classes_and_object_escape_decline_without_execution(source, capsys):
    assert plan(source) is None
    assert capsys.readouterr().out == ""


def test_record_overflow_discards_private_writes_and_rechecks_source(launch):
    assert b"mode=native-cold" in launch(COUNTER, 1).stderr
    big = 2**63 - 1
    result = launch(COUNTER, big)
    assert result.stdout.splitlines() == [str(7 * big + 12).encode()]
    assert b"mode=native-run" not in result.stderr
    modified = COUNTER.replace("self.value += step", "self.value -= step")
    changed = launch(modified, 1)
    assert b"mode=native-cold" in changed.stderr
    assert launch(modified, 1, bare=True).stdout == changed.stdout
    assert changed.stdout != launch(COUNTER, 1, bare=True).stdout


CLOUD = (ROOT / "examples/particle_cloud.py").read_text()
NESTED_ROWS = """\
import sys
class Cell:
    def __init__(self, i):
        self.number = i
        self.score = 0

def run(n):
    cells = [Cell(i) for i in range(n)]
    total = 0
    for a in cells:
        for b in cells:
            b.score += a.number + 1
            total += a.score
    for cell in cells:
        total += cell.score
    return total + len(cells)

print(run(int(sys.argv[1])))
"""


@pytest.mark.parametrize("source,inputs", [
    (CLOUD, [(0, "1.0"), (-5, "-1.0"), (6, "0.125"), (17000, "0.001")]),
    (NESTED_ROWS, [(0,), (1,), (2,), (31,), (155,)]),
])
def test_native_record_columns_preserve_aliases(launch, source, inputs):
    import sys

    assert plan(source) is not None
    for i, args in enumerate(inputs):
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
        result = launch(source, *args, bare=bool(i))
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("source", [
    NESTED_ROWS.replace("cells = [Cell(i)", "c = Cell(1)\n    cells = [c"),
    NESTED_ROWS.replace("cells = [Cell(i)", "cells = [i"),
    NESTED_ROWS.replace("return total + len(cells)", "return cells"),
    NESTED_ROWS.replace("return total + len(cells)", "return cell.score"),
    NESTED_ROWS.replace("total = 0", "try:\n        total = 0\n    finally:\n        total = 1"),
    CLOUD.replace("p.advance(dt)", "p.x = 1"),
])
def test_unsupported_record_lists_decline(source):
    assert plan(source) is None


def test_record_subscript_captures_index_and_checks_unused_reads(launch):
    source = """\
import sys
class Box:
    def __init__(self, value):
        self.value = value

    def increase(self, by):
        self.value += by

def run(index):
    boxes = [Box(i) for i in range(12)]
    p = boxes[index]
    index = 0
    p.increase(10)
    boxes[-1].value += 1
    return p.value * 100 + boxes[index].value
print(run(int(sys.argv[1])))
"""
    first = launch(source, 2)
    assert b"mode=native-cold" in first.stderr and first.stdout.strip() == b"1200"
    for i, expected in [(-12, b"1010"), (-1, b"2200"), (11, b"2200"), (4, b"1400")]:
        result = launch(source, i, bare=True)
        assert result.returncode == 0 and result.stdout.strip() == expected, result.stderr
    unused = source.split("    index = 0")[0] + "    return 4\nprint(run(int(sys.argv[1])))"
    assert b"mode=native-cold" in launch(unused, -1).stderr
    for i in (12, -13, -(1 << 63)):
        failed = launch(unused, i)
        assert failed.returncode and b"IndexError" in failed.stderr and not failed.stdout


def test_comprehension_returning_shared_object_runs_on_python(launch):
    source = """\
class Cell:
    def __init__(self, n):
        self.v = n

    def choose(self, other):
        return other

def run(n):
    one = Cell(0)
    data = [Cell(i).choose(one) for i in range(n)]
    for p in data:
        p.v += 1
    return one.v

print(run(5))
"""
    assert plan(source) is None
    result = launch(source)
    assert result.returncode == 0 and result.stdout.strip() == b"5", result.stderr
    assert b"mode=native-" not in result.stderr


GROWING = """\
import sys
class Sample:
    def __init__(self, n):
        self.number = n
        self.weight = n * 0.25

def put(rows, i):
    rows.append(Sample(i))

def run(n):
    rows = []
    alias = rows
    put(alias, 1)
    first = rows[-1]
    for i in range(n):
        if i % 3:
            put(rows, i)
    first.weight += 4.0
    rows.append(Sample(100))
    total = 0.0
    for row in alias:
        total += row.weight * row.number
    return total + first.number + len(rows)

print(run(int(sys.argv[1])))
"""


@pytest.mark.parametrize("source", [
    GROWING, GROWING.replace("rows = []", "rows = [Sample(i) for i in range(3)]"),
    GROWING.replace("put(alias, 1)", "put(alias, 9)").replace("rows[-1]", "rows[-len(rows)]"),
])
def test_record_growth_keeps_element_references(launch, source):
    import sys

    assert plan(source) is not None
    for n in (0, 1, 1025, 19000):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        result = launch(source, n, bare=n != 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if n else b"mode=native-cold") in result.stderr


def test_each_loop_allocation_resets_all_record_columns(launch):
    source = GROWING.split("def run")[0] + """\
def run(n):
    total = 0.0
    for i in range(n):
        rows = []
        for j in range(i % 7):
            rows.append(Sample(i + j))
        for row in rows:
            total += row.weight
    return total
print(run(int(sys.argv[1])))
"""
    assert b"mode=native-cold" in launch(source, 0).stderr
    expected = sum((i + j) * 0.25 for i in range(100) for j in range(i % 7))
    assert launch(source, 100, bare=True).stdout.strip() == str(expected).encode()


@pytest.mark.parametrize("statement", [
    "rows.append(first)", "rows.append(1)", "rows.reverse()", "rows.clear()",
    "rows.append(Sample(1.5))", "rows.append(rows[0])",
])
def test_growing_record_list_declines_unsupported_aliases_or_layouts(statement):
    assert plan(GROWING.replace("rows.append(Sample(100))", statement)) is None


BATCH = (ROOT / "examples/particle_batch.py").read_text()
VECTOR = """\
import sys
def run(n, factor):
    data = [i * 0.25 for i in range(n)]
    for i in range(n):
        data[i] = data[i] * factor + 0.5
    return data[0] + data[n // 2] + data[-1]
print(run(int(sys.argv[1]), float(sys.argv[2])))
"""


def check_vector(launch, source, args, loops, items, cold=False):
    import sys
    expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
    for setting in ("1", "0"):
        result = launch(source, *args, bare=not cold or setting == "0",
                        settings={"RECOMPYLER_STENCIL_SIMD": setting})
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr
        counts = (loops, items) if setting == "1" else (0, 0)
        assert ("simd_loops=%d simd_items=%d" % counts).encode() in result.stderr


def test_independent_field_updates_and_scalar_tails(launch):
    for i, n in enumerate((0, 3, 93, 96, 98, 99, 101, 16387)):
        size = n - (n + 2) // 3
        bulk = (size - 1) // 4 * 4 if size >= 64 else 0
        check_vector(launch, BATCH, (n, 5, -0.011), 6 if bulk else 0, 6 * bulk, cold=i == 0)


def test_independent_list_updates(launch):
    for i, n in enumerate((1, 63, 64, 65, 1027, 4096)):
        check_vector(launch, VECTOR, (n, -0.31), int(n >= 64),
                     (n - 1) // 4 * 4 if n >= 64 else 0, cold=i == 0)


@pytest.mark.parametrize("expression", [
    "data[i - 1] + factor",
    "data[0] + factor",
    "data[i] / factor",
])
def test_scalar_when_cross_index_or_checked_operation(launch, expression):
    source = VECTOR.replace("data[i] * factor + 0.5", expression)
    check_vector(launch, source, (513, -0.75), 0, 0, cold=True)


def test_running_state_cannot_be_broadcast(launch):
    source = VECTOR.replace("        data[i] =", "        factor += data[i]\n        data[i] =")
    check_vector(launch, source, (512, 0.02), 0, 0, cold=True)


def test_vector_rebind_after_growth_and_broadcast_change(launch):
    source = BATCH.replace("        for p in particles:", """\
        particles.append(Particle(0.125, 2.0))
        dt += 0.0001
        for p in particles:""")
    check_vector(launch, source, (1536, 11, 0.002), 12,
                 sum((1024 + i) // 4 * 4 for i in range(11)) + 1032, cold=True)


def test_conditional_store_stays_scalar(launch):
    source = VECTOR.replace("        data[i] =", "        if i % 2:\n            data[i] =")
    check_vector(launch, source, (513, -0.75), 0, 0, cold=True)


def test_vector_spills_and_store_forwarding(launch):
    source = BATCH.replace("            p.advance(dt)", """\
            a = p.x + dt
            b = p.velocity - dt
            c = a * b
            d = a + b
            e = a * a
            f = b * b
            g = a * dt
            p.x = (e - f) * dt + (c - d)
            p.velocity = g + b
            p.advance(dt)""")
    check_vector(launch, source, (1539, 2, 0.0001), 3, 3072, cold=True)


SQUARED_ERROR = (ROOT / "examples/squared_error.py").read_text()


@pytest.mark.parametrize("op", ["+=", "-="])
def test_ordered_fold_across_vector_blocks(launch, op):
    source = SQUARED_ERROR.replace("error +=", "error " + op)
    for i, n in enumerate((0, 63, 64, 255, 256, 257, 511, 1301, 10001)):
        bulk = (n - 1) // 4 * 4 if n >= 64 else 0
        check_vector(launch, source, (n, 3, 0.0023), 3 if bulk else 0, 3 * bulk, cold=i == 0)


def test_fold_preserves_catastrophic_cancellation(launch):
    source = SQUARED_ERROR.replace("error = 0.0", "error = 1e20").replace(
        "return error", "return error - 1e20")
    check_vector(launch, source, (8193, 4, 0.03), 4, 32768, cold=True)


def test_fold_must_not_observe_a_previous_sum(launch):
    source = SQUARED_ERROR.replace("values[i] - offset", "values[i] - offset - error * 0.0001")
    check_vector(launch, source, (1025, 2, 0.03), 0, 0, cold=True)


@pytest.mark.parametrize("clause", ["range(n)", "range(-4, n)", "range(n) if i % 3"])
def test_sized_and_filtered_comprehensions(launch, clause):
    import sys
    source = CLOUD.replace("range(n)]", clause + "]").replace(
        "    for p in particles:\n        p.advance", """\
    particles.append(Particle(2.0, -0.5))
    for p in particles:
        p.advance""")
    for j, n in enumerate((-8, 0, 1, 63, 1024, 4097)):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n), "0.02"])
        result = launch(source, n, "0.02", bare=j > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


def test_short_input_never_partially_vectorizes(launch):
    source = VECTOR.replace("range(n)]", "range(n - 1)]")
    result = launch(source, 1025, "0.5")
    assert result.returncode != 0 and b"IndexError" in result.stderr
    assert not result.stdout and b"mode=native-" not in result.stderr


DEVIATIONS = (ROOT / "examples/deviations.py").read_text()


@pytest.mark.parametrize("expression", [
    "-abs(x - offset) for x in data",
    "abs(data[i] - offset) for i in range(n)",
    "offset - x for x in data",
])
def test_sequence_comprehension_and_direct_fold(launch, expression):
    source = DEVIATIONS.replace("-abs(x - offset) for x in data", expression)
    for j, n in enumerate((0, -1, 63, 64, 65, 131, 8192)):
        bulk = (n - 1) // 4 * 4 if n >= 64 else 0
        passes = 1 if "in data" in expression else 2
        check_vector(launch, source, (n, 7.0123), passes if bulk else 0, passes * bulk, cold=j == 0)


@pytest.mark.parametrize("expr", ["-abs(x)", "abs(-x)", "-x"])
def test_sign_operations_preserve_zero(launch, expr):
    source = DEVIATIONS.split("    total =")[0].replace("-abs(x - offset)", expr) + """\
    return residuals[0]
print(measure(int(sys.argv[1]), float(sys.argv[2])))
"""
    check_vector(launch, source, (4097, 0.0), 1, 4096, cold=True)


def test_comprehension_observes_changing_source_length(launch):
    source = DEVIATIONS.replace("-abs(x - offset)", "x + data.pop()")
    check_vector(launch, source, (1024, 0.5), 1, 508, cold=True)


@pytest.mark.parametrize("change,arrays", [
    ("plain", 1),
    ("captured", 2),
    ("reused", 2),
    ("read_length", 2),
    ("shadowed", 1),
])
def test_only_unobservable_intermediate_lists_are_removed(launch, change, arrays):
    import struct
    import sys
    source = DEVIATIONS
    if change == "captured":
        source = source.replace("        total +=", "        offset += 0.5\n        total +=")
    elif change == "reused":
        source = source.replace("    return total", "    for v in residuals:\n        total -= v\n    return total")
    elif change == "read_length":
        source = source.replace("return total", "return total + len(residuals)")
    elif change == "shadowed":
        source = source.replace("    data =", "    x = 3.0\n    data =").replace("return total", "return total + x")
    payload = plan(source)
    assert payload is not None
    assert struct.unpack_from("<4I", payload)[2] == arrays
    for j, n in enumerate((0, 1, 65, 8193)):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n), "0.125"])
        result = launch(source, n, "0.125", bare=j > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


def test_checked_read_requires_definite_binding():
    source = DEVIATIONS.replace("    data =", "    if n > 3:\n        x = 3.0\n    data =")
    assert plan(source.replace("return total", "return total + x")) is None


@pytest.mark.parametrize("expr,expected", [
    ("x * x", b"inf"), ("-x * x", b"-inf"), ("x * x - x * x", b"nan"),
])
def test_native_formats_nonfinite_arithmetic_results(launch, expr, expected):
    source = f"import sys\ndef run(x): return {expr}\nprint(run(float(sys.argv[1])))\n"
    assert b"mode=native-cold" in launch(source, 1.0).stderr
    result = launch(source, "1e308", bare=True)
    assert result.returncode == 0 and result.stdout.strip() == expected, result.stderr
    assert b"mode=native-run" in result.stderr


def test_vector_result_can_be_nonfinite(launch):
    check_vector(launch, BATCH, (1536, 5, 1e120), 6, 6120, cold=True)


def test_seeded_private_vector_programs(launch):
    """Stress the shared register allocator with live values and repeated stores."""
    import random

    rng = random.Random(12141926)
    for _ in range(12):
        names = ["data[i]", "factor", "0.125"]

        def expression():
            a, b = rng.choices(names, k=2)
            value = a + rng.choice([" + ", " - ", " * "]) + b
            return rng.choice([value, f"-({value})", f"abs({value})"])

        body = []
        for j in range(rng.randint(5, 12)):
            body.append(f"t{j} = {expression()}")
            names.append(f"t{j}")
            if rng.random() < 0.25:
                body.append("data[i] = " + expression())
        body.append("data[i] = " + expression() + " + data[i]")
        source = VECTOR.replace("data[i] = data[i] * factor + 0.5", "\n        ".join(body))
        source = source.split("    return data[0]")[0] + """\
    total = 0.0
    for value in data:
        total += value
    return total
print(run(int(sys.argv[1]), float(sys.argv[2])))
"""
        for i, n in enumerate((257, 4096)):
            check_vector(launch, source, (n, rng.uniform(-1, 1)), 1, (n - 1) // 4 * 4, cold=i == 0)


@pytest.mark.parametrize("expr", ["x", "x * 0.125", "x > 0", "None"])
def test_terminal_scalar_string_conversion(launch, expr):
    source = SQUARE.replace("x * x", f"str({expr})")
    assert plan(source) is not None
    import sys
    for i, n in enumerate((-19, 0, 123456)):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        result = launch(source, n, bare=i > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


def test_string_is_not_erased_when_observed():
    assert plan(SQUARE.replace("x * x", "len(str(x))")) is None
    assert plan(SQUARE.replace("x * x", "str(x) == x")) is None
    assert plan(SQUARE.replace("return x * x", "str = x\n    return str(x)")) is None


@pytest.mark.parametrize("op", ["==", "!=", "<", "<=", ">", ">="])
def test_native_comparison_results(launch, op):
    import sys
    source = SQUARE.replace("x * x", f"x {op} 0.0")
    for i, n in enumerate((-1, 0, 1)):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        result = launch(source, n, bare=i > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


@pytest.mark.parametrize("precision", [0, 1, 6, 17])
def test_final_fixed_point_float(launch, precision):
    import sys
    source = ('import sys\ndef run(x): return f"{x:.' + str(precision) + 'f}"\n'
              'print(run(float(sys.argv[1])))\n')
    for i, x in enumerate((0.0, -0.0, 2.5, -3.5, 1.25, 1.75, -0.00001, 5e-324,
                           1.2345678901234567, sys.float_info.max, -sys.float_info.max)):
        result = launch(source, repr(x), bare=i > 0)
        assert result.returncode == 0 and b"mode=native-" in result.stderr, result.stderr
        assert result.stdout.strip() == format(x, f".{precision}f").encode()


@pytest.mark.parametrize("spec", [".18f", "10.2f", ".2g", "+.4f", "_.0f"])
def test_unsupported_float_specs_decline(spec):
    source = 'def run(x): return f"{x:' + spec + '}"\nprint(run(1.25))\n'
    assert plan(source) is None


BENCHMARKS = runpy.run_path(str(ROOT / "tools/bench_suite.py"))["WORKLOADS"]


@pytest.mark.parametrize("name", BENCHMARKS)
def test_unchanged_numeric_benchmark_functions(launch, name):
    import sys
    source = BENCHMARKS[name] + "\nprint(run())\n"
    expected = subprocess.check_output([sys.executable, "-c", source])
    for bare in (False, True):
        result = launch(source, bare=bare)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("prefix,expr", [
    ("from math import sqrt", "sqrt(x)"),
    ("import math", "math.sqrt(x)"),
    ("from math import sqrt, fabs", "sqrt(fabs(x))"),
    ("import math", "math.sqrt(math.fabs(x))"),
])
def test_builtin_math_domain_and_signed_zero(launch, prefix, expr):
    import sys
    source = f"{prefix}\nimport sys\ndef f(x): return {expr}\nprint(f(float(sys.argv[1])))\n"
    for i, x in enumerate(("2.0", "-0.0", "5e-324", "1.7e308")):
        expected = subprocess.check_output([sys.executable, "-c", source, x])
        result = launch(source, x, bare=i > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr
    if "fabs" in expr:
        assert launch(source, -25, bare=True).stdout.strip() == b"5.0"
    else:
        failed = launch(source, -25)
        assert failed.returncode != 0 and b"ValueError" in failed.stderr
        assert not failed.stdout and b"mode=native-" not in failed.stderr


@pytest.mark.parametrize("prefix", ["from math import tan", "import math as m",
                                    "from math import sqrt as root", "from math import *",
                                    "from math import sqrt\ndef sqrt(x): return x"])
def test_builtin_math_rejects_other_bindings(prefix):
    assert plan(prefix + "\ndef f(x): return x\nprint(f(1.0))") is None


MULTI = """\
import sys
def split(n):
    while n > 0:
        if n % 3 == 0:
            return n, n * 0.125
        n -= 1
    return -1, -0.0

def run(n):
    a, b = split(n)
    return f"n={a}, value={b:.3f}, 100% {b - 0.25} ({a * 2})"

print(run(int(sys.argv[1])))
"""


@pytest.mark.parametrize("tail", [
    'f"n={a}, value={b:.3f}, 100% {b - 0.25} ({a * 2})"',
    "a, b", "(b,)", "a * 2, b, a + 1", 'f"{a} {b}"',
    'f"{a + 1}{a + 2}{a + 3}"', 'f"{a}"',
])
def test_compound_numeric_output(launch, tail):
    import sys
    source = MULTI.replace(MULTI.split("    return ")[-1].splitlines()[0], tail)
    for i, n in enumerate((-2, 1, 3, 8, 123456)):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        result = launch(source, n, bare=i > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


@pytest.mark.parametrize("tail", ['f"{a!r}"', 'f"{a:.2f}"', 'f"{b:.21f}"',
                                  'f"{a}\\x00{b}"', 'f"{a}\\n{b}"',
                                  'f"' + "{a}" * 13 + '"', 'f"' + "p" * 513 + '{a}"'])
def test_compound_output_bounds(tail):
    assert plan(MULTI.replace(MULTI.split("    return ")[-1].splitlines()[0], tail)) is None


def test_inconsistent_tuple_shapes_decline():
    assert plan(MULTI.replace("return -1, -0.0", "return -1, 2")) is None
    assert plan(MULTI.replace("return -1, -0.0", "return -1")) is None


TEXT = r"""
import sys

def checksum(text):
    total = 0
    for c in text:
        if c == "x":
            continue
        if "0" <= c <= "9":
            total += ord(c) - ord("0")
        else:
            total += ord(c)
    return total

def run(n):
    chunk = "x0A\x009\u03a9\U0001f600"
    text = chunk * n
    n = 0
    return len(text), checksum(text), checksum(chunk)

print(run(int(sys.argv[1])))
"""


@pytest.mark.parametrize("expr", ["chunk * n", "n * chunk", "'' * n", "chunk"])
def test_virtual_text_iteration(launch, expr):
    import sys
    source = TEXT.replace("chunk * n", expr)
    for i, n in enumerate((-100, 0, 1, 2, 10000)):
        result = launch(source, n, bare=i > 0)
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


def test_text_index_checks_logical_length(launch):
    source = """\
import sys
def run(i):
    text = 'az7' * 4
    return ord(text[i])
print(run(int(sys.argv[1])))
"""
    for i in range(-12, 12):
        result = launch(source, i, bare=i != -12)
        assert result.stdout.strip() == str(ord(("az7" * 4)[i])).encode(), result.stderr
        assert b"mode=native-" in result.stderr
    for i in (-13, 12, -2**63, 2**63 - 1):
        result = launch(source, i)
        assert result.returncode and b"IndexError" in result.stderr
        assert b"mode=native-" not in result.stderr and not result.stdout


def test_independent_text_cursors_and_break(launch):
    source = """\
def run():
    text = "ab" * 3
    result = 0
    for a in text:
        for b in text:
            if a == b:
                break
            result += ord(a)
    return result
print(run())
"""
    result = launch(source)
    assert result.stdout.strip() == b"294" and b"mode=native-cold" in result.stderr, result.stderr


TEXT_SCAN = (ROOT / "examples/text_scan.py").read_text()


@pytest.mark.parametrize("expr", ["chunk * copies", "copies * chunk", "chunk"])
def test_text_args_rebind_by_codepoint(launch, expr):
    import sys
    source = TEXT_SCAN.replace("chunk * copies", expr)
    for i, args in enumerate((("abc", 3), ("", 100), ("A9\U0001f600Z", 100),
                              ("e\u0301\t\u03a9", 2), ("a b", -5), ("f", 0),
                              ("\U00010000a\U0010ffff" * 1600, 2))):
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
        result = launch(source, *args, bare=i > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


def test_multiple_text_arguments_index_and_bounds(launch):
    source = """\
import sys
def select(left, index, right, copies):
    text = right * copies
    return len(left), len(text), ord(left[index]), ord(text[index])
print(select(sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])))
"""
    for i, index in enumerate((0, -3, -1, 1, 2)):
        left, right = "A\U0001f603B", "\U0001f60dZ"
        result = launch(source, left, index, right, 2, bare=i > 0)
        expected = (len(left), 4, ord(left[index]), ord((right * 2)[index]))
        assert result.stdout.strip() == str(expected).encode(), result.stderr
        assert b"mode=native-" in result.stderr
    for args in [("abc", 0, "", 10), ("abc", -1, "b", -1), ("", 0, "z", 1)]:
        result = launch(source, *args)
        assert result.returncode and b"IndexError" in result.stderr and not result.stdout


def test_module_text_input(launch):
    source = """\
import sys
data = sys.argv[1]
count = 0
for c in data:
    count += ord(c)
print(count)
"""
    assert launch(source, "ab").stdout.strip() == b"195"
    assert launch(source, "\U0001f642", bare=True).stdout.strip() == b"128578"


RECORD_LITERAL = """
import sys
class Pair:
    def __init__(self, x, y):
        self.x = x
        self.y = y

def make(n):
    return [Pair(n, 1.5), Pair(n + 1, 0.5)]

def run(n):
    a = make(n)
    b = make(n)
    p = a[n % 2]
    p.x += 10
    return a[0].x, a[1].x, b[0].x, p.y

print(run(int(sys.argv[1])))
"""


def test_private_record_literals_are_independent(launch):
    assert plan(RECORD_LITERAL)
    for n, expected in [(4, b"(14, 5, 4, 1.5)"), (7, b"(7, 18, 7, 0.5)")]:
        p = launch(RECORD_LITERAL, n, bare=n == 7)
        assert p.returncode == 0 and p.stdout.strip() == expected, p.stderr
        assert (b"mode=native-run" if n == 7 else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("body", [
    "p = Pair(n, 1.5)\n    return [p, p]",
    "p = Pair(n, 1.5)\n    return [Pair(n, 1.5), p]",
    "return [(p := Pair(n, 1.5)), Pair(n, 0.5)]",
    "return [Pair(n, 1.5), Pair(n, 2)]",
])
def test_record_literal_rejects_aliases_and_mixed_fields(body):
    assert plan(RECORD_LITERAL.replace("return [Pair(n, 1.5), Pair(n + 1, 0.5)]", body)) is None


def test_native_slot_packing_respects_backedges_and_output():
    from recompyler import _stencil_compile as st
    from recompyler._stencil_dependencies import _pack_native_slots
    # The read of slot 9 precedes a late temporary. A backedge keeps it
    # live, while slot 5 can be recycled for the temporary.
    rows = [
        (st.ST_CONST_I64, 0, 0, 40, 11, 0),
        (st.ST_MOV, 40, 0, 72, 0, 0),
        (st.ST_BR_IEQ, 72, 0, 0, 0, 5),
        (st.ST_CONST_I64, 0, 0, 88, 7, 0),
        (st.ST_JMP, 0, 0, 0, 0, 2),
        (st.ST_RET_NONE, 0, 0, 0, ("v=", (st.T_I64, 8, 0)), 0),
    ]
    args = ((0, st.ST_ARG_I64_SEQ_RO, 3),)
    _, size, packed, arrays = _pack_native_slots(args, rows, (7,), 7)
    assert size == 7 and arrays == (3,)
    assert packed[0][3] == packed[3][3] != packed[1][3]
    assert packed[-1][4] == ("v=", (st.T_I64, 4, 0))
    assert _pack_native_slots(args, rows, (7,), 6) is None
    rows[3] = (st.ST_CALL_HELPER, 0, 0, 88, st.ST_HELPER_LOCAL_RANGE, 0)
    assert _pack_native_slots(args, rows, (7,), 7) is None


@pytest.mark.parametrize("name,mode", [("exp", "import math"), ("sin", "from math import sin"),
                                       ("cos", "import math"), ("log", "from math import log")])
def test_native_unary_math_matches_python(launch, name, mode):
    import sys
    expr = "math." + name if mode == "import math" else name
    source = f"{mode}\nimport sys\ndef f(x): return {expr}(x)\nprint(f(float(sys.argv[1])))\n"
    values = ["0.125", "1.25", "5e-324", "709.0"]
    if name != "log":
        values += ["-0.0", "-750.0"]
    for i, value in enumerate(values):
        expected = subprocess.check_output([sys.executable, "-c", source, value])
        result = launch(source, value, bare=i > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr
    if name in ("exp", "log"):
        value, error = ("1000", b"OverflowError") if name == "exp" else ("-1", b"ValueError")
        result = launch(source, value)
        assert result.returncode != 0 and error in result.stderr
        assert not result.stdout and b"mode=native-" not in result.stderr


@pytest.mark.parametrize("prefix,ctor", [("import array", "array.array"), ("from array import array", "array")])
def test_native_array_constructors(launch, prefix, ctor):
    source = f"""{prefix}
import sys
def run(n):
    xs = {ctor}('q', [i * 3 for i in range(n)])
    ys = {ctor}('d', [1.5] * n)
    xs.append(5)
    ys.append(2.5)
    ys[0] += xs[0]
    return xs[-1], ys[0], len(xs), ys[-1]
print(run(int(sys.argv[1])))
"""
    for i, (n, expected) in enumerate([(0, b"(5, 7.5, 1, 7.5)"), (2001, b"(5, 1.5, 2002, 2.5)")]):
        p = launch(source, n, bare=bool(i))
        assert p.returncode == 0 and p.stdout.strip() == expected, p.stderr
        assert b"mode=native-" in p.stderr


@pytest.mark.parametrize("expr", [
    "array.array('q', source)", "array.array('d', [1] * n)", "array.array('q', [1.0] * n)",
    "array.array('b', [1] * n)", "array.array('q', (v := [1] * n))", "array('q', [1] * n)",
])
def test_array_requires_fresh_storage_and_exact_dtype(expr):
    source = f"import array\ndef f(n):\n    source = [1] * n\n    x = {expr}\n    return x[0]\nprint(f(2))"
    assert plan(source) is None


KEY_COUNTS = """
import sys
def run(n):
    labels = [f"key{i % 5 - 2}!" for i in range(n)]
    last = {s: i for i, s in enumerate(labels, 5) if i % 3}
    counts = {}
    for s in labels:
        counts[s] = counts.get(s, 0) + 1
    return len(last), last.get("key-1!", -1), counts.get("key0!", 0), "key2!" in counts
print(run(int(sys.argv[1])))
"""


@pytest.mark.parametrize("body", [
    KEY_COUNTS,
    """import sys
def run(n):
    d = {"hello": n, "Ω": 7, "hello": n - 1}
    d["Ω"] += 4
    return len(d), d["hello"], d.get("Ω", 0)
print(run(int(sys.argv[1])))
""",
    """import sys
def run(n):
    d = {i % 7: i for i in range(n)}
    return len(d), d.get(1, -1)
print(run(int(sys.argv[1])))
""",
    """import sys
def run(n):
    d = {f"k{i}": i for i in range(n)}
    return len(d), d.get("k0", -1)
print(run(int(sys.argv[1])))
""",
])
def test_native_dictionary_key_equivalence(launch, body):
    import sys
    for i, n in enumerate((0, 2, 39, 2391)):
        expected = subprocess.check_output([sys.executable, "-c", body, str(n)])
        p = launch(body, n, bare=i > 0)
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert b"mode=native-" in p.stderr


@pytest.mark.parametrize("statement", [
    'return d.get("key00!", 0)', 'return d.get("key-0!", 0)', 'return d.get("key+5!", 0)',
    'return d.get(1, 0)', 'return d.get("other5!", 0)', 'return d.get(f"prefix{n}", 0)',
    'return labels[0]', 'return labels[0] + 1', 'return labels[0] < labels[1]',
    'for s in d:\n        return s\n    return 0',
])
def test_string_key_encoding_is_not_observable(statement):
    source = ("def run(n):\n    labels = [f'key{i}!' for i in range(n)]\n"
              "    d = {s: i for i, s in enumerate(labels)}\n    " + statement + "\nprint(run(9))")
    assert plan(source) is None


JAGGED = """
import sys
def make(n):
    rows = []
    for i in range(n):
        row = []
        for j in range(i % 7):
            row.append(10 * i + j)
        rows.append(row)
    return rows

def run(n, i, j):
    rows = make(n)
    row = rows[i]
    return len(rows), len(row), row[j], rows[-1][-1]

print(run(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
"""


def test_private_rows_check_each_extent(launch):
    import sys
    for i, args in enumerate([(7, 1, 0), (7, -1, -6), (4001, 6, -1), (4001, -4000, -1)]):
        expected = subprocess.check_output([sys.executable, "-c", JAGGED, *map(str, args)])
        p = launch(JAGGED, *args, bare=bool(i))
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert b"mode=native-" in p.stderr
    for args in [(0, 0, 0), (7, -8, 0), (7, 7, 0), (7, 0, 0), (7, 1, 1), (7, 2, -3),
                 (7, 5, -2**63), (7, 6, 2**63 - 1)]:
        p = launch(JAGGED, *args)
        assert p.returncode != 0 and not p.stdout and b"IndexError" in p.stderr


@pytest.mark.parametrize("publish", [
    "rows.append(row)\n        row.append(99)",
    "alias = row\n        rows.append(row)",
    "if i == 1: continue\n        rows.append(row)",
    "rows.append(row)\n        rows.append(row)",
    "rows.append(row)\n        rows[0].append(99)",
])
def test_private_rows_decline_unproven_ownership(publish):
    assert plan(JAGGED.replace("rows.append(row)", publish)) is None


def test_stepped_range_iteration(launch):
    source = """import sys
def run(a, b, step):
    s = 0
    for i in range(a, b, step):
        s += i
    return s
print(run(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
"""
    for i, args in enumerate([(1, 27, 3), (6, -17, -5), (8, 3, 2), (8, 8, -1)]):
        p = launch(source, *args, bare=bool(i))
        assert p.returncode == 0 and int(p.stdout) == sum(range(*args)), p.stderr
        assert b"mode=native-" in p.stderr
    p = launch(source, 5, 9, 0)
    assert p.returncode and b"ValueError" in p.stderr and not p.stdout


RECURSIVE = """
import sys
def fold(n, a, b, c):
    if n <= 0:
        return a + b - c
    return fold(n - 1, b, c, a + 1) + n

def run(n):
    return fold(n, 2, 7, -1), fold(n, 7, 2, 0)

print(run(int(sys.argv[1])))
"""


def test_recursive_frames_and_depth_fallback(launch):
    import sys
    for n in [3, -1, 0, 63, 64, 201]:
        expected = subprocess.check_output([sys.executable, "-c", RECURSIVE, str(n)])
        p = launch(RECURSIVE, n, bare=n in (-1, 0, 63))
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert (b"mode=native-" in p.stderr) == (n < 64)
    p = launch(RECURSIVE, 5000)
    assert p.returncode and b"RecursionError" in p.stderr and not p.stdout


def test_recursive_borrow_observes_each_call(launch):
    source = """import sys
def lookup(xs, n):
    if n < 1:
        return xs[0]
    return lookup(xs, n - 1) + xs[n]
def run(n):
    xs = [2] * n
    result = 0
    for i in range(10):
        xs[0] = i
        result += lookup(xs, n - 1)
    return result
print(run(int(sys.argv[1])))
"""
    for i, n in enumerate([1, 2, 31]):
        p = launch(source, n, bare=i > 0)
        assert p.returncode == 0 and int(p.stdout) == 45 + 20 * (n - 1), p.stderr
        assert b"mode=native-" in p.stderr
    p = launch(source, 0)
    assert p.returncode and b"IndexError" in p.stderr and not p.stdout


def test_recursive_arithmetic_failure_restarts_python(launch):
    source = """import sys
def factorial(n):
    if n < 2:
        return 1
    return n * factorial(n - 1)
def run(n):
    return factorial(n)
print(run(int(sys.argv[1])))
"""
    for n in (5, 20, 21):
        import math
        p = launch(source, n)
        assert p.stdout.strip() == str(math.factorial(n)).encode(), p.stderr
        assert (b"mode=native-" in p.stderr) == (n <= 20)


def test_recursive_array_writes_are_rejected():
    source = """def update(a, n):
    if n < 1:
        return a[0]
    a[0] += 1
    return update(a, n - 1)
def run(n):
    a = [0] * n
    return update(a, n)
print(run(10))
"""
    assert plan(source) is None


@pytest.mark.parametrize("source", [
    "import sys, os\nprint('output',sys.argv[1])\n",
    "import sys\nprint('output',sys.argv[1])\n",
])
def test_unsupported_source_skips_only_the_planner(launch, tmp_path, source):
    first = launch(source, "first")
    assert first.stdout.strip() == b"output first" and b"native_plan=unavailable" in first.stderr
    [decline] = (tmp_path / "cache/native-run").iterdir()
    again = launch(source, "second")
    assert again.stdout.strip() == b"output second"
    assert b"native_plan=cached-unsupported" in again.stderr
    # A damaged decline is a miss. A change of source must be able to
    # establish a positive plan at the very same script path.
    decline.write_bytes(b"broken")
    retried = launch(source, "third")
    assert retried.stdout.strip() == b"output third" and b"native_plan=unavailable" in retried.stderr
    compiled = launch(SQUARE, 5)
    assert b"mode=native-cold" in compiled.stderr and compiled.stdout.strip() == b"25"
    assert launch(SQUARE, 7, bare=True).stdout.strip() == b"49"


def test_runtime_guard_keeps_original_plan(launch, tmp_path):
    assert launch(SQUARE, 4).stdout.strip() == b"16"
    [recipe] = (tmp_path / "cache/native-run").iterdir()
    original = recipe.read_bytes()
    for n in (2**40, "1_2", 2**90):
        p = launch(SQUARE, n)
        assert p.returncode == 0 and int(p.stdout) == int(n)**2
        assert b"native_plan=guard-fallback" in p.stderr
        assert b"native_plan=saved" not in p.stderr
        assert recipe.read_bytes() == original
    assert launch(SQUARE, 6, bare=True).stdout.strip() == b"36"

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
    LOOP + "print('second', flush=True)",
    LOOP.replace("s = 0", "range = 42\ns = 0"),
    LOOP.replace("s = 0", "s = open('absent')"),
    LOOP.replace("s = 0", "s = 0\nprint = len"),
    LOOP.replace("int(sys.argv[1])", "int(sys.argv[0])"),
    SQUARE.replace("def square", "@print\ndef square"),
    SQUARE.replace("square(x)", "square(x=print(1))"),
    SQUARE.replace("x * x", "str(x) + str(x)"),
    SQUARE.replace("x * x", "globals()"),
    SQUARE.replace("import sys", "pass"),
    SQUARE.replace("x * x", "[x, object()]"),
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
        # A hosted recipe also checks the file stamp. Pass None to relaunch
        # the same on-disk script without invalidating its training data.
        if source is not None:
            script.write_text(source, encoding="utf8")
        program = isolated if bare else exe
        command = [] if shorthand else ["run", *flags]
        return subprocess.run([program, *command, script, *map(str, args)], cwd=tmp_path,
                              capture_output=True, env={**env, **(settings or {})}, timeout=20)
    return run


def test_combined_builtin_imports(launch):
    source = """import array, math, sys
values = array.array('d', [4.0, 9.0])
print(math.sqrt(values[int(sys.argv[1])]))
"""
    for i in (0, 1):
        result = launch(source, i, bare=bool(i))
        assert result.returncode == 0 and result.stdout.strip() == str(float(i + 2)).encode(), result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("provider", ["hashlib", "_hashlib"])
@pytest.mark.parametrize("package", [False, True])
def test_buffer_observation_rechecks_local_provider(launch, tmp_path, provider, package):
    from hashlib import sha256
    from array import array
    source = """import hashlib
from array import array
def run():
    data = array("d", [0.125, -0.0, 3.5]) * 1200
    return hashlib.sha256(data).hexdigest()
print(run())
"""
    expected = sha256(array("d", [0.125, -0.0, 3.5]) * 1200).hexdigest().encode()
    for bare in False, True:
        p = launch(source, bare=bare)
        assert p.returncode == 0 and p.stdout.strip() == expected, p.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in p.stderr
    local = tmp_path / (provider + ".py")
    if package:
        (tmp_path / provider).mkdir()
        local = tmp_path / provider / "__init__.py"
    local.write_text("print('local provider')\nraise RuntimeError('overridden')", encoding="utf-8")
    for _ in range(2):
        p = launch(source, settings={"PYTHONDONTWRITEBYTECODE": "1"})
        assert p.returncode and p.stdout.strip() == b"local provider", p.stderr
        assert p.stderr.count(b"RuntimeError: overridden") == 1 and b"mode=native-" not in p.stderr
    local.unlink()
    if package:
        local.parent.rmdir()
    p = launch(source, bare=True)
    assert p.returncode == 0 and p.stdout.strip() == expected and b"mode=native-run" in p.stderr


@pytest.mark.parametrize("kind,values", [
    ("d", [-0.0, 1.5, -2.0, 0.0]), ("q", [2**53 + 3, -21, 0]), ("q", []),
])
def test_buffer_observation_uses_live_storage_and_preserves_failure(launch, kind, values):
    from array import array
    from hashlib import sha256
    source = f"""import array, sys
from hashlib import sha256 as observe
def run(n):
    items = array.array({kind!r}, {values!r}) * n
    return observe(items).hexdigest()
print(run(int(sys.argv[1])))
"""
    for k, n in enumerate((1, 0, 2049, -1, "bad", 5)):
        p = launch(source, n, bare=bool(k and n != "bad"))
        if n == "bad":
            assert p.returncode and not p.stdout and p.stderr.count(b"ValueError:") == 1
            assert b"native_plan=guard-fallback" in p.stderr
        else:
            assert p.returncode == 0 and p.stdout.strip() == sha256(array(kind, values) * n).hexdigest().encode(), p.stderr
            assert (b"mode=native-run" if k else b"mode=native-cold") in p.stderr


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
    "d = {1: 3}\na = d\na[n] = 0.5\nreturn a[n]",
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


PRIVATE_PREFIX = """\
import sys
def transform(n, start, stop):
    source = list(range(n))
    work = source[:]
    put = work.insert
    take = work.pop
    put(0, take(-1))
    work[:stop] = work[start::-1]
    return len(work), work[0], work[-1], source[0], source[-1]
print(transform(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
"""

CAPTURED_LIST = """\
import sys
def change(n):
    data = list(range(n))
    original = data
    put = data.insert
    take = data.pop
    data = data[:]
    data.append(99)
    put(0, take(-1))
    return original[0], data[0], original[-1], data[-1]
print(change(int(sys.argv[1])))
"""


PREVIOUS_COPY = """\
import sys
def accumulate(n):
    source = list(range(n))
    total = 0
    for i in range(n):
        current = source[:]
        if i > 0:
            total += previous[0]
        previous = current
        current[0] = i
    return total
print(accumulate(int(sys.argv[1])))
"""


RESIZED_ALIAS = """\
import sys
def measure(n, start, stop):
    values = list(range(n))
    old = values
    add = values.append
    values = list(range(3))
    old[:stop] = old[start::-1]
    add(41)
    total = 0
    for i in range(len(old)):
        total += (i + 1) * old[i]
    return total, len(old), len(values)
print(measure(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
"""


@pytest.mark.parametrize("source", [PRIVATE_PREFIX, CAPTURED_LIST, PREVIOUS_COPY, RESIZED_ALIAS])
def test_plan_private_list_edits(source):
    assert plan(source) is not None


def test_full_list_slice_shares_copy_lowering():
    snapshot = plan(PRIVATE_PREFIX)
    assert snapshot and snapshot == plan(PRIVATE_PREFIX.replace("source[:]", "source.copy()"))


@pytest.mark.parametrize("before,after", [
    ("work[start::-1]", "source[start::-1]"),
    ("work[:stop]", "work[:work.pop()]"),
    ("start::-1", "start::-2"),
    ("take(-1)", "take(index=-1)"),
])
def test_decline_uncertain_private_list_edits(before, after):
    assert plan(PRIVATE_PREFIX.replace(before, after)) is None


@pytest.mark.parametrize("source,inputs", [
    (PRIVATE_PREFIX, [(7, 3, 4), (11, -3, -2), (9, -100, 0), (20, 30, 80), (2000, 1001, 1002),
                      (8, 4, 2), (9, 2, 6), (6, -7, 2), (1024, -1, 0), (2048, 2046, 100)]),
    (PRIVATE_PREFIX.replace("work[:stop] = work[start::-1]", "work[:] = work[::-1]"),
     [(4, 0, 0), (7, 0, 0)]),
    (PRIVATE_PREFIX.replace("work[:stop] = work[start::-1]", "work[:3] = work[2::-1]"),
     [(6, 0, 0), (2, 0, 0)]),
    (PRIVATE_PREFIX.replace("list(range(n))", "[1.75, -0.0, 3.125, -4.5]"),
     [(4, 2, 3), (4, -2, 1), (4, -2, 4)]),
    (PRIVATE_PREFIX.replace("list(range(n))", "[False, True, True, False]"),
     [(4, 2, 3), (4, 3, 0), (4, 0, 4)]),
    (CAPTURED_LIST, [(5,), (1,), (2000,)]),
    (PREVIOUS_COPY, [(2,), (21,), (1025,)]),
    (RESIZED_ALIAS, [(0, -1, 0), (8, -9, 8), (9, 1, 4), (1024, -1, 0), (2048, 2046, 100)]),
])
def test_private_list_edits_preserve_receivers_and_copy(launch, source, inputs):
    import sys

    for i, args in enumerate(inputs):
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
        result = launch(source, *args, bare=bool(i))
        assert (result.returncode, result.stdout) == (0, expected), result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("source,invalid,error,valid,expected", [
    # Removing the entire prefix succeeds. Reading the first element then fails.
    (PRIVATE_PREFIX, (8, -9, 8), b"IndexError: list index out of range",
     (8, 1, 2), b"(8, 0, 6, 0, 7)"),
    # The saved pop still targets the empty original after the copy gets an item.
    (CAPTURED_LIST, (0,), b"IndexError: pop from empty list", (5,), b"(4, 0, 3, 99)"),
])
def test_private_list_failure_replays_once_and_preserves_plan(launch, tmp_path, source, invalid, error, valid, expected):
    for cold in (True, False):
        result = launch(source, *invalid)
        assert result.returncode and not result.stdout
        assert result.stderr.count(error) == 1, result.stderr
        assert b"mode=native-" not in result.stderr
        if cold:
            assert b"native_plan=saved" in result.stderr
            [recipe] = (tmp_path / "cache/native-run").iterdir()
            original = recipe.read_bytes()
        else:
            assert b"native_plan=guard-fallback" in result.stderr
            assert b"native_plan=saved" not in result.stderr
            assert recipe.read_bytes() == original
    recovered = launch(source, *valid, bare=True)
    assert recovered.returncode == 0 and recovered.stdout.splitlines() == [expected], recovered.stderr
    assert b"mode=native-run" in recovered.stderr


@pytest.mark.parametrize("flags", [("--stats",), ("--native", "--stats")])
def test_private_list_restores_hosted_recipe_after_failed_read(launch, flags):
    source = """\
import sys
def edit(n, start, stop):
    xs = list(range(1, n + 1))
    alias = xs
    add = xs.append
    for i in range(1):
        xs[:stop] = xs[start::-1]
    first = alias[0]
    add(41)
    return first + 3 * len(alias) + 5 * xs[-2] + 7 * alias[-1]

n = int(sys.argv[1])
for i in range(40):
    a = edit(n, -1, 0)
try:
    edit(8, -9, 8)
except IndexError:
    print('empty')
for i in range(40):
    b = edit(n, 2, n - 1)
print(a, b)
if 'warm' in sys.argv:
    assert 'recompyler._stencil_compile' not in sys.modules
"""
    # The exception handler keeps the driver in Python. Count successful
    # native calls separately from the one deliberately failed read.
    cold = launch(source, 1024, flags=flags)
    assert cold.returncode == 0 and cold.stdout.splitlines() == [b"empty", b"12578 5425"], cold.stderr
    assert b"stencils=1(edit)" in cold.stderr and b"hits=80" in cold.stderr.split()
    for n, expected in [(2048, b"24866 10545"), (5, b"350 330")]:
        warm = launch(None, n, "warm", flags=flags)
        assert warm.returncode == 0 and warm.stdout.splitlines() == [b"empty", expected], warm.stderr
        stats = warm.stderr.split()
        assert b"stencil_reused=1" in stats and b"layout_hits=80" in stats, warm.stderr
        assert b"hits=80" in stats


ADJACENT_SLICES = """\
import sys
def exchange(n, lo, end, start, hi):
    data = list(range(n))
    alias = data
    data[lo:hi] = data[start:hi] + data[lo:end]
    return alias
print(exchange(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])))
"""


@pytest.mark.parametrize("before,after", [
    ("data[lo:end]", "data[lo:data.pop()]"),
    ("data[lo:end]", "data[lo:alias.pop()]"),
    ("data[lo:hi]", "data[data.pop():hi]"),
    ("data[lo:end]", "list(range(n))[lo:end]"),
    ("data[start:hi]", "data[start:hi:2]"),
    ("data[lo:hi]", "data[lo:hi:2]"),
    ("data[lo:hi] =", "saved ="),
])
def test_decline_unsafe_slice_exchange(before, after):
    changed = ADJACENT_SLICES.replace(before, after)
    assert changed != ADJACENT_SLICES
    assert plan(changed) is None


def test_decline_unsafe_slice_exchange_through_saved_method():
    source = ADJACENT_SLICES.replace("alias = data", "alias = data\n    take = alias.pop")
    assert plan(source) is not None
    changed = source.replace("data[lo:end]", "data[lo:take()]")
    assert changed != source and plan(changed) is None


@pytest.mark.parametrize("direction", ["range(n)", "reversed(range(n))"])
def test_plan_adjacent_loops(direction):
    source = ADJACENT_SLICES.replace(
        "data[lo:hi] = data[start:hi] + data[lo:end]",
        f"for i in {direction}:\n        data[i:] = data[i + 2:] + data[i:i + 2]")
    assert source != ADJACENT_SLICES
    assert plan(source) is not None


@pytest.mark.parametrize("source", [
    ADJACENT_SLICES,
    ADJACENT_SLICES.replace("list(range(n))", "[True, True, False, False, True]"),
    ADJACENT_SLICES.replace("list(range(n))", "[1.25, -0.0, 3.5, 0.0, -2.75, 4.0]"),
    ADJACENT_SLICES.replace("data[lo:hi] = data[start:hi] + data[lo:end]", "data[:] = data[start:] + data[:end]"),
    ADJACENT_SLICES.replace("data[lo:hi] = data[start:hi] + data[lo:end]", "data[1:5] = data[3:5] + data[1:3]"),
])
def test_exchange_preserves_alias_and_clips_each_bound(launch, source):
    import sys

    for i, args in enumerate([(9, 1, 3, 3, 5), (7, -6, -3, -3, -1), (0, 0, 0, 0, 0),
                              (6, -2**63, 2, 2, 2**63-1), (7, 0, 0, 0, 7), (12, 2, 6, 6, 10)]):
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
        result = launch(source, *args, bare=bool(i))
        assert (result.returncode, result.stdout) == (0, expected), result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


def test_repeated_exchange_moves_either_end_or_two_blocks(launch):
    import sys

    source = ADJACENT_SLICES.replace(
        "data[lo:hi] = data[start:hi] + data[lo:end]",
        "for i in range(7):\n        alias[lo:hi] = data[start:hi] + alias[lo:end]")
    for i, args in enumerate([(71, 2, 3, 3, 70), (71, 2, 69, 69, 70),
                              (129, -97, -60, -60, -2), (601, 0, 300, 300, 600),
                              (36, 5, 5, 5, 30), (36, 5, 30, 30, 30)]):
        expected = subprocess.check_output([sys.executable, "-I", "-S", "-c", source, *map(str, args)])
        result = launch(source, *args, bare=bool(i))
        assert (result.returncode, result.stdout) == (0, expected), result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


def test_exchange_replays_gap_or_overlap_and_keeps_cached_plan(launch, tmp_path):
    import sys

    assert b"mode=native-cold" in launch(ADJACENT_SLICES, 8, 0, 3, 3, 8).stderr
    [recipe] = (tmp_path / "cache/native-run").iterdir()
    original = recipe.read_bytes()
    for args in [(9, 0, 2, 4, 7), (6, 0, 4, 2, 5)]:
        expected = subprocess.check_output([sys.executable, "-c", ADJACENT_SLICES, *map(str, args)])
        result = launch(ADJACENT_SLICES, *args)
        assert (result.returncode, result.stdout) == (0, expected), result.stderr
        assert b"mode=native-" not in result.stderr and b"native_plan=guard-fallback" in result.stderr
        assert b"native_plan=saved" not in result.stderr and recipe.read_bytes() == original
    recovered = launch(ADJACENT_SLICES, 5, 1, 2, 2, 4, bare=True)
    assert recovered.returncode == 0 and recovered.stdout.splitlines() == [b"[0, 2, 3, 1, 4]"]
    assert b"mode=native-run" in recovered.stderr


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
    (COUNTER.replace("class Counter:", "class Counter(object):"), [(2,), (5,)]),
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
    COUNTER.replace("class Counter:", "class Counter(Unknown):"),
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


def test_checked_read_after_comprehension_has_a_guard():
    source = DEVIATIONS.replace("    data =", "    if n > 3:\n        x = 3.0\n    data =")
    assert plan(source.replace("return total", "return total + x"))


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
    "a, b", "(b,)", "a * 2, b, a + 1", 'f"{a} {b}"', 'f"{a}\\n{b}"',
    'f"{a + 1}{a + 2}{a + 3}"', 'f"{a}"', 'f"{a!r}"', 'f"{b!a} {a!s}"',
])
def test_compound_numeric_output(launch, tail):
    import sys
    source = MULTI.replace(MULTI.split("    return ")[-1].splitlines()[0], tail)
    for i, n in enumerate((-2, 1, 3, 8, 123456)):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        result = launch(source, n, bare=i > 0)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert b"mode=native-" in result.stderr


@pytest.mark.parametrize("tail", ['f"{a!r:.2f}"', 'f"{a:.2f}"', 'f"{b:.21f}"',
                                  'f"{a}\\x00{b}"', 'f"{a}\\r{b}"',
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


@pytest.mark.parametrize("expr,found,missing", [
    ("any(x == n for x in range(10))", b"True", b"False"),
    ("all(x != n for x in range(10))", b"False", b"True"),
])
def test_inline_truth_result_survives_generator_exit(launch, expr, found, missing):
    source = f"""\
import sys
def choose(n):
    return {expr}
def wrapper(n):
    return choose(n)
print(wrapper(int(sys.argv[1])))
"""
    for i, (n, expected) in enumerate([(0, found), (9, found), (12, missing)]):
        p = launch(source, n, bare=bool(i))
        assert p.returncode == 0 and p.stdout.strip() == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("expr,hit,empty", [
    ("any(6 // x > 0 for x in range(n, -1, -1))", b"True", b"False"),
    ("all(6 // x < 0 for x in range(n, -1, -1))", b"False", b"True"),
])
def test_inline_truth_exit_skips_later_exception(launch, expr, hit, empty):
    source = f"""\
import sys
def choose(n):
    return {expr}
def wrapper(n):
    return choose(n)
print(wrapper(int(sys.argv[1])))
"""
    for i, (n, want) in enumerate([(7, hit), (-1, empty), (1, hit)]):
        p = launch(source, n, bare=bool(i))
        assert p.returncode == 0 and p.stdout.strip() == want, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr
    failed = launch(source, 0)
    assert failed.returncode and not failed.stdout
    assert failed.stderr.count(b"ZeroDivisionError:") == 1
    assert b"native_plan=guard-fallback" in failed.stderr


@pytest.mark.parametrize("success,exhausted,want,miss", [
    ("i", "-1", b"4", b"-1"),
    ("1.25", "-1", b"1.25", b"-1"),
    ("i, n", "-1, n", b"(4, 3)", b"(-1, 17)"),
])
def test_inline_loop_returns_to_caller(launch, success, exhausted, want, miss):
    source = f"""\
import sys
def choose(n):
    for i in (x*x for x in range(5)):
        if i >= n:
            return {success}
    return {exhausted}
def wrapper(n):
    return choose(n)
print(wrapper(int(sys.argv[1])))
"""
    for n, expected in [(3, want), (17, miss)]:
        p = launch(source, n, bare=n == 17)
        assert p.returncode == 0 and p.stdout.strip() == expected, p.stderr
        assert (b"mode=native-run" if n == 17 else b"mode=native-cold") in p.stderr


TUPLE_TOTAL = """\
import sys
def reduce_values(n, mode):
    total = 0
    for i in range(n):
        total += hash((i, mode))
    return total
print(reduce_values(int(sys.argv[1]), int(sys.argv[2])))
"""
TUPLE_STREAM = """\
import sys
def collect(n, base):
    out = []
    for i in range(n):
        if i % 3 == 1:
            out.append((base, -i))
        else:
            out.append((i, base))
    return len(out), hash(tuple(out))
print(collect(int(sys.argv[1]), int(sys.argv[2])))
"""
TUPLE_KEYS = """\
import sys
def select(rows, keys):
    total = 0
    for row in rows:
        projected = tuple(row[i] for i in keys)
        total += hash(projected)
    return total
rows = [tuple(range(i, i+7)) for i in range(-5,9)]
keys = [1, int(sys.argv[1]), -1, 0]
print(select(rows * int(sys.argv[2]), keys))
"""


@pytest.mark.parametrize("source", [TUPLE_TOTAL, TUPLE_STREAM,
    TUPLE_STREAM.replace("(base, -i)", "base").replace("(i, base)", "i"),
])
def test_native_tuple_order_and_signed_boundaries(launch, source):
    import sys

    for i, args in enumerate([(0, -1), (1, 0), (100, 3), (23, -5), (18, (1 << 61) - 1),
                              (9, -(1 << 61)), (25, (1 << 63) - 1), (4, -(1 << 63))]):
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
        p = launch(source, *args, bare=bool(i))
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("expr", ["(n, -1, True)", "tuple([n, 0, n])", "tuple(range(n))"])
def test_native_tuple_hash_exact_fields(launch, expr):
    source = f"import sys\nn = int(sys.argv[1])\nprint(hash({expr}))"
    for i, n in enumerate([0, -3, 17]):
        value = {"(n, -1, True)": (n, -1, True), "tuple([n, 0, n])": (n, 0, n),
                 "tuple(range(n))": tuple(range(n))}[expr]
        p = launch(source, n, bare=bool(i))
        assert p.returncode == 0 and p.stdout.strip() == str(hash(value)).encode(), p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


ROW_PERIOD = """\
import sys
def project(lines, start, stride):
    acc = 0
    for line in lines:
        items = tuple(x for x in line[start::stride])
        acc += hash(items)
    return acc
blocks = [list(range(-j, j+1)) for j in range(int(sys.argv[1]))]
print(project(blocks * int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])))
"""


def test_row_period_preserves_skipped_errors_and_recovery(launch):
    import sys

    for args, mode in [
        ((5, 9, -4, 2), b"mode=native-cold"),
        ((0, 10, 0, 0), b"mode=native-run"),
        ((7, 0, 0, 0), b"mode=native-run"),
        ((4, -8, 0, 0), b"mode=native-run"),
        ((3, 2, 0, 0), b"native_plan=guard-fallback"),
        ((8, 19, -1, -2), b"mode=native-run"),
    ]:
        expected = subprocess.run([sys.executable, "-c", ROW_PERIOD, *map(str, args)], capture_output=True)
        p = launch(ROW_PERIOD, *args, bare=mode == b"mode=native-run")
        assert p.returncode == expected.returncode and p.stdout == expected.stdout, p.stderr
        assert mode in p.stderr
        if expected.returncode:
            assert not p.stdout and p.stderr.count(b"ValueError: slice step cannot be zero") == 1


def test_row_period_preserves_each_write_to_indices(launch):
    import sys

    # A five-position update cycle crosses the fourteen-row boundary.
    source = TUPLE_KEYS.replace("        projected =", "        keys[0] = (keys[0] + 1) % 5\n        projected =")
    for i, args in enumerate([(1, 1), (-4, 0), (3, 5)]):
        expected = subprocess.check_output([sys.executable, "-c", source, *map(str, args)])
        p = launch(source, *args, bare=bool(i))
        assert not p.returncode and p.stdout == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("before,after,fold", [
    ("rows * int(sys.argv[2])", "int(sys.argv[2]) * rows", True),
    ("row[i]", "row[i] - 2", True),
    ("row[i]", "row[i] + keys[0]", True),
    ("row[i]", "row[i] + previous", False),
    ("tuple(row[i] for i in keys)", "tuple(previous)", False),
    ("row[i]", "row[keys.pop()]", False),
    ("rows * int(sys.argv[2])", "rows", False),
    ("projected = tuple", "keys[0] = 1\n        projected = tuple", False),
    ("projected = tuple", "keys = keys[::-1]\n        projected = tuple", False),
    ("projected = tuple", "if row[0]: continue\n        projected = tuple", False),
    ("projected = tuple", "other = projected\n        projected = tuple", False),
    ("projected = tuple", "row.append(1)\n        projected = tuple", False),
    ("projected = tuple", "other = transform(row)\n        projected = tuple", False),
    ("projected = tuple", "other = (x for x in keys)\n        projected = tuple", False),
])
def test_row_period_requires_a_stable_summand(before, after, fold):
    import ast
    from recompyler._native_driver import ROW_INTRINSICS
    from recompyler._native_hashes import normalize

    source = TUPLE_KEYS.replace(before, after)
    assert source != TUPLE_KEYS
    original = ast.parse(source)
    saved = ast.dump(original, include_attributes=True)
    tree = normalize(original)
    assert tree is not None and ast.dump(original, include_attributes=True) == saved
    calls = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id in ROW_INTRINSICS}
    assert calls == (set(ROW_INTRINSICS) if fold else set())


def test_tuple_total_replays_bad_index_without_prior_output(launch):
    import sys

    for n, count, mode in [(-7, 12, b"mode=native-cold"), (7, 1, b"native_plan=guard-fallback"),
                           (-8, 2, b"native_plan=guard-fallback"), (6, 0, b"mode=native-run"),
                           (-1, 5, b"mode=native-run")]:
        expected = subprocess.run([sys.executable, "-c", TUPLE_KEYS, str(n), str(count)], capture_output=True)
        p = launch(TUPLE_KEYS, n, count, bare=mode == b"mode=native-run")
        assert p.returncode == expected.returncode and p.stdout == expected.stdout, p.stderr
        assert mode in p.stderr
        if expected.returncode:
            assert p.stderr.count(b"IndexError:") == 1 and not p.stdout


def test_tuple_total_does_not_reinterpret_other_returns(launch):
    source = TUPLE_TOTAL.replace("        total +=", "        if i == 0:\n            return (3, 5)\n        total +=")
    for n, want in [(2, b"(3, 5)"), (0, b"0")]:
        p = launch(source, n, 1)
        assert p.returncode == 0 and p.stdout.strip() == want, p.stderr


@pytest.mark.parametrize("expr", ["[x, 1]", "(1, 2.5)", "tuple([1.0, 2.0])", "str(x)", "sys.argv[1]",
                                  "bytes(range(3))", "([x],)", "object()", "(None, x)"])
def test_native_tuple_hash_declines_other_kinds(expr):
    assert plan(f"import sys\nx = int(sys.argv[1])\nprint(hash({expr}))") is None


@pytest.mark.parametrize("source", [
    TUPLE_STREAM.replace("out = []", "out = []\n    alias = out"),
    TUPLE_STREAM.replace("out = []", "out = []\n    out.append(*[])"),
    TUPLE_STREAM.replace("return len(out)", "out.reverse()\n    return len(out)"),
    TUPLE_STREAM.replace("return len(out)", "return out[0]"),
    TUPLE_STREAM.replace("out = []", "out = []\n    hash = len"),
    TUPLE_STREAM.replace("out = []", "out = []\n    tuple = list"),
    TUPLE_STREAM.replace("out = []", "out = []\n    len = sum"),
    TUPLE_STREAM.replace("collect(n, base)", "collect(n, base=1)"),
    TUPLE_TOTAL.replace("total = 0", "total = 1"),
    TUPLE_TOTAL.replace("total = 0", "total = 0.0"),
    TUPLE_TOTAL.replace("total +=", "other = total\n        total +="),
    TUPLE_TOTAL.replace("total +=", "if mode: return (7, 1)\n        total +="),
    TUPLE_TOTAL.replace("print(reduce_values", "alias = reduce_values\nprint(reduce_values"),
])
def test_tuple_stream_rejects_unproven_uses(source):
    import ast
    from recompyler._native_hashes import normalize

    assert normalize(ast.parse(source)) is None


CYCLIC_OUTPUT = """\
import sys
def total(first, second):
    value = 0
    for x, y in zip(first, second):
        value += x * y
    return value
a = [2, -3, 4] * 3
b = [float(sys.argv[1]), 0.25] * 4
c = [1.5, -3.25] * int(sys.argv[2])
runs = [(a, b), (a, c), (a, a)]
for step in range(8):
    left, right = runs[step % 3]
    print(total(left, right))
"""


@pytest.mark.parametrize("count", [3, 4, 8, 19, 301, 520, 1703])
def test_cyclic_output_keeps_live_arguments_and_partial_periods(launch, count):
    import sys

    source = CYCLIC_OUTPUT.replace("range(8)", f"range({count})")
    for i, args in enumerate([("1.125", "3"), ("-3.5", "1"), ("0.25", "9")]):
        expected = subprocess.check_output([sys.executable, "-c", source, *args])
        p = launch(source, *args, bare=bool(i))
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("source,good,bad", [
    (CYCLIC_OUTPUT.split("runs =")[0] + "print(total(a,b))\nprint(total(a,c))", (1.125, 3), (-9.5, 0)),
    (CYCLIC_OUTPUT, (1.125, 3), (-9.5, -1)),
    (CYCLIC_OUTPUT.replace("range(8)", "range(7500)"), (0.25, 3), (1e45, 3)),
    (CYCLIC_OUTPUT.replace("x * y", "x / y").replace("1.5,", "float(sys.argv[3]),"),
     (1.125, 3, 1.0), (-9.5, 1, 0.0)),
])
def test_independent_reductions_replay_only_once(launch, source, good, bad):
    import sys

    for args, mode in [(good, b"mode=native-cold"), (bad, b"native_plan=guard-fallback"),
                       (good, b"mode=native-run")]:
        expected = subprocess.run([sys.executable, "-c", source, *map(str, args)], capture_output=True)
        p = launch(source, *args, bare=mode == b"mode=native-run")
        assert p.returncode == expected.returncode and p.stdout == expected.stdout, p.stderr
        assert mode in p.stderr
        if p.returncode:
            assert p.stderr.count(b"ZeroDivisionError:") == 1


@pytest.mark.parametrize("before,after", [
    ("value = 0", "first.append(1)\n    value = 0"),
    ("value = 0", "first[0] = 10\n    value = 0"),
    ("value = 0", "alias = first\n    alias += second\n    value = 0"),
    ("value = 0", "print(123)\n    value = 0"),
    ("value = 0", "value = step"),
    ("value = 0", "value = len(runs)"),
    ("x * y", "x * y + float(sys.argv[1])"),
    ("a = [2, -3, 4] * 3", "a = iter([1, 2, 3])"),
    ("a = [2, -3, 4] * 3", "a = [[1], [2]]"),
    ("(a, b)", "(a, b, c)"),
    ("(a, b)", "(a, c.copy())"),
    ("step % 3", "step % 4"),
    ("step % 3", "step % 2"),
    ("step % 3", "step % True"),
    ("range(8)", "range(0)"),
    ("range(8)", "range(2)"),
    ("range(8)", "range(65536)"),
    ("for step in", "range = list\nfor step in"),
    ("left, right =", "step, right ="),
    ("left, right =", "left, left ="),
    ("left, right =", "runs, right ="),
    ("total(left, right)", "total(a, right)"),
    ("print(total(left, right))", "print(total(left, right), flush=True)"),
])
def test_cyclic_output_declines_unstable_observations(before, after):
    source = CYCLIC_OUTPUT.replace(before, after)
    assert source != CYCLIC_OUTPUT
    try:
        payload = plan(source)
    except ValueError:
        payload = None
    assert payload is None


@pytest.mark.parametrize("bounds,body", [
    ("n", "total += xs[i]"),
    ("n", "if i == 1:\n            continue\n        total += xs[i]"),
    ("n - 1, -1, -1", "total += xs[i]"),
    ("0, n, 2", "total = xs[i]"),
])
def test_indexed_numeric_loop_preserves_seed_and_late_float(launch, bounds, body):
    import sys

    source = f"""import sys
def measure(xs, n):
    total = 0
    for i in range({bounds}):
        {body}
    return total

data = [9007199254740993, -9007199254740992, -0.5, 1, 2]
print(measure(data, int(sys.argv[1])))
"""
    for j, n in enumerate((0, 1, 2, 3, 5, -1, 7, 4)):
        ref = subprocess.run([sys.executable, "-I", "-S", "-c", source, str(n)], capture_output=True)
        warm = j and not ref.returncode
        p = launch(source, n, bare=bool(warm))
        assert (p.returncode, p.stdout) == (ref.returncode, ref.stdout), p.stderr
        if ref.returncode:
            assert p.stderr.count(b"IndexError:") == 1 and b"native_plan=guard-fallback" in p.stderr
        else:
            assert (b"mode=native-run" if warm else b"mode=native-cold") in p.stderr


COLLECTED = """import sys
first = [i - 3 for i in range(9)]
second = [n if k % 2 else n * 0.5 for k, n in enumerate(first)]
third = second.copy()
third[-2] = float(sys.argv[1])

class Math:
    def combine(self, a, b):
        acc = 0
        for x, y in zip(a, b):
            acc += x * y
        return acc

apply = Math().combine
table = [(first, first), (first, third), (second, first)]
results = []
for j in range(8):
    row = table[j % len(table)]
    results.append(apply(row[0], row[-1]))
print(results)
"""


@pytest.mark.parametrize("count", [3, 4, 5, 6, 8, 19])
def test_collected_cycle_keeps_numeric_types_and_dynamic_inputs(launch, count):
    import sys

    source = COLLECTED.replace("range(8)", f"range({count})")
    for i, value in enumerate(("1.25", "-7.5", "-0.0")):
        expected = subprocess.check_output([sys.executable, "-I", "-S", "-c", source, value])
        p = launch(source, value, bare=bool(i))
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("formula,rows", [
    ("for i in range(len(a)):\n            acc += a[i] * b[i]",
     "(first, third), (third, second)"),
    ("for y in b:\n            acc += a * y",
     "(2, first), (float(sys.argv[1]), third), (0.25, second)"),
])
def test_collected_cycle_typed_arguments(launch, formula, rows):
    import sys

    source = COLLECTED.replace("for x, y in zip(a, b):\n            acc += x * y", formula)
    source = source.replace("(first, first), (first, third), (second, first)", rows)
    for i, value in enumerate(("3.5", "-11.25", "-0.0")):
        expected = subprocess.check_output([sys.executable, "-I", "-S", "-c", source, value])
        p = launch(source, value, bare=bool(i))
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


def test_collected_cycle_replays_only_the_original_error(launch):
    import sys

    source = COLLECTED.replace("i - 3", "i + 1").replace("x * y", "x / y")
    for value, mode in (("2.5", b"mode=native-cold"), ("0", b"native_plan=guard-fallback"),
                        ("-1.25", b"mode=native-run")):
        expected = subprocess.run([sys.executable, "-I", "-S", "-c", source, value], capture_output=True)
        p = launch(source, value, bare=mode == b"mode=native-run")
        assert p.returncode == expected.returncode and p.stdout == expected.stdout, p.stderr
        assert mode in p.stderr
        if p.returncode:
            assert not p.stdout and p.stderr.count(b"ZeroDivisionError:") == 1


REPEATED_SAMPLES = """\
import sys
class Sample:
    def __init__(self, active, reading):
        self.valid = active
        self.value = reading
def scan(samples, limit):
    return any(s.valid and s.value > limit for s in samples if s)
data = [Sample(True, -1), None, Sample(False, object()), Sample(True, 0.25)] * 23
data.append(Sample(True, 9))
print(scan(data, int(sys.argv[1])))
"""


@pytest.mark.parametrize("predicate", [
    "any(s.valid and s.value > limit for s in samples if s)",
    "all(not s.valid or s.value <= limit for s in samples if s)",
])
def test_repeated_record_threshold_stays_live(launch, predicate):
    import sys

    source = REPEATED_SAMPLES.replace("any(s.valid and s.value > limit for s in samples if s)", predicate)
    for i, n in enumerate([9, -2, 0, 1, 10]):
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        p = launch(source, n, bare=bool(i))
        assert p.returncode == 0 and p.stdout == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


def test_repeated_record_keeps_exact_integer_boundaries(launch):
    source = REPEATED_SAMPLES.replace("True, -1", "True, 2**53").replace("s.value > limit", "s.value == limit")
    for i, (n, expected) in enumerate([(2**53, b"True"), (2**53+1, b"False"), (2**53-1, b"False")]):
        p = launch(source, n, bare=bool(i))
        assert p.returncode == 0 and p.stdout.strip() == expected, p.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("before,after", [
    ("False, object()", "True, object()"),
    ("False, object()", "False, 1 // 0"),
    ("if s)", ")"),
    ("* 23", "* 0"),
    ("* 23", "* -1"),
    ("True, 9", "True, 9007199254740993"),
    ("True, 9", "True, 2**1024"),
    ("s.value > limit", "s.value + 1 > limit"),
    ("self.value = reading", "self.value = reading\n        print(active)"),
    ("data.append", "alias = data\ndata.append"),
    ("print(scan(", "print(len(data), scan("),
    ("scan(data, int(sys.argv[1]))", "scan(data, data)"),
])
def test_repeated_record_scan_rejects_unproven_inputs(before, after):
    changed = REPEATED_SAMPLES.replace(before, after)
    assert changed != REPEATED_SAMPLES
    assert plan(changed) is None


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


@pytest.mark.parametrize("helper", [
    "ST_NATIVE_REPEAT", "ST_HELPER_LOCAL_INSERT", "ST_HELPER_LOCAL_REVERSE_PREFIX",
])
def test_native_slot_packing_retains_edit_inputs(helper):
    from recompyler import _stencil_compile as st
    from recompyler._stencil_dependencies import _pack_native_slots

    # Slot 11 stays live over a dead write to 12. Its only use is the
    # helper's third operand, which looks like an ordinary destination.
    source = 48 if helper == "ST_NATIVE_REPEAT" else 0
    rows = [(st.ST_CONST_I64, 0, 0, 88, 13, 0),
            (st.ST_CONST_I64, 0, 0, 96, 5, 0),
            (st.ST_CALL_HELPER, 24, source, 88, getattr(st, helper), 0),
            (st.ST_RET_I64, 32, 0, 0, 0, 0)]
    assert _pack_native_slots((), rows, (3, 6), 6, retry=False) is None
    _, size, packed, owners = _pack_native_slots((), rows, (3, 6), 7)
    assert size == 7 and owners == (1, 3)
    assert packed[0][3] == packed[2][3] != packed[1][3]
    assert packed[3][1] == packed[2][1] + 8

    # One scalar word suffices only if the edit consumes 13 before
    # the write of 5. A jump ends the block and forbids that delay.
    _, size, packed, owners = _pack_native_slots((), rows, (3, 6), 6)
    assert size == 6 and owners == (1, 3)
    assert [row[0] for row in packed] == [st.ST_CONST_I64, st.ST_CALL_HELPER, st.ST_CONST_I64, st.ST_RET_I64]
    assert [row[4] for row in packed[:3]] == [13, getattr(st, helper), 5]
    assert packed[0][3] == packed[1][3] == packed[2][3]
    rows.insert(2, (st.ST_JMP, 0, 0, 0, 0, 3))
    assert _pack_native_slots((), rows, (3, 6), 6) is None


def test_native_slot_packing_reuses_dead_input_for_pop_result():
    from recompyler import _stencil_compile as st
    from recompyler._stencil_dependencies import _pack_native_slots

    # Copy, reverse and clear retain the owners. A later pop defines
    # a fresh scalar so its result can reuse a previously dead word.
    rows = [(st.ST_CONST_I64, 0, 0, 96, -1, 0),
            (st.ST_CALL_HELPER, 48, 24, 0, st.ST_HELPER_LOCAL_COPY, 0),
            (st.ST_CALL_HELPER, 24, 0, 0, st.ST_HELPER_LOCAL_CLEAR, 0),
            (st.ST_CALL_HELPER, 48, 0, 0, st.ST_HELPER_LOCAL_REVERSE, 0),
            (st.ST_CONST_I64, 0, 0, 88, 123, 0),
            (st.ST_CALL_HELPER, 48, 96, 104, st.ST_HELPER_LOCAL_POP, 0),
            (st.ST_RET_I64, 104, 0, 0, 0, 0)]
    assert _pack_native_slots((), rows, (3, 6), 6) is None
    _, count, packed, owners = _pack_native_slots((), rows, (3, 6), 7)
    assert count == 7 and owners == (1, 3)
    assert packed[1][1:3] == (24, 8)
    assert packed[0][3] == packed[5][2] != packed[5][3]
    assert packed[4][3] == packed[5][3] == packed[6][1]


def test_cyclic_output_slot_packing_preserves_order_and_overflow(launch):
    import sys

    source = """\
import sys
def combine(p, q):
    acc = 0
    for x, y in zip(p, q):
        acc += (x + y) * y
    return acc
a = [int(sys.argv[1]), 1, -2] * 4
b = [1.0, 1.0, 1.0, 1.0, 1.0] * 2
c = [1e16, 1, -1e16, 0.25] * 3
table = [(c, b), (a, b), (b, c), (a, a), (c, a), (a, c)]
for i in range(23):
    p, q = table[i % 6]
    print(combine(p, q))
"""
    for n, mode in [(7, b"mode=native-cold"), (2**30, b"native_plan=guard-fallback"),
                    (-8, b"mode=native-run")]:
        expected = subprocess.check_output([sys.executable, "-c", source, str(n)])
        result = launch(source, n, bare=n == -8)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert mode in result.stderr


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


@pytest.mark.parametrize("seed,first,width", [
    ("", 1.25, 1), (", []", 1.25, 1), (", [2, -0.0, 0.5, -3]", 2.0, 5),
])
def test_native_array_literal_owns_typed_storage(launch, seed, first, width):
    source = f"""from array import array
import sys
def run(n):
    a = array('d'{seed})
    a.append(1.25)
    b = n * a
    a[-1] = 4.0
    return len(b), b[0], b[-1], a[-1]
print(run(int(sys.argv[1])))
"""
    for bare, n in [(False, 3), (True, 1)]:
        p = launch(source, n, bare=bare)
        assert p.returncode == 0 and p.stdout.strip() == str((width * n, first, 1.25, 4.0)).encode(), p.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in p.stderr


@pytest.mark.parametrize("values", [
    [7, -3, 0, 11, 2] * 8 + [-9],
    [0.0, -1.5, 3.25, -0.0] * 11 + [-2.0],
    [True, False, False] * 16,
    [-6, -8, 0, 1, -17, 9] * 25 + [4, 5, 6, 7],
])
def test_long_literal_column(launch, values):
    source = f"""def collect():
    xs = {values!r}
    ys = xs * 2
    xs[0] = xs[-1]
    return len(ys), ys[0], ys[-1], xs[0]
print(collect())
"""
    want = repr((2 * len(values), values[0], values[-1], values[-1])).encode()
    for bare in (False, True):
        result = launch(source, bare=bare)
        assert result.returncode == 0 and result.stdout.strip() == want, result.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


def test_long_literal_column_array_conversion(launch):
    values = [True, -3, -0.0, 0.5] * 9 + [9007199254740993]
    source = f"""import array
def read():
    xs = array.array('d', {values!r})
    return xs[0], xs[1], xs[2], xs[-1]
print(read())
"""
    for bare in (False, True):
        result = launch(source, bare=bare)
        assert result.returncode == 0 and result.stdout.strip() == b"(1.0, -3.0, -0.0, 9007199254740992.0)"
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("tag,values", [
    ("q", list(range(-311, -57))),
    ("d", [n / 16 for n in range(-126, 145)]),
])
def test_long_literal_column_array_sum(launch, tag, values):
    source = f"""import sys
from array import array
def check(n):
    xs = array({tag!r}, {values!r})
    return len(xs), xs[n], xs[-1], sum(xs)
print(check(int(sys.argv[1])))
"""
    for bare, index in ((False, -1), (True, 0), (True, 103)):
        result = launch(source, index, bare=bare)
        expected = len(values), values[index], values[-1], sum(values)
        assert result.returncode == 0 and result.stdout.strip() == repr(expected).encode(), result.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


def test_long_literal_column_raising_operand(launch):
    values = ", ".join(["2"] * 35 + ["1 // n", "3"])
    source = f"""import sys
def collect(n):
    xs = [{values}]
    return len(xs)
print(collect(int(sys.argv[1])))
"""
    for _ in range(2):
        result = launch(source, 0)
        assert result.returncode and not result.stdout
        assert result.stderr.count(b"ZeroDivisionError:") == 1
        assert b"mode=native-" not in result.stderr


@pytest.mark.parametrize("values", [
    [(-1)**k * (1000 + k) for k in range(253)],
    [-0.0, 0.0, 0.0, -0.0] * 42 + [0.125 * k for k in range(95)],
    [True] + [False] * 170 + [True, False] * 43,
])
def test_long_literal_column_replay_and_reuse(launch, values):
    source = f"""import sys
def select(n):
    xs = {values!r}
    alias = xs
    before = xs[n]
    xs[n] = xs[0]
    return before, alias[n], xs[-1], len(xs)
print(select(int(sys.argv[1])))
"""
    for i, index in enumerate((1, len(values), -1, 0, -len(values), len(values) - 2)):
        fallback = index == len(values)
        result = launch(source, index, bare=bool(i and not fallback))
        if fallback:
            assert result.returncode and not result.stdout
            assert result.stderr.count(b"IndexError:") == 1
            assert b"mode=native-" not in result.stderr
            continue
        want = values.copy()
        want[index] = values[0]
        assert result.returncode == 0 and result.stdout.strip() == repr(
            (values[index], want[index], want[-1], len(values))).encode(), result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("wrapper", ["xs", "list(xs)", "tuple(xs)"])
def test_closed_callback_rebinds_column_without_changing_seed(launch, wrapper):
    import sys
    source = f"""import sys
def combine(entry):
    i, samples = entry
    total = 0
    for j, sample in enumerate(samples):
        total += (i - j + 0.5) * sample
    return total

def visit(fn, xs):
    return [fn((i, xs)) for i in range(len({wrapper}))]

def repeat(n):
    data = [4, 0, -5, 3]
    initial = data
    for _ in range(n):
        data = visit(combine, data)
    return initial, data
print(repeat(int(sys.argv[1])))
"""
    for i, trips in enumerate((0, 1, 4, -1)):
        expected = subprocess.check_output([sys.executable, "-I", "-S", "-c", source, str(trips)])
        result = launch(source, trips, bare=bool(i))
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if i else b"mode=native-cold") in result.stderr


def test_closed_callback_failure_replays_once_and_recovers(launch):
    source = """import sys
def inverse(x):
    return 12 // x
def apply(action, value):
    return action(value)
def visit(callback, n):
    return [apply(callback, x) for x in range(3, n, -1)]
print(visit(inverse, int(sys.argv[1])))
"""
    assert b"mode=native-cold" in launch(source, 0).stderr
    failed = launch(source, -1)
    assert failed.returncode and not failed.stdout
    assert failed.stderr.count(b"ZeroDivisionError:") == 1
    assert b"native_plan=guard-fallback" in failed.stderr
    recovered = launch(source, 0, bare=True)
    assert recovered.stdout.strip() == b"[4, 6, 12]" and b"mode=native-run" in recovered.stderr


def test_native_array_evaluated_literal(launch):
    source = """import array
import sys
def run(n):
    values = array.array('d', [n, n+1, n-1, -0.0])
    indices = array.array('q', [n, -n])
    return values[0], values[1], values[2], values[3], indices[-1]
print(run(int(sys.argv[1])))
"""
    for bare, n in [(False, 4), (True, 9007199254740993)]:
        p = launch(source, n, bare=bare)
        expected = (float(n), float(n + 1), float(n - 1), -0.0, -n)
        assert p.returncode == 0 and p.stdout.strip() == str(expected).encode(), p.stderr
        assert b"mode=native-" in p.stderr


def test_native_array_repeated_seed(launch):
    source = """from array import array
import sys
def run(n):
    x = array("q", [2, -4, 6] * n)
    y = array("d", n * [-0.25, 1.0])
    x.append(5)
    y.append(1.5)
    return len(x), len(y), sum(x), sum(y)
print(run(int(sys.argv[1])))
"""
    for i, n in enumerate([3, -1, 0, 205]):
        p = launch(source, n, bare=bool(i))
        k = max(0, n)
        expected = (3 * k + 1, 2 * k + 1, 4 * k + 5, 0.75 * k + 1.5)
        assert p.returncode == 0 and p.stdout.strip() == str(expected).encode(), p.stderr
        assert b"mode=native-" in p.stderr


def test_native_array_literal_replays_once(launch):
    source = """import array
import sys
def run(n):
    a = array.array('d', [-1, 1.0 / n])
    return a[-1].hex()
print(run(int(sys.argv[1])))
"""
    cold = launch(source, 4)
    assert cold.stdout.strip() == (0.25).hex().encode() and b"mode=native-cold" in cold.stderr
    failed = launch(source, 0)
    assert failed.returncode and not failed.stdout and failed.stderr.count(b"ZeroDivisionError:") == 1
    assert b"native_plan=guard-fallback" in failed.stderr
    warm = launch(source, -2, bare=True)
    assert warm.stdout.strip() == (-0.5).hex().encode() and b"mode=native-run" in warm.stderr


@pytest.mark.parametrize("expr", [
    "array.array('q', source)", "array.array('d', [1] * n)", "array.array('q', [1.0] * n)",
    "array.array('b', [1] * n)", "array.array('q', (v := [1] * n))", "array('q', [1] * n)",
    "array.array('q', [1, 2.5])", "array.array('d', (v := [1.5, 2.0]))",
    "array.array('i')", "array.array('d', [*source])", "array.array('q', [1.0])",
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


SNAPSHOT_LOOP = "rows = []\n    for i in starts:\n        rows.append(data[i:i+width:step])"
SNAPSHOT_ROWS = f"""import sys
def collect(data, starts, width, step):
    {SNAPSHOT_LOOP}
    data[1] = -7
    rows[0][0] = 93
    return rows[0][0], rows[1][0], len(rows[-1]), data[1]
print(collect(list(range(12)), [1, 1, 9], int(sys.argv[1]), int(sys.argv[2])))
"""


@pytest.mark.parametrize("build", [
    SNAPSHOT_LOOP,
    "rows = [data[i:i+width:step] for i in starts]",
])
def test_native_slice_rows_keep_independent_copies(launch, build):
    source = SNAPSHOT_ROWS.replace(SNAPSHOT_LOOP, build)
    for j, (width, step) in enumerate([(5, 1), (9, 2), (-1, -1), (-20, -3)]):
        last = len(list(range(12))[9:9 + width:step])
        p = launch(source, width, step, bare=bool(j))
        assert p.returncode == 0 and p.stdout.strip() == str((93, 1, last, -7)).encode(), p.stderr
        assert (b"mode=native-run" if j else b"mode=native-cold") in p.stderr


def test_native_slice_rows_keep_empty_ordinals(launch):
    source = """def f(data):
    rows = []
    for start in [3, 1, 5, 4]:
        rows.append(data[start:3])
    rows[0].append(11)
    rows[2].append(12)
    return rows[0][0], rows[1][1], rows[2][0], len(rows[3])
print(f([6, 7, 8, 9]))
"""
    p = launch(source)
    assert p.returncode == 0 and p.stdout.strip() == b"(11, 8, 12, 0)", p.stderr
    assert b"mode=native-cold" in p.stderr


def test_native_slice_rows_recover_after_bounds_failure(launch):
    cold = launch(SNAPSHOT_ROWS, 5, 1)
    assert b"mode=native-cold" in cold.stderr
    for width, step, error in [(0, 1, b"IndexError:"), (2, 0, b"ValueError:")]:
        p = launch(SNAPSHOT_ROWS, width, step)
        assert p.returncode and not p.stdout and p.stderr.count(error) == 1
        assert b"native_plan=guard-fallback" in p.stderr
    warm = launch(SNAPSHOT_ROWS, 3, 2, bare=True)
    assert warm.stdout.strip() == b"(93, 1, 2, -7)" and b"mode=native-run" in warm.stderr


@pytest.mark.parametrize("statement", [
    "x = data[1:]\n    rows.append(x)\n    rows.append(x)",
    "rows.append(data)\n    rows.append(data)",
    "rows.append(data[:])\n    rows.append(rows[0])",
    "rows.append(data[:])\n    rows.append(rows[0][:])",
    "rows.append(reversed(data))",
    "rows.append(tuple(data[:]))",
    "rows.append(data[:])\n    rows.append(tuple(data)[:])",
])
def test_decline_nonfresh_or_incompatible_slice_rows(statement):
    assert plan(f"def f(data):\n    rows = []\n    {statement}\n    return len(rows)\nprint(f([1,2,3]))") is None


def test_slice_rows_keep_container_semantics():
    source = """def f(data):
    rows = [data[i:] for i in range(3)]
    return rows
print(f(tuple(range(8))))
"""
    assert plan(source)
    assert plan(source.replace("return rows", "rows[0][0] = 8\n    return rows")) is None
    array = source.replace("tuple(range(8))", "array('q', [i for i in range(8)])")
    assert plan("from array import array\n" + array) is None


@pytest.mark.parametrize("setup,scan,observe", [
    ("xs = [token, [], other, None, False, 0] * 13",
     "def count(xs, key):\n    n = 0\n    for x in xs:\n        if x is key:\n            n += 1\n    return n",
     "value = count(xs, other)\nprint(value)"),
    ("xs = [token, alias, {}, other, False, 0] * 7\nys = 9 * [alias, token, {}, other, 0, False]",
     "def count(xs, ys):\n    n = 0\n    for x, y in zip(xs, ys):\n        n += x is not y\n    return n",
     "print(count(xs, ys))"),
    ("xs = [token, None, False, 0] * 18\nweights = (3, other, -5, 256) * 17",
     "def tally(xs, ys):\n    n = 0\n    for x, y in zip(xs, ys):\n        if None is not x:\n            n += y\n    return n",
     "print(tally(xs, weights))"),
    ("table = {'red': token, 'blue': other}\norder = 3 * ['blue', 'red', 'red']",
     "def gather(t, keys):\n    return [t[k] for k in keys]",
     "picked = gather(table, order)\nprint((len(picked), picked[0] is other, picked[-1] is alias))"),
    ("xs = [token, other, None, {}] * 7\nys = [False, None, other] * 8",
     "def pick(xs, ys):\n    return [x for x, y in zip(xs, ys) if y is not None]",
     "out = []\nfor j in range(3):\n    picked = pick(xs, ys)\n    out.append((len(picked), picked[0] is alias))\nprint(out)"),
    ("items = [None, 0.5, other, -6, alias] * 8",
     "def pick(xs):\n    return [x for x in xs if x is not None]",
     "value = pick(items)\nprint((len(value), value[-6] is other, value[7] is alias))"),
    ("items = [257, other, -0.0, True] * 9\nkeys = [-35, 5, 8, -1] * 5",
     "def pick(xs, indices):\n    return [xs[i] for i in indices]",
     "value = pick(items, keys)\nprint((len(value), value[-20] is other, value[15] is True))"),
    ("items = [None, alias, 0.5, other] * 7",
     "def pick(xs, key):\n    n = -9\n    for x in xs:\n        n += x is key\n    return n",
     "print(pick(items, token))"),
    ("items = [None, alias, other] * 7",
     "def pick(xs, start):\n    last = start\n    for x in xs:\n        if x is not None:\n            last = x\n    return last",
     "value = pick(items, token)\nprint((value is items[-4], len(items)))"),
    ("items = [None, alias, other] * 7",
     "def pick(xs, ys):\n    return [ys[8] for x in xs if x is not None]",
     "value = pick(items, items)\nprint((value[5] is other, len(value), value[-1] is items[20]))"),
    ("edge = -1048577\nitems = [edge, None, True, 1, False, 0, -6, -7, -8] * 3",
     "def pick(xs):\n    return [x for x in xs if x is not None]",
     "value = pick(items)\nprint((len(value), value[0] is edge, value[1] is True, value[2] is True, value[4] is False))"),
])
def test_private_reference_scan(launch, setup, scan, observe):
    import sys
    source = "token = object()\nalias = token\nother = []\n" + "\n".join([setup, scan, observe])
    expected = subprocess.check_output([sys.executable, "-I", "-S", "-c", source])
    for bare in (False, True):
        result = launch(source, bare=bare)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("source, index", [
    ("[None, None] * 7", "3"),
    ("[None, token] * 7", "7"),
    ("[token, None] * 7", "-8"),
])
def test_periodic_reference_index_error(launch, source, index):
    program = f"""token = object()
items = {source}
def pick(xs):
    return [x for x in xs if x is not None]
value = pick(items)
print((len(value), value[{index}] is token))
"""
    for expected in (b"native_plan=saved", b"native_plan=guard-fallback"):
        result = launch(program)
        assert result.returncode == 1 and not result.stdout
        assert result.stderr.count(b"IndexError: list index out of range") == 1
        assert expected in result.stderr


@pytest.mark.parametrize("source_rows,observe", [
    ("[Wrap(pool[i % 4]) for i in range(20)] * 3", "item.link"),
    ("[Wrap(item) for item in source[::-2]] * 3", "item.link.link"),
    ("[[item.link] for item in source[1::3]] * 4", "item[-1]"),
    ("[cls(pool[i]) for i, cls in enumerate(family)] * 9", "item.link"),
])
def test_private_record_projection(launch, source_rows, observe):
    import sys
    source = f"""class Wrap:
    __slots__ = ('link',)
    def __init__(self, x):
        self.link = x

token = object()
pool = (False, token, None, [])
source = [Wrap(pool[k % 4]) for k in range(16)] * 3
family = [type('Child' + str(j), (Wrap,), {{}}) for j in range(4)]
values = {source_rows}
def read(items):
    return [{observe} for item in items if {observe} is not None]

selected = read(values)
print((len(selected), selected[0] is False, selected[1] is token, selected[-1] is False))
"""
    expected = subprocess.check_output([sys.executable, "-I", "-S", "-c", source])
    for bare in (False, True):
        result = launch(source, bare=bare)
        assert result.returncode == 0 and result.stdout == expected, result.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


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
    "import collections, sys\nprint('output',collections.deque(sys.argv)[1])\n",
    "import hashlib, sys\nprint('output',sys.argv[1])\n",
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


@pytest.mark.parametrize("numbers, seed, copies", [
    ("1, 2, None, 2**90", 0, 48),
    ("-5, None, 2**87", 13, 1800),
    ("-123456789012345678901234, None, 45", -91, 1),
    ("1073741824, -1073741825, 0", -9, 7),
    ("-100000000000000000000000, 99999999999999999999999", 1, 2),
    ("None, -1000000000, 1", 0, 5),
])
def test_guarded_wide_sum_prints_exact_signed_values(launch, numbers, seed, copies):
    source = f"""def measure(xs):
    acc = {seed}
    for v in xs:
        if None is not v:
            acc += v
    return acc
answers = []
for i in range({copies}):
    answers.append(measure([{numbers}]))
print(answers)
"""
    expected = subprocess.check_output([os.sys.executable, "-I", "-B", "-c", source])
    for bare, mode in [(False, b"mode=native-cold"), (True, b"mode=native-run")]:
        result = launch(source, bare=bare)
        assert result.returncode == 0 and mode in result.stderr, result.stderr
        assert result.stdout == expected

def test_wide_sum_separates_aligned_identity_and_numeric_columns(launch):
    source = """def f(flags, weights):
    n = -4
    for flag, weight in zip(flags, weights):
        if flag is None:
            n += weight
    return n
flags = [None, False] * 3
weights = (2**88, {}) * 4
print(f(flags, weights))
"""
    expected = str(3 * (2**88) - 4).encode()
    for bare in (False, True):
        result = launch(source, bare=bare)
        assert result.returncode == 0 and result.stdout.strip() == expected, result.stderr
        assert (b"mode=native-run" if bare else b"mode=native-cold") in result.stderr


@pytest.mark.parametrize("size, times", [(8, 1), (1, 2300)])
def test_wide_sum_and_output_limits_replay_once(launch, size, times):
    source = f"""def reduce_values(data):
    n = 0
    for x in data:
        if x is not None:
            n += x
    return n
items = (None, 2**90) * {size}
out = []
for i in range({times}):
    out.append(reduce_values(items))
print(out)
"""
    assert plan(source)
    expected = str([size * (2**90)] * times).encode()
    for _ in range(2):
        result = launch(source)
        assert result.returncode == 0 and result.stdout.strip() == expected
        assert b"mode=native-" not in result.stderr
    assert b"native_plan=guard-fallback" in result.stderr

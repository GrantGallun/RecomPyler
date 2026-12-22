"""Closed helper returns preserve one numeric sequence owner and all live aliases."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
PREFIX = "import sys\nn = int(sys.argv[1])\n"
PASSTHROUGH = """\
def f(x):
    return x
xs = list(range(n))
y = f(xs)
print(y)
"""
ALIAS = """\
def add(x):
    x.append(8)
    return x
def outer(x):
    return add(x)
xs = list(range(n))
y = outer(xs)
y[-1] = 9
xs.append(-4)
print(y)
"""
SNAPSHOT = """\
def save(xs):
    return tuple(xs)
def forward(xs):
    return xs
xs = list(range(n))
ys = forward(save(xs))
xs.append(20)
print(ys)
"""
EAGER = """\
def build(xs):
    return [x * 0.25 for x in xs if x % 3]
def twice(xs):
    first = build(xs)
    xs.append(13)
    second = build(xs)
    first.append(-1.0)
    return sum(first) - sum(second)
xs = list(range(n))
print(twice(xs))
"""
REPEAT = """\
def create(k):
    return [i * i for i in range(k, 0, -1)]
total = 0
for k in range(n):
    total += sum(create(k))
print(total)
"""
ERROR = """\
def build(k):
    return [8 // (i - 4) for i in range(k)]
xs = build(n)
print(len(xs))
"""
MUTATION = """\
def move(xs):
    return [xs.pop() for i in range(len(xs))]
xs = list(range(n))
ys = move(xs)
xs.append(3)
print(len(xs) + sum(ys))
"""
NESTED = """\
def create(k):
    return [j + 1 for j in range(k)]
total = 0
for k in range(n):
    for x in create(k):
        total += x
print(total)
"""
FULL_SLICES = [
    pytest.param("def forward(xs): return xs\na = list(range(n))\nb = a[:]\nforward(a).append(5)\nprint(sum(b))",
                 id="slice-forwarded"),
    pytest.param("a = list(range(n))\nif n:\n    a = list(range(n + 1))\nb = a\n"
                 "view = a[:]\nb.append(n)\nprint(sum(view))", id="slice-rebound-append"),
    pytest.param("a = list(range(n))\nif n:\n    a = list(range(n + 1))\nb = a\n"
                 "view = b[:]\na[0] = n\nprint(sum(view))", id="slice-rebound-store"),
]
CASES = [PASSTHROUGH, ALIAS, SNAPSHOT, EAGER, REPEAT, ERROR, MUTATION, NESTED, *FULL_SLICES]


@pytest.mark.parametrize("source", FULL_SLICES)
def test_saved_full_slice_owns_a_copy(source):
    program = PREFIX + source
    payload = plan(program)
    assert payload and payload == plan(program.replace("[:]", ".copy()"))


@pytest.mark.parametrize("source", CASES)
def test_helper_owners(source):
    assert plan(PREFIX + source)


@pytest.mark.parametrize("factory", [
    "list(range(n))", "tuple(range(n))", "[n] * 3", "[n, n + 1]",
    "[i for i in range(n)]", "tuple([i * 0.5 for i in range(n)])",
])
def test_two_independent_allocations(factory):
    assert plan(PREFIX + f"""\
def make(n):
    return {factory}
xs = make(n)
ys = make(n + 1)
print(sum(xs) + sum(ys))
""")


@pytest.mark.parametrize("factory", [
    "list(range(k))", "[k] * 4", "[j + 3 for j in range(k)]", "tuple(range(k))",
])
def test_retained_prior_iteration_preserves_binding(factory):
    assert plan(PREFIX + f"""\
def create(k):
    return {factory}
def relay(k):
    return create(k)
total = 0
for k in range(n):
    current = relay(k)
    if k == 0:
        previous = current
    total += len(previous)
print(total)
""")


@pytest.mark.parametrize("source", [
    "def make(k): return tuple(range(k))\nxs = make(n)\nxs[0] = 4\nprint(xs)",
    "def forward(xs): return xs\na = list(range(n))\nb = a[1:]\nforward(a).append(5)\nprint(sum(b))",
    "def select(a, b):\n    if n: return a\n    return b\nprint(select([1], [4]))",
])
def test_unsupported_effects_or_unproven_identity(source):
    assert plan(PREFIX + source) is None


def test_user_exception_handler_is_not_comprehension_cleanup():
    assert plan("""\
def build(k):
    try: return [1//i for i in range(k)]
    except: return [2]
xs = build(3)
print(xs)
""") is None


def test_identity_distinguishes_fresh_allocation_from_forwarded_argument():
    assert plan("""\
def make(n):
    return [j for j in range(n)]
def forward(xs):
    return xs
x = make(7)
y = make(7)
z = forward(x)
print((x is z, x is y))
""")


@pytest.mark.parametrize("factory", [
    "return [i*i for i in range(n)]",
    "return list(range(n))",
    "return xs",
    "pair = (0, xs)\n    return pair[1]",
])
def test_immediate_tuple_transfer_requires_a_fresh_owner(factory):
    payload = plan(f"""\
def build(n, xs):
    {factory}
xs = list(range(8))
saved = tuple(build(5, xs))
xs.append(101)
print(saved)
""")
    assert payload
    # Only xs and the final tuple. A third owner would mean copying an
    # anonymous result, while one owner would alias the tuple with xs.
    assert struct.unpack_from("<4I", payload)[2] == 2


@pytest.mark.parametrize("source", CASES)
def test_portable_aliasing_and_eager_exceptions(tmp_path, source):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    path = tmp_path / "owners.py"
    path.write_text(PREFIX + source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, n in enumerate((3, 4, 2, 7, 0, 21, 1)):
            args = [str(n)]
            expected = subprocess.run([sys.executable, "-B", path, *args], env=env,
                                      capture_output=True, timeout=20)
            result = engine.run(path, args, timeout=20)
            route = "child" if i == 0 or expected.returncode else "native" if i == 1 else "reused"
            assert result.route == route, (args, result)
            assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
            if expected.returncode:
                assert result.stderr.splitlines()[-1] == expected.stderr.splitlines()[-1]
            else:
                assert not result.stderr

"""Reached calls from generators without a module binding."""
import os
import subprocess
import sys

import pytest


def _compare(directory, source, arguments):
    from test_typed_run_cli import wait_for_publication

    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = directory / "example.py"
    path.write_text(source, encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHON_JIT="0", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_CACHE=str(directory / "objects"),
               RECOMPYLER_LIBRARY_CACHE=str(directory / "cache"))
    rows = []
    for i, arg in enumerate(arguments):
        expected = subprocess.check_output([sys.executable, "-I", "-B", path, arg], env=env)
        run = subprocess.run([launcher, "run", "--stats", path, arg], cwd=directory,
                             env=env, capture_output=True, timeout=30, check=True)
        assert run.stdout == expected
        rows.append(run.stderr.split())
        if i == 0 and len(arguments) > 1:
            wait_for_publication(directory)
    return rows


@pytest.mark.parametrize("values", ["range(-11000, 305, 2)", "list(range(3500))", "tuple(range(3000))"])
def test_cold_generator_reaches_only_selected_callee(tmp_path, values):
    cold, warm = _compare(tmp_path, f"""\
def unused(a):
    return min(i * i for i in a)
def selected(a):
    return max(3 * i - 5 for i in a)
a = {values}
print(sum(selected(a) if i >= 0 else unused(a) for i in range(29)))
""", ("cold", "repeat"))
    assert b"hits=29" in cold
    assert b"stencils=1(selected)" in cold
    assert b"layout_hits=29" in warm


def test_generator_short_circuit_and_rebinding(tmp_path):
    _compare(tmp_path, """\
import sys
events = []
def choose(a):
    return min(x - 3 for x in a)
original = choose
def replacement(a):
    events.append("hit")
    raise LookupError("stop")
def source():
    global choose
    for i in range(35):
        events.append(i)
        if i == 20:
            choose = replacement
        yield range(7, 1040) if sys.argv[1] == "early" else range(2, 1040)
try:
    print(any(choose(a) > 0 for a in source()))
except LookupError as exc:
    print(exc)
choose = original
print(events, sum(choose(range(2, 2000)) for _ in range(31)))
""", ("late", "early", "late"))


@pytest.mark.parametrize("call", [
    "min_one(range(3))",
    "pair(range(10**9), ())",
    "pair(range(10**50), (1,))",
])
def test_low_work_does_not_install_early(tmp_path, call):
    cold, = _compare(tmp_path, f"""\
def min_one(a):
    return min(i - 2 for i in a)
def pair(a, b):
    return sum(i * j for i, j in zip(a, b))
print(sum({call} for _ in range(3)))
""", ("cold",))
    assert b"accelerated=0" in cold


def test_later_long_argument_rearms_the_same_site(tmp_path):
    cold, = _compare(tmp_path, """\
def fold(a):
    return max(i + 1 for i in a)
print(sum(fold(range(n)) for n in (2, 3, 3500, 5000)))
""", ("cold",))
    assert b"hits=2" in cold


def test_multi_input_promotes_after_real_inner_work(tmp_path):
    cold, = _compare(tmp_path, """\
def pair(a, b):
    return sum(i * j for i, j in zip(a, b))
print(sum(pair(range(4000), range(n)) for n in (0, 1, 2500, 3000, 0)))
""", ("cold",))
    assert b"hits=2" in cold

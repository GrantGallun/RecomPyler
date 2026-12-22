"""Tagged scalar consumers must preserve the value and the Python result type."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler import _stencil_dependencies as deps
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
HEADER = "import sys\nn = int(sys.argv[1])\n"
CASES = [
    "print(sum([1.0, -9007199254740992.0], start=n).hex())",
    "print(sum([n, 1.0, -9007199254740992.0]).hex())",
    "print(sum([n, 1.0, True, -9007199254740992.0], -0.0).hex())",
    "print(sum([n, 1e16, 1.0, -1e16]).hex())",
    "print(sum([1e16, 1.0, -1e16], n).hex())",
    "print(sum([1e16, 1.0, -1e16], n if n % 2 else -0.0).hex())",
    "print(sum([1073741824, 1073741824, 1e16, 1.0, -1e16, n]).hex())",
    "print(sum([2147483648, -2147483648, 1e16, 1.0, -1e16, n]).hex())",
    "print(sum([1e16, n, -1e16], True if n % 2 else 0.0))",
    "print(sum([1e16, n, -1e16], False))",
    "print(sum((i if i % 2 else 2.5 for i in range(n % 5)), True))",
    "print(sum([n] * (n % 2), False))",
    "print(sum(map(sum, [(i, i/2, i > 0) for i in range(n % 5)])))",
    "print(min((n, False, -0.0)), max((True, n, 1.0)))",
    "print(min([-0.0, n, False]), max([0, n, -0.0]))",
    "print(min([n, 9007199254740992.0]), max([9007199254740992.0, n]))",
    "print(max([n, -9007199254740992.0]), min([-9007199254740992.0, n]))",
    "print(min([n, 9223372036854775808.0]), max([-9223372036854775808.0, n]))",
    "print(min([n, -0.125]), max([0.125, n]))",
    "print(n > 9007199254740992.0, -9007199254740992.0 < n, n == 0.0)",
]


@pytest.mark.parametrize("body", CASES)
def test_numeric_consumers_plan(body):
    assert plan(HEADER + body)


@pytest.fixture
def worker(tmp_path):
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("requires the portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    path = tmp_path / "numbers.py"
    with NativeEngine(Path(exe).resolve(), env=env) as engine:
        def check(body, values, fallback=()):
            path.write_text(HEADER + body + "\n")
            for i, n in enumerate(values):
                args = [str(n)]
                ref = subprocess.run([sys.executable, "-I", "-B", path, *args],
                                     capture_output=True, env=env, check=False)
                result = engine.run(path, args, timeout=15)
                route = "child" if not i or n in fallback else "native" if i == 1 else "reused"
                assert result.route == route, (body, n, result)
                assert (result.returncode, result.stdout, result.stderr.splitlines()[-1:]) == (
                    ref.returncode, ref.stdout, ref.stderr.splitlines()[-1:]), (body, n, result)

        yield check


def test_reuse_at_rounding_and_signed_boundaries(worker):
    for body in CASES:
        worker(body, [2, 0, 1, -1, 2**31 - 1, 2**31, 2**31 + 1, -2**31, -2**31 - 1,
                      2**53, 2**53 + 1, -2**53 - 1, 2**63 - 1, -2**63])


def test_overflow_and_empty_extrema_replay_once(worker):
    worker("print(n)\nprint(sum([n, 1, -0.5]))", [2, 3, 2**63 - 1, 0], {2**63 - 1})
    worker("print(n)\nprint(min(i if i % 2 else 2.5 for i in range(n)))", [2, 3, 0, 1], {0})


def test_order_helper_is_standalone_and_scalar_only():
    args = ((0, st.ST_ARG_F64_SEQ_RO, 1),)
    def spec(a, b, d):
        row = st.ST_CALL_HELPER, a, b, d, st.ST_NATIVE_INT_FLOAT, 0
        return args, 6, [row], 0, 0, ((),) * 8

    assert not deps.runtime_dependencies(spec(24, 32, 40), copy_patch=True, standalone=True)
    assert deps.runtime_dependencies(spec(24, 32, 40), copy_patch=True)
    for operand in range(3):
        for invalid in (-8, 8, 16, 25, 48):
            slots = [24, 32, 40]
            slots[operand] = invalid
            assert deps.runtime_dependencies(spec(*slots), copy_patch=True, standalone=True)

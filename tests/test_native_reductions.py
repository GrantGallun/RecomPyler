"""Owned numeric sequence operations shared by native application entries."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


def test_unnamed_column_can_transfer_but_mutable_alias_needs_snapshot():
    def temporary(n):
        return sum(tuple([i * i for i in range(n)]))

    def alias(n):
        xs = [i * i for i in range(n)]
        saved = tuple(xs)
        xs[1] = 77
        return sum(saved)

    for function, copies in [(temporary, 0), (alias, 1)]:
        _, _, rows, arrays = st.compile_print_entry(function, (st.ST_ARG_I64,), comprehensions=True)
        helpers = [r[4] for r in rows if r[0] == st.ST_CALL_HELPER]
        assert len(arrays) == copies + 1
        assert helpers.count(st.ST_HELPER_LOCAL_COPY) == copies
        assert helpers.count(st.ST_NATIVE_REDUCTIONS["sum"]) == 1


@pytest.mark.parametrize("expr", [
    "sum(xs[:], xs.pop())", "max(xs, key=abs)", "min(xs, default=3)",
    "sum(xs, wrong=1)", "sum(xs, 1, start=2)", "xs * 1.0", "list(xs) == xs",
])
def test_unsupported_observers_and_mutation_during_arguments_decline(expr):
    assert plan(f"xs = list(range(4))\nprint({expr})") is None


@pytest.fixture
def release(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return Path(launcher).resolve(), env


@pytest.mark.parametrize("constructor", ["tuple", "list"])
@pytest.mark.parametrize("operation", ["sum", "min", "max", "any", "all"])
def test_signed_step_repetition_and_clipped_reductions(release, tmp_path, constructor, operation):
    exe, env = release
    app = tmp_path / "read.py"
    app.write_text(f"""\
import sys
def scan(seq, lo, hi):
    return {operation}(seq[lo:hi])
n = int(sys.argv[1])
copies = int(sys.argv[2])
seq = copies * {constructor}(i - 8 for i in range(n, -10, -3))
print(scan(seq, -10000, 9999))
""")
    with NativeEngine(exe, env=env) as engine:
        for i, (n, count) in enumerate([(5, 3), (11, 7), (0, 2900), (-10, 4), (2, -1), (9, 9)]):
            seq = count * tuple(j - 8 for j in range(n, -10, -3))
            result = engine.run(app, [str(n), str(count)], timeout=15)
            if not seq and operation in ("min", "max"):
                assert result.route == "child" and result.returncode and not result.stdout
                assert result.stderr.count(b"ValueError:") == 1
                continue
            expected = {"sum": sum, "min": min, "max": max, "any": any, "all": all}[operation](seq[-10000:9999])
            assert result.route == ("child" if i == 0 else "native" if i == 1 else "reused"), result
            assert result.returncode == 0 and not result.stderr
            assert result.stdout.strip() == str(expected).encode()


def test_sum_overflow_falls_back_once_and_recovers(release, tmp_path):
    exe, env = release
    app = tmp_path / "sum_values.py"
    app.write_text("import sys\nn = int(sys.argv[1])\nxs = [n] * 3\nprint(sum(xs))\n")
    with NativeEngine(exe, env=env) as engine:
        for x, route in [(1, "child"), (3, "native"), (2**62, "child"), (-2**62, "child"), (-3, "reused")]:
            result = engine.run(app, [str(x)], timeout=15)
            assert result.route == route and not result.returncode and not result.stderr
            assert result.stdout.splitlines() == [str(3 * x).encode()]


def test_launcher_without_python_uses_linked_snapshot(release, tmp_path):
    exe, env = release
    app = tmp_path / "program.py"
    app.write_text("import sys\nfrom rp_analysis import measure\n"
                   "xs = list(i + 7 for i in range(int(sys.argv[1])))\n"
                   "saved = tuple(xs)\nxs[0] = -1\nprint(measure(saved))\n")
    (tmp_path / "rp_analysis.py").write_text("def measure(seq): return min(seq) + sum(seq[1:])\n")
    bare = tmp_path / "native.exe"
    shutil.copy2(exe, bare)
    for program, n in [(exe, 5), (bare, 1071)]:
        result = subprocess.run([program, "run", "--native", "--stats", app, str(n)],
                                env=env, capture_output=True, timeout=15)
        assert result.returncode == 0 and int(result.stdout) == sum(range(7, n + 7)), result
        if program == bare:
            assert b"mode=native-run" in result.stderr

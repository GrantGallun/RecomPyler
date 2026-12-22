import runpy
from pathlib import Path

import pytest

plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("a,b", [("5.5", "1.2"), ("-35", "4.2"), ("-22.0", "-7")])
def test_remainder_and_in_place(a, b):
    assert plan(f"def mod(x,y):\n    z=x%y\n    z%=y\n    return x%y,z\nprint(mod({a},{b}))")


@pytest.mark.parametrize("expr, native", [
    ("(x % -0.25).hex()", True),
    ("(x % -0.3).hex()", True),
    ("(-x % 3).hex()", True),
    ("(9007199254740993 % x).hex()", True),
    ("(x % 0.0).hex()", False),
    ("len(range(4, -9, -4))", True),
    ("len(range(4, 20, -2))", True),
    ("len(range(-3, 10, 4))", True),
    ("len(range(-3))", True),
    ("len(range(2, 4, 0))", False),
    ("len(range(-9223372036854775807, 9223372036854775807))", False),
])
def test_checked_arithmetic_in_worker(tmp_path, expr, native):
    import os
    import subprocess
    import sys
    from recompyler.engine import NativeEngine

    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("requires portable executable")
    script = tmp_path / "calc.py"
    script.write_text(f"def f(x): return {expr}\nprint(f(7.25))")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_CACHE=str(tmp_path / "cache"), PYTHONNOUSERSITE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "library"))
    expected = subprocess.run([sys.executable, "-I", "-B", script], capture_output=True, env=env)
    with NativeEngine(exe, env=env) as worker:
        for i in range(3):
            result = worker.run(script, [], timeout=30)
            assert result.returncode == expected.returncode and result.stdout == expected.stdout
            if native:
                assert not result.stderr
            else:
                assert expected.stderr.splitlines()[-1] == result.stderr.splitlines()[-1]
        assert result.route == ("reused" if native else "child")

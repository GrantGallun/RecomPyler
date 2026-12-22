"""Exercise checked retries as well as native output on the portable worker."""
import os
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    exe = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not exe:
        pytest.skip("requires portable build")
    root = tmp_path_factory.mktemp("opcode-worker")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_CACHE=str(root / "cache"), PYTHONNOUSERSITE="1",
               RECOMPYLER_LIBRARY_CACHE=str(root / "library"))
    with NativeEngine(exe, env=env) as engine:
        yield engine, env


@pytest.mark.parametrize("body", [
    "return len({*range(n), *range(n, -3, -1), n, True})",
    "return len({n, *[1, 1, n]})",
    "return len({True, 1, False, n})",
    "return len({i*j for i in range(n) for j in range(5) if j})",
    "return len({n, 2**70, 0})",
    "return g(**{'b': n, 'a': 2})",
    "return g(n, **{'b': 1})",
    "return g(**{'a': 2}, **{'b': n})",
    "return g(**{'a': 1.25, 'b': 2.5})",
    "return g(**{'a': n}, **{'a': 1})",
    "return g(**{'a': n, 'z': 2})",
    "return g(**{'a': n})",
    "return g(n, **{'a': 1})",
    "x={1: n, 2: 1}\n    y={**x, 1: 7}\n    return x[1], y[1], len(y)",
    "row = list(range(n))\n    a, *rest, b = row\n    rest.append(n)\n    return a, len(rest), b, len(row)",
    "row = (n,n+1)\n    a, *rest, b = row\n    rest.append(n)\n    return a, len(rest), b, len(row)",
    "row = [1]\n    a, *rest, b = row\n    return len(rest)",
    "row = [1, 3, n]\n    del row[-2]\n    return row",
    "row = [1, 3, n]\n    del row[4]\n    return row",
    "row = list(range(n))\n    match row:\n        case [a, *tail]: return a + len(tail)\n        case _: return 0",
])
def test_bytecode_parity(worker, tmp_path, body):
    engine, env = worker
    path = tmp_path / "program.py"
    path.write_text(f"def g(a,b): return a-b\ndef f(n):\n    {body}\nprint(f(17))")
    expected = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env)
    for _ in range(3):
        result = engine.run(path, [], timeout=30)
        assert result.returncode == expected.returncode and result.stdout == expected.stdout
        if expected.returncode:
            assert result.stderr.splitlines()[-1] == expected.stderr.splitlines()[-1]
        else:
            assert not result.stderr
    # The checked integer power overflows the native word and retries.
    fallback = expected.returncode or "2**70" in body
    assert result.route == ("child" if fallback else "reused")

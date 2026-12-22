"""Output snapshots, late guard failure and private setup mutations."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
HEADER = "import sys\nn = int(sys.argv[1])\n"


@pytest.mark.parametrize("body", [
    "print(1)\nprint(2)",
    "def add(rows):\n    s = 0\n    for x in rows: s += x\n    return s\ntotal=add([0.5,0.75])\na=[i if i % 2 else i + 0.5 for i in range(n)]\nprint(a, total)",
    "print('first')\nprint(2)",
    "print(3, 4, sep='|')",
    "x=4\nprint(x)\nx+=1\nprint(x)",
    "a=[2,3]\nprint(a)\na.append(4)\nprint(a)",
    "x=[1,2,3]\nprint(x,x.pop())\nprint(x)",
    "def report():\n    print(123)\n    print(456)\nreport()",
    "print(1, 2, sep='!')",
    "print(n, end=' -> ')\nprint(n == 0, 'ok', n + .5, sep=' | ')",
    "print(n)\nprint(5//n)",
    "a = list(range(n))\nprint(a,a.pop())",
    "a = [n,1]\nb=a\nprint(a, b)\na[0]+=7\nprint(b.pop(), a)",
    "print('before')\nprint(n)\nprint('after')",
    "d = {1:3}\na=d\na[1]=n\nprint(d[1])",
    "x = {}\nq=x\nprint(len(x))\nfor i in range(5): q[i]=i\ndef result():return x[3]\nprint(result(), len(q))",
    "x = [[i,i+1] for i in range(3)]\nx[1][0] += n\ndef read():return x[1][0]\nprint(read())",
    "a = [1,2]\nb=a.copy()\nb[0]=n\ndef read(): return b[0]+a[0]\nprint(read())",
    "a=[n]\nprint(a)\na.append(2)\nprint(a)",
    "print(f'v={n}')\nprint(n, n*n)",
    "print()\nprint(n)\nprint()",
    "print(n)\nprint(2305843009213693952 * n)",
    "s = set()\na = s\na.add(n)\nprint(len(s))",
    "a = [i + 0.125 if i % 2 else i for i in range(n)]\nprint(a)\na[-1]=True\nprint(a, a[-1])",
    "a = [i + 0.125 if i % 2 else i for i in range(n)]\nb=a.copy()\nb[0]=True\nprint(a,b,b[0])",
    "a = [False if i % 2 else i for i in range(n)]\nprint(len(a),sum(a))\nprint(a)",
    "a=[i*0.5 if i%3 else i for i in range(n)]\nprint(sum(float(x) for x in a))\nprint(a)",
    "a=3 if n else -0.0\nprint(a)\nprint(a+3)",
])
def test_effects_preserve_observation_order(body, tmp_path):
    source = HEADER + body + "\n"
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "effects.py"
    path.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, arg in enumerate(("2", "1", "3", "0", "-1", "9", "2")):
            expected = subprocess.run([sys.executable, "-B", path, arg], env=env,
                                      capture_output=True, timeout=20)
            actual = engine.run(path, [arg], timeout=20)
            assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout)
            assert actual.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
            if i == 0 or expected.returncode:
                assert actual.route == "child"
            elif i in (2, 6):
                assert actual.route == "reused"
            if i == 2:
                cli = subprocess.run([launcher, "run", "--native", "--stats", path, arg], env=env,
                                     capture_output=True, timeout=20)
                assert (cli.returncode, cli.stdout) == (0, expected.stdout)
                assert b"mode=native-run" in cli.stderr


@pytest.mark.parametrize("body", [
    "print(n, flush=True)\nprint(1)",
    "print(n, file=sys.stderr)\nprint(1)",
    "print(n, end='')",
    "print(n, sep=3)\nprint(n)",
    "print(n)\nprint(n, end='!')",
    "if n: print(n)\nprint(n)",
    "for i in range(n): print(i)\nprint(n)",
    "print(n)\nprint(print(n))",
    "print(n)\nprint('a\\x00b', n)",
    "print(n)\n" * 13,
    "print(n)\nopen('unexpected', 'w')\nprint(n)",
    "d = {}\nx = d\nx[n] = 2.0\nd[n] = 3\nprint(x[n])",
])
def test_unproven_output_declines_before_publication(body, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    try:
        result = plan(HEADER + body)
    except ValueError:
        result = None
    assert result is None
    assert not list(tmp_path.iterdir())
    assert capsys.readouterr().out == ""


def test_mixed_accumulator_promotes_without_duplicate_output(tmp_path):
    source = HEADER + "a=[i*0.5 if i%3 else i for i in range(n)]\nprint(a)\nprint(sum(x for x in a))"
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "mixed.py"
    path.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for arg, route in (("1", "child"), ("1", "native"), ("3", "reused"), ("0", "reused")):
            expected = subprocess.check_output([sys.executable, "-B", path, arg], env=env)
            got = worker.run(path, [arg])
            assert (got.returncode, got.stdout, got.stderr, got.route) == (0, expected, b"", route)

"""Check the same computations on both sides of the synthetic entry boundary."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
from textwrap import indent

import pytest

from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]
CASES = [
    ("", "sum(i * i for i in range(n))"),
    ("", "sum(i * n for i in range(n))"),
    ("", "any(i == n - 1 for i in range(n))"),
    ("step = n % 3 + 1", "sum(i for i in range(n) if i % step)"),
    ("bias = n - 2", "sum(map(lambda x: x + bias, range(n)))"),
    ("", "sum(map(lambda x: x + n, range(n)))"),
    ("xs = list(range(n))", "sum(i + len(xs) for i in xs)"),
    ("xs = list(range(n))\nother = xs\nit = (i for i in xs)\nxs = [1, 2]\nother.append(n)", "sum(it)"),
    ("", "[i + v for i, v in enumerate(range(n, 0, -1), 3)]"),
    ("xs = list(range(n))", "[x*y for x,y in zip(xs,range(1,6))]"),
    ("", "[x - 3 for x in map(lambda k: k + 4, range(n))]"),
    ("", "sum([x for x in filter(lambda k: k % 3, range(n))])"),
    ("", "list(i > 2 for i in range(n))"),
    ("", "tuple(map(lambda x: x % 2 == 0, range(n)))"),
    ("", "all(list(7 // (x - 2) > 0 for x in range(n)))"),
    ("", "all(7 // (x - 2) > 0 for x in range(n))"),
    ("", "sum(i if i % 3 else n for i in range(n))"),
    ("", "list(map(int, map(bool, range(n))))"),
    ("", "tuple(map(float, range(-n, n)))"),
    ("", "float(9007199254740993 + n)"),
    ("", "sum(filter(bool, range(-n, n)))"),
    ("xs = filter(None, range(n))", "sum(xs)"),
    ("xs = list(range(n))\nys = map(abs, xs)\nxs = [13, 14]", "sum(ys)"),
    ("xs = list(range(n))\nys = filter(None, xs)\na = xs\nxs = [8]\na.append(7)", "sum(ys)"),
    ("it = enumerate(range(n), n)\nn = 42", "sum(i+x for i,x in it)"),
    ("it = (i for i in range(5, 1, n))", "sum(it) if n else 0"),
]


def program(mode, setup, expr):
    code = "import sys\n"
    arg = "int(sys.argv[1])"
    if setup:
        setup += "\n"
    if mode == "helper":
        return code + "def run(n):\n" + indent(setup + "return " + expr, "    ") + f"\nprint(run({arg}))\n"
    body = f"n = {arg}\n" + setup + f"print({expr})\n"
    if mode == "entry":
        return code + 'def report():\n' + indent(body, "    ") + '\nif __name__ == "__main__": report()\n'
    if mode == "guard":
        body = 'if __name__ == "__main__":\n' + indent(body, "    ")
    return code + body


@pytest.mark.parametrize("mode", ["module", "helper", "guard", "entry"])
@pytest.mark.parametrize("setup,expr", CASES)
def test_stream_lowering_is_shared(mode, setup, expr):
    assert plan(program(mode, setup, expr))


@pytest.mark.parametrize("source", [
    "print(sum(map(lambda int: int(sys.argv[1]), range(3))))",
    "print(sum(map(lambda sys: int(sys.argv[1]), range(3))))",
    "print(sum(map(lambda __rp_arg_0: int(sys.argv[1]), range(3))))",
    "it = (i for i in range(4))\nprint(sum(it) + sum(it))",
    "it = (i for i in range(4))\ns = 0\nfor k in range(3): s += sum(it)\nprint(s)",
    "x = 1\nit = (x*y for y in range(3))\nx = 9\nprint(sum(it))",
    "print(sum((x:=i) for i in range(4)))",
    "print(list(map(lambda x: x, range(4), range(3))))",
    "def report(n): print(n)\nreport()",
    "def report():\n    if int(sys.argv[1]): return\n    print(3)\nreport()",
    "def report(): print(report())\nreport()",
    "def report(): print(4)\nreport()\nreport()",
    "__name__ = 'elsewhere'\nif __name__ == '__main__': print(1)",
    "def report():\n    print = abs\n    print(-1)\nreport()",
    "def report():\n    print(123, file=sys.stderr)\n    print(456)\nreport()",
    "def report():\n    global x\n    x = 1\n    print(x)\nreport()",
])
def test_unproven_binding_or_reuse(source):
    try:
        result = plan("import sys\n" + source)
    except ValueError:
        result = None
    assert result is None


def test_application_stream_execution(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        for mode in ("module", "helper", "entry"):
            for i, (setup, expr) in enumerate(CASES):
                app = tmp_path / f"{mode}{i}.py"
                app.write_text(program(mode, setup, expr))
                for n in ("2", "1", "0", "5", "-3", "bad", "2"):
                    ref = subprocess.run([sys.executable, "-B", app, n], env=env,
                                         capture_output=True, timeout=20)
                    r = worker.run(app, [n], timeout=20)
                    assert (r.returncode, r.stdout) == (ref.returncode, ref.stdout), (mode, setup, expr, n)
                    assert r.stderr.splitlines()[-1:] == ref.stderr.splitlines()[-1:]
                    if n == "1":
                        assert r.route == "native", (expr, mode, r)
                    if n == "0" and r.returncode == 0:
                        assert r.route == "reused", (expr, mode, r)


@pytest.mark.parametrize("producer", ["map(abs, xs)", "filter(None, xs)",
                                       "(x+i for i,x in enumerate(xs, n))"])
@pytest.mark.parametrize("consumer", [
    "for j in range(3): total += sum(it)",
    "also = it\ntotal = 2*sum(it) + sum(also)",
])
def test_exhausted_iterators_stay_exhausted(producer, consumer, tmp_path):
    body = f"xs = list(range(n))\nit = {producer}\ntotal = 0\n{consumer}\nreturn total"
    src = "import sys\ndef calc(n):\n" + indent(body, "    ") + "\nprint(calc(int(sys.argv[1])))"
    assert plan(src) is None
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if launcher:
        script = tmp_path / "replay.py"
        script.write_text(src)
        expected = subprocess.check_output([sys.executable, "-B", script, "5"])
        assert subprocess.check_output([launcher, "run", "--native", script, "5"]) == expected


def test_closed_copy_and_entry_setup():
    assert plan("xs = list(range(3))\nys = xs.copy()\ndef count(v): return len(v)\n"
                "xs.append(6)\nprint(count(ys))")
    assert plan("n = 4\nif __name__ == '__main__': print(sum(range(n)))")
    assert plan("def start():\n    'report'\n    import sys\n    print(int(sys.argv[1]))\nstart()")

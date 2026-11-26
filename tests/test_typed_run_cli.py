
"""Process-level coverage for the fork's default script runner."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
    reason="requires fork native frames",
)
ROOT = Path(__file__).resolve().parents[1] / "src"
WORK = """\
def hot(n):
    total = 0
    for i in range(n):
        total += i
    return total

def cold(n):
    return n * n
"""
RUN = """\
print(hot(2000))
for finder in sys.meta_path:
    if type(finder).__name__ == '_TypedCacheSession':
        print(finder.stats['functions_loaded'], finder.stats['registered'], file=sys.stderr)
"""


def invoke(directory, script, *args, plain=False, flags=(), startup=None):
    paths = (ROOT,) if startup is None else (ROOT, startup)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, paths)), PYTHON_JIT="0",
               RECOMPYLER_LIBRARY_CACHE=str(directory / "cache"))
    cli = [] if plain else ["-m", "recompyler", "run"]
    return subprocess.run(
        [sys.executable, *flags, *cli, script, *args], cwd=directory,
        env=env, capture_output=True, timeout=30,
    )


def wait_for_publication(directory, before=None):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        files = tuple((directory / "cache").rglob("ready"))
        if files:
            stamp = tuple(sorted((file, file.stat().st_mtime_ns) for file in files))
            if stamp != before:
                return stamp
        time.sleep(.05)
    pytest.fail("the detached compiler did not publish a cache")


@pytest.mark.parametrize("entry", [True, False], ids=["main", "import"])
def test_run_trains_and_delivers_only_executed_functions(tmp_path, entry):
    if entry:
        body = WORK
    else:
        (tmp_path / "run_helper.py").write_text(WORK)
        body = "from run_helper import hot\n"
    (tmp_path / "app.py").write_text("import sys\n" + body + RUN)

    cold = invoke(tmp_path, "app.py")
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, b"1999000\r\n", b"")
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "app.py")
    assert (warm.returncode, warm.stdout) == (0, cold.stdout)
    assert warm.stderr == b"1 1\r\n"


@pytest.mark.parametrize("entry", [True, False], ids=["main", "import"])
def test_source_edit_retrains(tmp_path, entry):
    script = tmp_path / "app.py"
    source = script if entry else tmp_path / "run_helper.py"
    if entry:
        source.write_text("import sys\n" + WORK + RUN)
    else:
        source.write_text(WORK)
        script.write_text("import sys\nfrom run_helper import hot\n" + RUN)
    assert invoke(tmp_path, "app.py").returncode == 0
    before = wait_for_publication(tmp_path)

    source.write_text(source.read_text().replace("total += i", "total += 2 * i"))
    cold = invoke(tmp_path, "app.py")
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, b"3998000\r\n", b"")
    wait_for_publication(tmp_path, before)
    warm = invoke(tmp_path, "app.py")
    assert (warm.returncode, warm.stdout, warm.stderr) == (0, cold.stdout, b"1 1\r\n")


def test_training_does_not_import_script_named_recompyler(tmp_path):
    source = tmp_path / "app"
    source.mkdir()
    (source / "recompyler.py").write_text("print('application')\n" + WORK + "hot(2000)\n")
    result = invoke(tmp_path, "app/recompyler.py")
    assert (result.returncode, result.stdout, result.stderr) == (0, b"application\r\n", b"")
    wait_for_publication(tmp_path)


def test_training_skips_an_audited_interpreter(tmp_path):
    (tmp_path / "sitecustomize.py").write_text("""\
import sys

def audit(event, arguments):
    if event == '_thread.start_new_thread':
        raise Exception('unexpected launcher thread')

sys.addaudithook(audit)
""")
    (tmp_path / "app.py").write_text("print('application')\n" + WORK + "hot(2000)\n")
    result = invoke(tmp_path, "app.py", startup=tmp_path)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"application\r\n", b"")
    assert not (tmp_path / "cache").exists()


def test_training_leaves_standard_monitoring_ids_available(tmp_path):
    (tmp_path / "app.py").write_text("""\
import sys
monitor = sys.monitoring
for name in ('DEBUGGER_ID', 'COVERAGE_ID', 'PROFILER_ID', 'OPTIMIZER_ID'):
    monitor.use_tool_id(getattr(monitor, name), name)
print('application')
""")
    result = invoke(tmp_path, "app.py")
    assert (result.returncode, result.stdout, result.stderr) == (0, b"application\r\n", b"")


def test_damaged_pack_retrains_silently(tmp_path):
    (tmp_path / "app.py").write_text("import sys\n" + WORK + RUN)
    assert invoke(tmp_path, "app.py").returncode == 0
    before = wait_for_publication(tmp_path)

    pack, = (tmp_path / "cache").rglob("*.typed-module")
    pack.write_bytes(b"damaged")
    cold = invoke(tmp_path, "app.py")
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, b"1999000\r\n", b"")
    wait_for_publication(tmp_path, before)
    assert invoke(tmp_path, "app.py").stderr == b"1 1\r\n"


def test_concurrent_trainers_publish_complete_pack(tmp_path):
    (tmp_path / "app.py").write_text("import sys\n" + WORK + RUN)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: invoke(tmp_path, "app.py"), range(3)))
    assert all((item.returncode, item.stdout) == (0, b"1999000\r\n") for item in results)
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "app.py")
    assert (warm.returncode, warm.stdout, warm.stderr) == (0, b"1999000\r\n", b"1 1\r\n")


def test_fallback_honors_first_line_skip(tmp_path):
    (tmp_path / "app.py").write_text("erase this first line\nprint('application')\n")
    original = invoke(tmp_path, "app.py", flags=("-x",), plain=True)
    result = invoke(tmp_path, "app.py", flags=("-x",))
    assert (result.returncode, result.stdout, result.stderr) == (
        original.returncode, original.stdout, original.stderr
    )


@pytest.mark.parametrize("tail", ["", "raise SystemExit(7)", "raise SystemExit('message')",
                                  "def fail():\n    return 1 / 0\nfail()"])
def test_run_matches_python_script_semantics(tmp_path, tail):
    (tmp_path / "script space.py").write_text("""\
import atexit, sys, __main__
assert __main__.__dict__ is globals()
assert __name__ == '__main__'
assert __package__ is __spec__ is __cached__ is None
print(type(__loader__).__name__, __file__, sys.path[0], sys.argv, sys.orig_argv)
atexit.register(lambda: print(__main__ is sys.modules['__main__']))
""" + WORK + "\nhot(2000)\n" + tail + "\n")
    arguments = "script space.py", "--", "x", "a b"
    stock = invoke(tmp_path, *arguments, plain=True)
    cold = invoke(tmp_path, *arguments)
    assert (cold.returncode, cold.stdout, cold.stderr) == (stock.returncode, stock.stdout, stock.stderr)
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, *arguments)
    assert (warm.returncode, warm.stdout, warm.stderr) == (stock.returncode, stock.stdout, stock.stderr)


def test_warm_run_preserves_captured_arguments(tmp_path):
    script = tmp_path / "captured.py"
    script.write_text("""\
class State:
    def __init__(self, done, turn):
        self.done = done
        self.turn = turn

    def observe(self, seat):
        other = 1 - seat
        active = (not self.done) and seat == self.turn
        legal = (0, 1, 2) if active else ()
        return {a: self.turn + seat for a in legal}, tuple(a + seat for a in legal), other

a, b = State(False, 0), State(True, 0)
for _ in range(1000):
    result = a.observe(0), b.observe(1)
print(result)
""")
    plain = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, script)
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, plain.stdout, plain.stderr)
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, script)
    assert (warm.returncode, warm.stdout, warm.stderr) == (0, plain.stdout, plain.stderr)


def test_warm_run_preserves_ownership_at_copied_argument(tmp_path):
    script = tmp_path / "settings.py"
    script.write_text("""\
class Level(int):
    pass

class Settings:
    def __init__(self, level=2):
        self.level = level

    @property
    def level(self):
        return self._level

    @level.setter
    def level(self, value):
        if not 0 <= value <= 3:
            raise ValueError('invalid level')
        self._level = value

for _ in range(200):
    settings = Settings()
    settings.level = Level(3)
    assert type(settings.level) is Level
    settings.level = Level(0)
print(settings.level)
""")
    plain = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, script)
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, plain.stdout, plain.stderr)
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, script)
    assert (warm.returncode, warm.stdout, warm.stderr) == (0, plain.stdout, plain.stderr)


def test_warm_run_multi_module_numeric_oop_recursion(tmp_path):
    (tmp_path / "kernels.py").write_text("""\
import array
from math import sin, cos, exp, log

class Particle:
    def __init__(self, x, y, vx, vy):
        self.x = x
        self.y = y
        self.vx = vx
        self.vy = vy

def saxpy_d(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + y[i]

def trig_sum(a):
    s = 0.0
    for i in range(len(a)):
        x = a[i]
        s += sin(x) * cos(x) + log(1.0 + exp(-x))
    return s

def scan_text(text):
    hits = 0
    for c in text:
        if c == ',' or '0' <= c <= '9':
            hits += 1
    return hits

def dict_tally(words, counts, weights):
    total = 0.0
    for w in words:
        if w in counts:
            counts[w] = counts[w] + 1
        else:
            counts[w] = 1
        total += weights[w]
    return total

def step_particles(ps, dt, steps):
    for _ in range(steps):
        for p in ps:
            p.x = p.x + p.vx * dt
            p.y = p.y + p.vy * dt
    s = 0.0
    for p in ps:
        s += p.x + p.y
    return s

def fib(n):
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)
""")
    script = tmp_path / "app.py"
    script.write_text("""\
import array, sys
import kernels as k

x = array.array('d', [float(i) * 0.1 for i in range(500)])
y = array.array('d', [float(i) * 0.2 for i in range(500)])
for _ in range(80):
    k.saxpy_d(0.5, x, y)
t = sum(k.trig_sum(x) for _ in range(5))
c = sum(k.scan_text('1234,abcd,5678,90' * 40) for _ in range(5))
vocab = [f'w_{i}' for i in range(40)]
weights = {w: float(i) * 0.25 for i, w in enumerate(vocab)}
words = [vocab[(i * 7) % len(vocab)] for i in range(400)]
counts = {}
d = sum(k.dict_tally(words, counts, weights) for _ in range(3))
ps = [k.Particle(float(i), float(i) * 0.5, 0.1, -0.2) for i in range(40)]
o = k.step_particles(ps, 0.05, 25)
f = k.fib(18)
print(f'{y[5]:.4f} {t:.4f} {c} {d:.2f} {o:.4f} {f}')
""")
    plain = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, script)
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, plain.stdout, plain.stderr)
    wait_for_publication(tmp_path)
    packs = list((tmp_path / "cache").rglob("*.typed-module"))
    assert packs, "expected kernels.typed-module to be published"
    warm = invoke(tmp_path, script)
    assert (warm.returncode, warm.stdout, warm.stderr) == (0, plain.stdout, plain.stderr)


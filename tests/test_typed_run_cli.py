
"""Process-level coverage for the fork's default script runner."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import marshal
import os
from pathlib import Path
import runpy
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
        total += (i ** 3) % 47
    return total

def cold(n):
    return n * n
"""
RUN = """\
print(hot(2000))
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


@pytest.mark.parametrize("reducer", ["any", "all"])
def test_reference_scan_recipe_rebinds_fields_and_checks_reducer(tmp_path, monkeypatch, reducer):
    script = tmp_path / "app.py"
    script.write_text(f"""\
import sys

class Item:
    def __init__(self, flag):
        self.flag = flag

class Scan:
    def check(self, items):
        return {reducer}(item.flag for item in items if item)

scan = Scan()
items = [None, Item(False), Item(True)]
if 'shadow' in sys.argv:
    {reducer} = lambda values: 'replacement'
if 'descriptor' in sys.argv:
    Item.flag = property(lambda self: False)
for i in range(150):
    result = scan.check(items)
print(result)
""")
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    monkeypatch.delenv("RECOMPYLER_STENCIL_CACHE", raising=False)
    cold = invoke(tmp_path, script)
    assert cold.returncode == 0, cold.stderr
    # The recipe is published at exit even without a Tier-2 training job.
    assert list((tmp_path / "cache").rglob("stencils/*"))
    for option in ("normal", "shadow", "descriptor"):
        expected = invoke(tmp_path, script, option, plain=True)
        warm = invoke(tmp_path, script, option)
        assert expected.returncode == warm.returncode == 0, warm.stderr
        assert warm.stdout == expected.stdout
        if option == "normal":
            assert b"stencil_reused=1" in warm.stderr, warm.stderr
        elif option == "shadow":
            assert b"stencil_reused=" not in warm.stderr


def test_private_list_recipe_checks_live_helper_code(tmp_path, monkeypatch):
    script = tmp_path / "app.py"
    script.write_text("""\
def bump(xs, i):
    xs[i & 255] += 1

def alternate(xs, i):
    xs[i & 255] += 2

def score(xs):
    result = 0
    for item in xs:
        result += item * item
    return result

def run(n):
    counts = [0] * 256
    for i in range(n):
        bump(counts, i)
    return score(counts)

import sys
if sys.argv[1:] == ["replace"]:
    bump.__code__ = alternate.__code__
print(run(65536))
if sys.argv[1:] == ["warm"]:
    assert "recompyler._stencil_compile" not in sys.modules
""")
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    monkeypatch.delenv("RECOMPYLER_STENCIL_CACHE", raising=False)
    cold = invoke(tmp_path, script)
    assert cold.returncode == 0 and b"stencils=1(run)" in cold.stderr, cold.stderr
    assert cold.stdout == invoke(tmp_path, script, plain=True).stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, script, "warm")
    assert (warm.returncode, warm.stdout) == (0, cold.stdout), warm.stderr
    assert b"stencil_reused=1" in warm.stderr and b"hits=1" in warm.stderr
    changed = invoke(tmp_path, script, "replace")
    expected = invoke(tmp_path, script, "replace", plain=True)
    assert (changed.returncode, changed.stdout) == (0, expected.stdout), changed.stderr
    assert changed.stdout != cold.stdout and b"stencil_reused=" not in changed.stderr


def test_call_monitor_does_not_probe_user_objects(tmp_path):
    (tmp_path / "app.py").write_text("""\
import math
class Callable:
    def __getattr__(self, name):
        raise RuntimeError("unexpected lookup " + name)
    def __call__(self):
        return 42
obj = Callable()
print(obj(), obj.__call__(), math.floor(1.5))
""")
    actual = invoke(tmp_path, "app.py")
    assert actual.returncode == 0, actual.stderr
    assert actual.stdout == invoke(tmp_path, "app.py", plain=True).stdout
    assert not actual.stderr


def test_typed_expanded_calls_preserve_iterable_semantics(tmp_path):
    # Exercise a compiled entry in a child so a bad native call cannot take
    # down the test runner. The first effect must survive a mid-call exit.
    script = tmp_path / "expanded.py"
    script.write_text("""
import sys

def dispatch(fn, values, seen):
    seen.append("dispatch")
    return fn(*values)

def capture(*values):
    return values

class Custom(tuple):
    def __iter__(self):
        seen.append("custom")
        return iter([42])

def broken():
    seen.append("broken")
    raise ValueError("iteration failed")
    yield

seen = []
for i in range(200):
    dispatch(capture, (1, 2), seen)
seen.clear()
if sys.argv[1:]:
    from recompyler.ir.typed import compile_typed
    entries = compile_typed(dispatch)
    assert entries
for values in ((1, 2), [1, 2], Custom((2, 3)), iter([2, 4]), 5, broken()):
    try:
        print(dispatch(capture, values, seen))
    except (TypeError, ValueError) as exc:
        print(type(exc).__name__, str(exc))
print(seen)
""", encoding="utf-8")
    plain = invoke(tmp_path, script, plain=True)
    compiled = invoke(tmp_path, script, "compile", plain=True)
    assert plain.returncode == 0, plain.stderr
    assert compiled.returncode == 0, compiled.stderr
    assert compiled.stdout == plain.stdout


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


@pytest.mark.parametrize("case,hits,materialize", [
    ("05_dijkstra", 10, False), ("10_ray_oop", 1, False), ("10_ray_oop", 1, True),
])
def test_layout_stencils_survive_other_warm_entries(tmp_path, case, hits, materialize, monkeypatch):
    suite = runpy.run_path(str(ROOT.parent / "tools/bench_suite.py"))
    script = tmp_path / "app.py"
    probe = """
import sys
if sys.argv[1:] == ['check-reuse']:
    assert 'recompyler._stencil_compile' not in sys.modules
"""
    source = suite["WORKLOADS"][case]
    if materialize:
        # Force Python to build the records so we still test the inner
        # two-layout stencil independently of whole-function fusion.
        source = source.replace("trace_rays(dirs, spheres)\n", "trace_rays(list(dirs), spheres)\n")
    if case == "10_ray_oop":
        # Both fusion and rejecting the constructor-only backedge can leave
        # no LLVM entries. Exercise coexistence with a genuinely hot loop.
        source += WORK + RUN
    script.write_text(source + "\nprint(run())\n" + probe)
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    expected = invoke(tmp_path, script, plain=True)
    assert expected.returncode == 0
    # Training must record completions even when stats were not requested.
    cold = invoke(tmp_path, script)
    assert (cold.returncode, cold.stdout) == (0, expected.stdout)
    wait_for_publication(tmp_path)
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    warm = invoke(tmp_path, script)
    assert (warm.returncode, warm.stdout) == (0, expected.stdout)
    assert b"mode=warm-cache" in warm.stderr
    assert f" layout_hits={hits} ".encode() in warm.stderr
    if case == "10_ray_oop" and not materialize:
        assert b"entry='hot'" in warm.stderr
        assert b"stencil_reused=1" in warm.stderr
        restored = invoke(tmp_path, script, "check-reuse")
        assert restored.returncode == 0, restored.stderr
        assert restored.stdout == expected.stdout
        assert b" layout_hits=1 " in restored.stderr
    if case == "05_dijkstra":
        assert b"entry='build_graph'" in warm.stderr
        assert b"entry='dijkstra'" not in warm.stderr
        restored = invoke(tmp_path, script, "check-reuse")
        assert restored.returncode == 0, restored.stderr
        assert restored.stdout == expected.stdout
        assert b"mode=warm-cache" in restored.stderr
        assert f" layout_hits={hits} ".encode() in restored.stderr
        assert b"stencil_reused=1" in restored.stderr
        # A caller-only edit must not lose the site in the next generation.
        before = wait_for_publication(tmp_path)
        with script.open("a") as stream:
            stream.write("\n# invalidate only the enclosing module\n")
        assert invoke(tmp_path, script).stdout == expected.stdout
        wait_for_publication(tmp_path, before)
        retrained = invoke(tmp_path, script, "check-reuse")
        assert retrained.returncode == 0, retrained.stderr
        assert b"mode=warm-cache" in retrained.stderr
        assert b"stencil_reused=1" in retrained.stderr

    # A broken optional hint must leave the ordinary warm pack usable.
    for hint in (tmp_path / "cache").rglob("layouts"):
        hint.write_bytes(b"")
    fallback = invoke(tmp_path, script)
    assert (fallback.returncode, fallback.stdout) == (0, expected.stdout)
    assert b"mode=warm-cache" in fallback.stderr and b"layout_hits=" not in fallback.stderr


def test_packed_records_without_other_warm_entries(tmp_path, monkeypatch):
    suite = runpy.run_path(str(ROOT.parent / "tools/bench_suite.py"))
    script = tmp_path / "app.py"
    script.write_text(suite["WORKLOADS"]["10_ray_oop"] + "\nprint(run())\n")
    expected = invoke(tmp_path, script, plain=True)
    assert expected.returncode == 0
    assert invoke(tmp_path, script).stdout == expected.stdout
    # A layout-only application is ready when the foreground exits.
    # It has neither LLVM feedback nor a generation directory to populate.
    (ready,) = (tmp_path / "cache").rglob("ready")
    _, generation, names, inputs, _, watch, route = marshal.loads(ready.read_bytes())
    assert not watch and route == "monitor"
    assert not names and not inputs
    assert not (ready.parent / generation).exists()
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    warm = invoke(tmp_path, script)
    assert (warm.returncode, warm.stdout) == (0, expected.stdout)
    assert b"mode=tier0 stencils=1(run)" in warm.stderr
    assert b" hits=1 " in warm.stderr


def assert_hot_warm(tmp_path, output, module="__main__"):
    warm = invoke(tmp_path, "--stats", "app.py")
    assert (warm.returncode, warm.stdout) == (0, output)
    assert f"mode=warm-cache modules=[{module}] hits=1 ".encode() in warm.stderr


def test_linked_walk_survives_discovery_and_second_launch(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("""
class Row:
    def __init__(self, link):
        self.link = link
        self.hidden = True

    def skip(self):
        return self.hidden

def first_visible(row):
    while row is not None:
        if row.skip():
            row = row.link
        else:
            return row

tail = Row(None)
tail.hidden = False
head = Row(Row(Row(tail)))
# Give the predicate monitoring state before native installation.
assert head.skip()
print(first_visible(head) is tail)
""")
    for _ in range(2):
        run = invoke(tmp_path, "--stats", script)
        assert run.returncode == 0 and run.stdout.strip() == b"True", run.stderr
        assert b"first_visible[indexed]" in run.stderr and b" hits=1 " in run.stderr, run.stderr


def test_tuning_skips_inactive_layouts_but_still_reads_stdout():
    from recompyler._run_tuning import _sample
    import hashlib

    for stat in ("", " layout_hits=0"):
        command = [sys.executable, "-c", "import sys; print('ok', end=''); "
                   f"print('[recompyler] mode=tier0 modules=[]{stat} wall=2ms', file=sys.stderr)"]
        assert _sample(command, os.environ, "tier0") == (None, hashlib.sha256(b"ok").digest())


def test_tuning_can_keep_layouts_without_trained_functions(tmp_path, monkeypatch):
    from recompyler import _run_tuning

    suite = runpy.run_path(str(ROOT.parent / "tools/bench_suite.py"))
    script = tmp_path / "app.py"
    script.write_text(suite["WORKLOADS"]["10_ray_oop"] + WORK + RUN + "\nprint(run())\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path / "cache"))
    cold = invoke(tmp_path, script)
    assert cold.returncode == 0
    wait_for_publication(tmp_path)
    sample = _run_tuning._sample
    costs = {"layouts": 5, "native": 10, "bypass": 15}

    def timed(command, env, expected_mode=None):
        _, output = sample(command, env, expected_mode)
        return costs[env["_RECOMPYLER_TUNE_TRIAL"].split(":")[0]], output

    monkeypatch.setattr(_run_tuning, "_sample", timed)
    _run_tuning.tune_script(script, [])
    warm = invoke(tmp_path, "--stats", script)
    assert (warm.returncode, warm.stdout) == (0, cold.stdout)
    assert b"mode=tier0" in warm.stderr and b"layout_hits=1 " in warm.stderr
    assert b"mode=warm-cache" in invoke(tmp_path, "--stats", script, "other").stderr
    costs["native"] = 2
    _run_tuning.tune_script(script, [])
    assert b"mode=warm-cache" in invoke(tmp_path, "--stats", script).stderr


def test_tuned_route_is_scoped_and_can_be_reversed(tmp_path, monkeypatch):
    from recompyler import _run_tuning

    script = tmp_path / "app.py"
    script.write_text(WORK + "\nprint(hot(2000))\n")
    initial = invoke(tmp_path, "app.py", "small")
    assert initial.returncode == 0
    wait_for_publication(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path / "cache"))
    native_times = [12] * 5
    output = b"deterministic"

    def sample(command, env, expected_mode=None):
        if expected_mode:
            return 0, output
        if env["_RECOMPYLER_TUNE_TRIAL"].startswith("native:"):
            return native_times.pop(0), output
        return 10, output

    monkeypatch.setattr(_run_tuning, "_sample", sample)
    def mode(arg):
        run = invoke(tmp_path, "--stats", "app.py", arg)
        assert (run.returncode, run.stdout) == (0, initial.stdout)
        return run.stderr

    assert _run_tuning.tune_script(script, ["small"]) == 0
    assert b"mode=tuned-passthrough" in mode("small")
    assert b"mode=warm-cache" in mode("large")
    native_times[:] = [8, 12, 8, 12, 8]
    _run_tuning.tune_script(script, ["small"])
    assert b"mode=tuned-passthrough" in mode("small")
    native_times[:] = [8] * 5
    _run_tuning.tune_script(script, ["small"])
    assert b"mode=warm-cache" in mode("small")
    native_times[:] = [12] * 5
    _run_tuning.tune_script(script, ["small"])
    script.write_text(script.read_text() + "# edited\n")
    assert b"mode=tuned-passthrough" not in mode("small")


@pytest.mark.parametrize("imported", [False, True])
def test_function_tuning_preserves_the_other_entry_and_checks_stdout(tmp_path, monkeypatch, imported):
    from recompyler import _run_tuning

    body = WORK + WORK.replace("hot", "other").replace("% 47", "% 49")
    if imported:
        (tmp_path / "kernels.py").write_text(body)
        body = "from kernels import hot, other\n"
    script = tmp_path / "app.py"
    script.write_text(body + "\nprint(hot(2000), other(2000))\n")
    initial = invoke(tmp_path, script, "small")
    assert initial.returncode == 0, initial.stderr
    wait_for_publication(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("RECOMPYLER_LIBRARY_CACHE", str(tmp_path / "cache"))

    def check(arg, count):
        run = invoke(tmp_path, "--stats", script, arg)
        assert (run.returncode, run.stdout) == (0, initial.stdout)
        assert f"hits={count} ".encode() in run.stderr, run.stderr
        assert (b"excluded=1 " in run.stderr) == (count == 1)

    check("small", 2)
    # Only the clock is synthetic. Each route executes the real script and
    # checks the native loader's selected mode and the reference output.
    sample = _run_tuning._sample
    def timed(command, env, expected_mode=None):
        _, output = sample(command, env, expected_mode)
        route = env["_RECOMPYLER_TUNE_TRIAL"].split(":")[0]
        return {"exclude": 5, "native": 10, "bypass": 20}[route], output

    monkeypatch.setattr(_run_tuning, "_sample", timed)
    _run_tuning.tune_script(script, ["small"], functions=1)
    check("small", 1)
    check("large", 2)

    def inconsistent(command, env, expected_mode=None):
        if env["_RECOMPYLER_TUNE_TRIAL"].startswith("exclude:"):
            return 1, b"different"
        return 2, b"expected"
    monkeypatch.setattr(_run_tuning, "_sample", inconsistent)
    with pytest.raises(RuntimeError, match="stdout changed"):
        _run_tuning.tune_script(script, ["small"], functions=1)
    check("small", 1)
    monkeypatch.setattr(_run_tuning, "_sample", timed)
    _run_tuning.tune_script(script, ["small"])
    check("small", 2)


@pytest.mark.parametrize("entry", [True, False], ids=["main", "import"])
def test_run_trains_and_delivers_only_executed_functions(tmp_path, entry):
    if entry:
        body = WORK
    else:
        (tmp_path / "run_helper.py").write_text(WORK)
        body = "from run_helper import hot\n"
    (tmp_path / "app.py").write_text("import sys\n" + body + RUN)

    cold = invoke(tmp_path, "app.py")
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, b"45935\r\n", b"")
    wait_for_publication(tmp_path)
    pack, = (tmp_path / "cache").rglob("*.typed-module")
    with pack.open("rb") as stream:
        size = int.from_bytes(stream.read(4), "little")
        stream.read(32)  # Header digest.
        _, module, _, functions = marshal.loads(stream.read(size), allow_code=False)
    assert {name for name, _ in functions} == {"hot"}
    assert module == ("__main__" if entry else "run_helper")
    assert_hot_warm(tmp_path, cold.stdout, module)


def test_distinct_package_owners_share_compilation_and_rebind(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    cache = tmp_path / "cache"
    before = None
    shared = {}
    for package, function, bias in (("prices", "quote", 3), ("ledger", "amount", 3),
                                    ("invoice", "bill", 7), ("reports", "charge", 3)):
        folder = tmp_path / package
        folder.mkdir()
        (folder / "__init__.py").write_text("")
        (folder / "util.py").write_text(
            f"def {function}(x, y):\n    return (x + y) * y + {bias}\n")
        script = tmp_path / (package + "_app.py")
        script.write_text(f"from {package}.util import {function}\n"
                          f"print(sum(map({function}, range(4000), range(4000))))\n")
        expected = invoke(tmp_path, script, plain=True)
        assert expected.returncode == 0
        cold = invoke(tmp_path, script)
        assert (cold.returncode, cold.stdout) == (0, expected.stdout)
        before = wait_for_publication(tmp_path, before)
        warm = invoke(tmp_path, "--stats", script)
        assert (warm.returncode, warm.stdout) == (0, expected.stdout)
        assert f"mode=warm-cache modules=[{package}.util] hits=4000 ".encode() in warm.stderr
        records = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in cache.rglob("*.rp*")
                   if p.suffix in (".rpk", ".rpi", ".rpo")}
        if package in ("prices", "invoice"):
            assert sorted(p.suffix for p in records.keys() - shared.keys()) == [".rpi", ".rpk", ".rpo"]
        else:
            assert records == shared
        shared = records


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

    source.write_text(source.read_text().replace("(i ** 3)", "((2 * i) ** 3)"))
    cold = invoke(tmp_path, "app.py")
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, b"45906\r\n", b"")
    wait_for_publication(tmp_path, before)
    assert_hot_warm(tmp_path, cold.stdout, "__main__" if entry else "run_helper")


def test_training_does_not_import_script_named_recompyler(tmp_path):
    source = tmp_path / "app"
    source.mkdir()
    (source / "recompyler.py").write_text("print('application')\n" + WORK + "hot(2000)\n")
    result = invoke(tmp_path, "app/recompyler.py")
    assert (result.returncode, result.stdout, result.stderr) == (0, b"application\r\n", b"")
    wait_for_publication(tmp_path)


def test_short_script_skips_ineligible_tier0_matcher(tmp_path):
    (tmp_path / "app.py").write_text("""\
import math
import sys

def compute():
    return math.lcm(*range(1, 6))

result = compute()
print(result, 'recompyler._tier0_match' in sys.modules)
""")
    for _ in range(2):
        result = invoke(tmp_path, "app.py")
        assert (result.returncode, result.stdout, result.stderr) == (0, b"60 False\r\n", b"")
    assert not (tmp_path / "cache").exists()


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


@pytest.mark.parametrize("module", ["__main__", "run_helper"])
@pytest.mark.parametrize("damage", ["truncate", "remove"])
def test_damaged_pack_retrains_silently(tmp_path, module, damage, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    body = WORK
    if module != "__main__":
        (tmp_path / "run_helper.py").write_text(WORK)
        body = "from run_helper import hot\n"
    (tmp_path / "app.py").write_text("import sys\n" + body + RUN)
    assert invoke(tmp_path, "app.py").returncode == 0
    before = wait_for_publication(tmp_path)

    pack, = (tmp_path / "cache").rglob("*.typed-module")
    if damage == "remove":
        pack.unlink()
    else:
        pack.write_bytes(b"damaged")
    cold = invoke(tmp_path, "app.py")
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, b"45935\r\n", b"")
    wait_for_publication(tmp_path, before)
    assert_hot_warm(tmp_path, cold.stdout, module)


def test_concurrent_trainers_publish_complete_pack(tmp_path):
    (tmp_path / "app.py").write_text("import sys\n" + WORK + RUN)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: invoke(tmp_path, "app.py"), range(3)))
    assert all((item.returncode, item.stdout) == (0, b"45935\r\n") for item in results)
    wait_for_publication(tmp_path)
    assert_hot_warm(tmp_path, b"45935\r\n")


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


def test_snapshot_gets_method_hints_without_ctypes(tmp_path, monkeypatch):
    from types import ModuleType
    import dis
    from _recompyler_run import _snapshot

    module = ModuleType("training_example")
    path = tmp_path / "training_example.py"
    path.write_text("""\
class Sample:
    def length(self):
        return 1

def measure(obj, text):
    return obj.length() + text.startswith("abc")
""")
    module.__file__ = str(path)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(compile(path.read_bytes(), str(path), "exec"), vars(module))
    obj = module.Sample()
    for _ in range(80):
        assert module.measure(obj, "abc") == 2
    code = module.measure.__code__
    offsets = {op.argval: op.offset for op in dis.get_instructions(code) if op.opname == "LOAD_ATTR"}
    monkeypatch.setitem(sys.modules, "ctypes", None)
    counts = {id(code): (lambda: code, {(1, None): 80})}
    job = _snapshot(counts, 16, str(path))
    functions = job[module.__name__][2]
    hints = dict(functions[id(module.measure)][1][0][3])
    assert hints[offsets["length"]] == id(module.Sample.length)
    assert hints[offsets["startswith"]] == ("cmethod", "str", "startswith")


def test_warm_run_chkstk_mathless_dict_int_and_offline_methods(tmp_path):
    # No `import math` anywhere: verifies WarmMathMissing sentinel, __chkstk
    # shadow-list packs, dict[int] inline probe, and offline method inlining.
    (tmp_path / "work.py").write_text("""\
class Vec3:
    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z

    def norm2(self):
        return self.x * self.x + self.y * self.y + self.z * self.z

def reverse_swaps(n):
    a = list(range(n))
    b = list(range(n))
    total = 0
    for _ in range(80):
        for i in range(n):
            a[i] = b[i]
        i = 0
        j = n - 1
        while i < j:
            t = a[i]
            a[i] = a[j]
            a[j] = t
            i += 1
            j -= 1
        total += a[0] + a[n - 1]
    return total

def collatz_memo(limit):
    memo = {1: 0}
    total = 0
    for n in range(1, limit):
        x = n
        steps = 0
        while x not in memo:
            if (x & 1) == 0:
                x >>= 1
            else:
                x = 3 * x + 1
            steps += 1
        d = steps + memo[x]
        memo[n] = d
        total += d
    return total

def sum_norms(vs):
    s = 0.0
    for v in vs:
        s += v.norm2()
    return s
""")
    script = tmp_path / "app.py"
    script.write_text("""\
import sys
import work as w

r1 = w.reverse_swaps(40)
r2 = w.collatz_memo(400)
vs = [w.Vec3(float(i), float(i) + 1.0, float(i) + 2.0) for i in range(120)]
r3 = sum(w.sum_norms(vs) for _ in range(2))
print(f'{r1} {r2} {r3:.2f}')
for finder in sys.meta_path:
    if type(finder).__name__ == '_TypedCacheSession':
        print(finder.stats['loaded'], finder.stats['rejected'], file=sys.stderr)
""")
    plain = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, script)
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, plain.stdout, plain.stderr)
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, script)
    assert (warm.returncode, warm.stdout) == (0, plain.stdout)
    loaded, rejected = map(int, warm.stderr.decode().strip().split())
    assert loaded >= 3 and rejected == 0


def test_lookup_uses_executing_globals_even_for_shared_code(monkeypatch):
    from types import FunctionType
    from recompyler import _run_training as runner

    def probe():
        return sys._getframe()

    code = probe.__code__
    ns1, ns2 = {"sys": sys}, {"sys": sys}
    first = ns1["probe"] = FunctionType(code, ns1)
    second = ns2["probe"] = FunctionType(code, ns2)
    cache = {}
    assert runner._find_function(code, cache, first()) is first
    assert runner._find_function(code, cache, second()) is second
    # An unbound function should miss without visiting unrelated modules.
    seen = []
    monkeypatch.setattr(runner, "_functions", lambda ns: seen.append(ns) or ())
    third = FunctionType(code, {"sys": sys})
    assert runner._find_function(code, cache, third()) is None
    assert len(seen) == 1 and seen[0] is third.__globals__


@pytest.mark.parametrize("pause_inside", [False, True])
def test_auto_jit_delay_starts_with_hot_work_and_rearms_loop(tmp_path, pause_inside):
    # Same elapsed delay, either before the loop or after its initial
    # monitoring budget is exhausted. Only the latter should import LLVM.
    (tmp_path / "dependency.py").write_text(
        "import time\n" + ("" if pause_inside else "time.sleep(0.45)\n")
    )
    script = tmp_path / "app.py"
    script.write_text(f"""\
import dependency, time
def body(n):
    total = 0
    for i in range(n):
        if i == {100 if pause_inside else -1}:
            time.sleep(0.45)
        total += i ** 3 % 47
    return total
print(body(100000))
""")
    run = invoke(tmp_path, "--stats", "app.py")
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == b"2299970"
    assert (b"tier1_jit=1(body)" in run.stderr) == pause_inside, run.stderr
    wait_for_publication(tmp_path)


def test_run_jit_flag_cold_tierup_and_warm_cache(tmp_path):
    script = tmp_path / "jit_app.py"
    script.write_text("""\
import sys

def mandel(w, h, max_iter):
    total = 0
    inv_w = 3.0 / w
    inv_h = 2.0 / h
    for py in range(h):
        ci = py * inv_h - 1.0
        for px in range(w):
            cr = px * inv_w - 2.0
            zr = 0.0
            zi = 0.0
            it = 0
            while it < max_iter:
                zr2 = zr * zr
                zi2 = zi * zi
                if zr2 + zi2 > 4.0:
                    break
                zi = 2.0 * zr * zi + ci
                zr = zr2 - zi2 + cr
                it += 1
            total += it
    return total

print(mandel(80, 60, 40))
for finder in sys.meta_path:
    if type(finder).__name__ == '_TypedCacheSession':
        print(finder.stats['loaded'], finder.stats['rejected'], file=sys.stderr)
""")
    plain = invoke(tmp_path, script, plain=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHON_JIT="0",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    cold = subprocess.run(
        [sys.executable, "-m", "recompyler", "run", "--jit", str(script)],
        cwd=tmp_path, env=env, capture_output=True, timeout=60,
    )
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, plain.stdout, plain.stderr)
    wait_for_publication(tmp_path)
    warm = subprocess.run(
        [sys.executable, "-m", "recompyler", "run", "--jit", str(script)],
        cwd=tmp_path, env=env, capture_output=True, timeout=30,
    )
    assert (warm.returncode, warm.stdout) == (0, plain.stdout)
    loaded, rejected = map(int, warm.stderr.decode().strip().split())
    assert loaded >= 1 and rejected == 0


def test_fixed_kernels_preserve_slot_reuse_and_negative_zero(tmp_path):
    (tmp_path / "app.py").write_text("""\
import array
def same(a):
    s = 0
    for s in range(len(a)):
        s += a[s]
    return s

def empty(a):
    s = -0.0
    for i in range(len(a)):
        s += a[i]
    return s

def index(a):
    s = 0
    for a in range(len(a)):
        s += a[a]
    return s

print(same([10, 20, 30]))
print(empty(array.array('d')).hex())
try:
    print(index([1, 2]))
except TypeError:
    print('TypeError')
""")
    plain = invoke(tmp_path, "app.py", plain=True)
    cold = invoke(tmp_path, "--stats", "app.py")
    assert cold.returncode == plain.returncode == 0, cold.stderr
    assert cold.stdout == plain.stdout
    assert b"tier0_c=" not in cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", "app.py")
    assert warm.returncode == 0 and warm.stdout == plain.stdout, warm.stderr


def test_buffer_kernels_respect_python_indexing_and_scalar_types():
    import array
    from _recompyler_adapter import adapter
    from recompyler._tier0_match import match_tier0
    from recompyler._stencil_compile import compile_stencil

    def total(a):
        s = 0
        for i in range(len(a)):
            s += a[i]
        return s

    class Offset(array.array):
        def __getitem__(self, index):
            return super().__getitem__(index) + 100

    calls = []

    class Sequence:
        def __buffer__(self, flags):
            calls.append(flags)
            return memoryview(b"xyz")
        def __len__(self):
            return 3
        def __getitem__(self, index):
            return 1

    for install, spec in ((adapter.install_tier0, match_tier0(total)),
                          (adapter.install_stencil, compile_stencil(total))):
        assert spec is not None
        handle = install(total, *spec)
        try:
            assert total(Offset("q", [1, 2, 3])) == 306
            assert total(Sequence()) == 3
            assert not calls
        finally:
            handle.close()


def test_numeric_buffers_match_python_on_cold_and_warm_runs(tmp_path):
    pytest.importorskip("numpy")
    script = tmp_path / "buffers.py"
    script.write_text("""\
import array, random
import numpy as np

def isum(a):
    s = 0
    for i in range(len(a)):
        s += a[i]
    return s

def fsum(a):
    s = 0.0
    for i in range(len(a)):
        s += a[i]
    return s

def dot(a, b):
    s = 0.0
    for i in range(len(a)):
        s += a[i] * b[i]
    return s

def sax(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + y[i]

def add(x, y, z):
    for i in range(len(x)):
        z[i] = x[i] + y[i]

rng = random.Random(48)
for n in (0, 1, 2, 7, 16, 63, 254, 255, 256, 257, 512, 513, 1000):
    values = [rng.randrange(-1000, 1000) for _ in range(n)]
    q = array.array('q', values)
    d = array.array('d', (x / 3 for x in values))
    samples = [
        values, tuple(values), q, memoryview(q), memoryview(q)[::2],
        d, memoryview(d), list(d), array.array('f', d), array.array('l', values),
        array.array('i', values), bytes(n), bytearray(n), np.array(values, dtype=np.int64),
        np.array(d, dtype=np.float32), np.array(d, dtype=np.float64),
        [-0.0] * n, [2**63 - 1] * n, array.array('q', [2**63 - 1] * n),
        array.array('q', [-(2**63)] * n),
    ]
    for j, sample in enumerate(samples):
        for result in (isum(sample), fsum(sample), dot(sample, sample)):
            print(n, j, type(result).__name__, repr(result))
    for start, end in ((0, 1), (1, 0), (0, 0)):
        source = array.array('d', d)
        x = memoryview(source)[start:start + max(0, n - 1)]
        y = memoryview(source)[end:end + max(0, n - 1)]
        sax(0.25, x, y)
        print(n, start, end, 'sax', source.tobytes().hex())
        add(x, x, y)
        print(n, start, end, 'add', source.tobytes().hex())
""")
    plain = invoke(tmp_path, script, plain=True)
    assert plain.returncode == 0 and len(plain.stdout.splitlines()) == 858, plain.stderr
    for mode in (b"cold", b"warm-cache"):
        result = invoke(tmp_path, "--stats", script)
        assert result.returncode == 0 and b"mode=" + mode in result.stderr, result.stderr
        assert result.stdout == plain.stdout
        if mode == b"cold":
            assert b"tier0_c=" in result.stderr
            wait_for_publication(tmp_path)


def test_tier0_preserves_numpy_scalar_type():
    np = pytest.importorskip("numpy")
    from _recompyler_adapter import adapter
    from recompyler._tier0_match import match_tier0

    def total(a):
        s = 0
        for i in range(len(a)):
            s += a[i]
        return s

    values = np.array([2**24, 1, -(2**24)], dtype=np.float32)
    expected = total(values)
    handle = adapter.install_tier0(total, *match_tier0(total))
    try:
        actual = total(values)
        assert (type(actual), actual) == (type(expected), expected)
    finally:
        handle.close()


def test_tier0_zero_llvm_kernels_exactness_and_fallbacks():
    import array
    from _recompyler_adapter import adapter
    from recompyler._tier0_match import match_tier0

    if not hasattr(adapter, "install_tier0"):
        pytest.skip("requires fork adapter with Tier-0 kernels")

    def sum_i(a):
        s = 0
        for i in range(len(a)):
            s += a[i]
        return s

    def sum_f(a):
        s = 0.0
        for i in range(len(a)):
            s += a[i]
        return s

    def dot_f(a, b):
        s = 0.0
        for i in range(len(a)):
            s += a[i] * b[i]
        return s

    def saxpy_d(alpha, x, y):
        for i in range(len(x)):
            y[i] = alpha * x[i] + y[i]

    def add_d(x, y, z):
        for i in range(len(x)):
            z[i] = x[i] + y[i]

    ad = array.array("d", [float(i) * 0.125 for i in range(600)])
    bd = array.array("d", [float(i) * 0.25 + 1.0 for i in range(600)])
    aq = array.array("q", list(range(-200, 400)))
    want_si = sum_i(aq)
    want_sf = sum_f(ad)
    want_dot = dot_f(ad, bd)
    y_ref = array.array("d", bd)
    saxpy_d(0.35, ad, y_ref)
    z_ref = array.array("d", [0.0] * len(ad))
    add_d(ad, bd, z_ref)

    handles = []
    for fn in (sum_i, sum_f, dot_f, saxpy_d, add_d):
        spec = match_tier0(fn)
        assert spec is not None
        handles.append(adapter.install_tier0(fn, *spec))
    try:
        assert sum_i(aq) == want_si
        assert sum_i(list(aq)) == want_si
        assert sum_i(memoryview(aq)) == want_si
        assert sum_f(ad) == want_sf
        assert dot_f(ad, bd) == want_dot
        assert dot_f(memoryview(ad), memoryview(bd)) == want_dot
        y_t0 = array.array("d", bd)
        saxpy_d(0.35, ad, y_t0)
        assert y_t0.tobytes() == y_ref.tobytes()
        z_t0 = array.array("d", [0.0] * len(ad))
        add_d(ad, bd, z_t0)
        assert z_t0.tobytes() == z_ref.tobytes()
        # Overflow to Python bigint and short-buffer IndexError must fall back cleanly.
        assert sum_i(array.array("q", [1 << 62] * 300)) == (1 << 62) * 300
        with pytest.raises(IndexError):
            dot_f(ad, array.array("d", [1.0] * 4))
    finally:
        for handle in handles:
            handle.close()


def test_tier0_stencil_engine_exactness_and_fallbacks():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import ST_ARG_F64, ST_ARG_I64, compile_stencil

    if not hasattr(adapter, "install_stencil"):
        pytest.skip("requires fork adapter with Tier-0 stencil engine")

    sqrt_ns = {}
    exec("from math import sqrt\ndef my_sqrt(x):\n    return sqrt(x)\n", sqrt_ns)
    my_sqrt = sqrt_ns["my_sqrt"]

    def mandel_small(w, h, max_iter):
        total = 0
        inv_w = 3.0 / w
        inv_h = 2.0 / h
        for py in range(h):
            ci = py * inv_h - 1.0
            for px in range(w):
                cr = px * inv_w - 2.0
                zr = 0.0
                zi = 0.0
                it = 0
                while it < max_iter:
                    zr2 = zr * zr
                    zi2 = zi * zi
                    if zr2 + zi2 > 4.0:
                        break
                    zi = 2.0 * zr * zi + ci
                    zr = zr2 - zi2 + cr
                    it += 1
                total += it
        return total

    def scan_ascii(text):
        digits = 0
        alpha = 0
        other = 0
        for c in text:
            o = ord(c)
            if 48 <= o <= 57:
                digits += 1
            elif (65 <= o <= 90) or (97 <= o <= 122):
                alpha += 1
            else:
                other += 1
        return digits * 11 + alpha * 17 + other * 3

    def xor_mix(n, seed):
        s = seed
        inside = 0
        scale = 1.0 / 4294967296.0
        for _ in range(n):
            s ^= (s << 13) & 0xFFFFFFFF
            s ^= (s >> 17)
            s ^= (s << 5) & 0xFFFFFFFF
            x = s * scale
            if x <= 0.5:
                inside += 1
        return 2.0 * inside / n

    def ovf_add(a, b):
        return a + b

    def div_mod(a, b):
        return (a // b) * 100 + (a % b)

    def nan_cmp(x, y):
        if x < y:
            return 1
        if x <= y:
            return 2
        if x > y:
            return 3
        if x == y:
            return 4
        if x != y:
            return 5
        return 6

    want_mandel = mandel_small(40, 30, 30)
    sample = '{"id":12345,"name":"Alpha_Beta"}\n' * 20
    want_ascii = scan_ascii(sample)
    want_non_ascii = scan_ascii('{"k":"caf\xe9"}')
    want_mix = xor_mix(2000, 2463534242)

    handles = []
    try:
        for fn, ak in (
            (mandel_small, None),
            (scan_ascii, None),
            (xor_mix, None),
            (ovf_add, [ST_ARG_I64, ST_ARG_I64]),
            (div_mod, [ST_ARG_I64, ST_ARG_I64]),
            (my_sqrt, [ST_ARG_F64]),
            (nan_cmp, [ST_ARG_F64, ST_ARG_F64]),
        ):
            spec = compile_stencil(fn, arg_kinds=ak)
            assert spec is not None, fn.__name__
            handles.append(adapter.install_stencil(fn, *spec))

        assert mandel_small(40, 30, 30) == want_mandel
        assert scan_ascii(sample) == want_ascii
        assert scan_ascii('{"k":"caf\xe9"}') == want_non_ascii
        assert xor_mix(2000, 2463534242) == want_mix
        assert ovf_add(10, 20) == 30
        assert ovf_add(1 << 62, 1 << 62) == (1 << 63)
        assert ovf_add(1 << 100, 1) == (1 << 100) + 1
        for a, b in ((7, 3), (-7, 3), (7, -3), (-7, -3)):
            assert div_mod(a, b) == (a // b) * 100 + (a % b)
        with pytest.raises(ZeroDivisionError):
            div_mod(7, 0)
        assert my_sqrt(9.0) == 3.0
        with pytest.raises(ValueError):
            my_sqrt(-1.0)
        assert nan_cmp(float("nan"), 1.0) == 5
        assert nan_cmp(1.0, float("nan")) == 5
        assert nan_cmp(1.0, 2.0) == 1
        assert nan_cmp(2.0, 2.0) == 2
    finally:
        for handle in handles:
            handle.close()


def test_tier0_stencil_cold_no_llvm_and_warm_tier2_promotion(tmp_path):
    script = tmp_path / "stencil_run.py"
    script.write_text("""\
import sys

def mc_pi(n, seed):
    s = seed
    inside = 0
    scale = 1.0 / 4294967296.0
    for _ in range(n):
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= (s >> 17)
        s ^= (s << 5) & 0xFFFFFFFF
        x = s * scale
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= (s >> 17)
        s ^= (s << 5) & 0xFFFFFFFF
        y = s * scale
        if x * x + y * y <= 1.0:
            inside += 1
    return 4.0 * inside / n

def run():
    return f"{mc_pi(20000, 2463534242):.6f}"

print(run(), "llvmlite" in sys.modules)
for finder in sys.meta_path:
    if type(finder).__name__ == '_TypedCacheSession':
        print(finder.stats['loaded'], finder.stats['rejected'], file=sys.stderr)
""")
    plain = invoke(tmp_path, script, plain=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHON_JIT="0",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    cold = subprocess.run(
        [sys.executable, "-m", "recompyler", "run", "--no-jit", str(script)],
        cwd=tmp_path, env=env, capture_output=True, timeout=30,
    )
    assert (cold.returncode, cold.stdout, cold.stderr) == (0, plain.stdout, plain.stderr)
    assert b"False" in cold.stdout  # zero runtime llvmlite on cold Run #1
    wait_for_publication(tmp_path)
    warm = subprocess.run(
        [sys.executable, "-m", "recompyler", "run", str(script)],
        cwd=tmp_path, env=env, capture_output=True, timeout=30,
    )
    assert (warm.returncode, warm.stdout) == (0, plain.stdout)
    loaded, rejected = map(int, warm.stderr.decode().strip().split())
    assert loaded >= 1 and rejected == 0


@pytest.mark.parametrize("policy", ["auto", "full"])
@pytest.mark.parametrize("prefix", ["", '"module docstring"\n', '"doc"\nfrom __future__ import annotations\n'])
def test_leading_import_monitoring_resumes_before_implicit_call(tmp_path, monkeypatch, policy, prefix):
    monkeypatch.setenv("RECOMPYLER_DEPENDENCIES", policy)
    (tmp_path / "helper.py").write_text("""\
import sys
m = sys.monitoring
tool = next(i for i in (4, 3) if m.get_tool(i) == 'recompyler run')
at_import = bool(m.get_events(tool))
class Probe:
    def __add__(self, value):
        return bool(m.get_events(tool))
probe = Probe()
""")
    (tmp_path / "app.py").write_text(prefix + """\
import sys
from helper import probe, at_import
after = probe + 1
print(at_import, after)
""")
    proc = invoke(tmp_path, "app.py")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == [str(policy == "full").encode(), b"True"]


def test_late_callable_specialization_after_empty_calls(tmp_path):
    (tmp_path / "kernels.py").write_text("""\
import sys
from recompyler import _stencil_compile as sc

expand = sc._expand_bytecode
def count_decode(code, **kwargs):
    if code is apply.__code__:
        print("decoded apply", file=sys.stderr)
    return expand(code, **kwargs)

sc._expand_bytecode = count_decode

class Square:
    def __call__(self, x):
        return x * x

def square(x):
    return x * x

def apply(n, op):
    result = 0
    for i in range(n):
        result += op(i)
    return result

def workload():
    early = Square()
    total = 0
    for j in range(16):
        total += apply(0, early)
    for j in range(3):
        total += apply(100000, square)
    return total

def outer():
    return workload()
""")
    (tmp_path / "app.py").write_text("import kernels\nprint(kernels.outer())\n")
    plain = invoke(tmp_path, "app.py", plain=True)
    cold = invoke(tmp_path, "--stats", "app.py")
    assert cold.returncode == plain.returncode == 0, cold.stderr
    assert cold.stdout == plain.stdout
    assert b"stencils=1(apply)" in cold.stderr, cold.stderr
    assert cold.stderr.count(b"decoded apply") == 1, cold.stderr
    wait_for_publication(tmp_path)


def test_first_call_through_imported_wrapper_uses_stencil(tmp_path):
    (tmp_path / "kernels.py").write_text("""\
def total(n):
    s = 0
    for i in range(n):
        s += i * i
    return s

def unused(n):
    for i in range(n):
        n += i
    return n

def wrapper(n):
    if n < 0:
        return unused(n)
    return total(n)
""")
    script = tmp_path / "app.py"
    script.write_text("import kernels\nprint(kernels.wrapper(10000))\n")
    plain = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, "--stats", script)
    assert plain.returncode == cold.returncode == 0, cold.stderr
    assert plain.stdout == cold.stdout
    assert b"stencils=1(total)" in cold.stderr
    assert b"hits=1 " in cold.stderr, cold.stderr
    wait_for_publication(tmp_path)
    assert_hot_warm(tmp_path, plain.stdout, module="kernels")


@pytest.mark.parametrize("mixed,local", [(False, False), (True, False), (True, True)])
def test_imported_wrapper_restores_row_layout(tmp_path, monkeypatch, mixed, local):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    lib = tmp_path / "readings.py"
    source = """\
def weighted(rows):
    total = 0
    for i in range(len(rows)):
        row = rows[i]
        for j in range(len(row)):
            total += row[j] * (j + 1)
    return total

def report(rows):
    return weighted(rows)
"""
    lib.write_text(source)
    script = tmp_path / "app.py"
    caller = ("from readings import report\ndef run(rows):\n    return report(rows)\n"
              if local else "run = readings.report\n")
    script.write_text("""\
import readings, sys
rows = [[2, 3], [], [4, 5, 6]]
if 'shadow' in sys.argv:
    readings.range = lambda n: [0]
if 'wide' in sys.argv:
    rows[0][0] = 1 << 90
""" + caller + ("print(run(rows))\n" + WORK + RUN if mixed else
                "for _ in range(20): print(run(rows))\n"))

    def checked(*args):
        plain = invoke(tmp_path, script, *args, plain=True)
        result = invoke(tmp_path, script, *args)
        assert result.returncode == plain.returncode == 0, result.stderr
        assert result.stdout == plain.stdout
        return result.stderr

    cold = checked()
    assert b"weighted" in cold, cold
    before = wait_for_publication(tmp_path)
    warm = checked()
    hits = b"layout_hits=1 " if mixed else b"layout_hits=20 "
    assert hits in warm and b"stencil_reused=1" in warm, warm
    if mixed:
        assert b"entry='hot'" in warm and b"entry='weighted'" not in warm, warm
    for arg in ("shadow", "wide"):
        fallback = checked(arg)
        assert b"layout_hits=0 " in fallback, fallback
    lib.write_text(source.replace("j + 1", "j + 17"))
    assert b"mode=cold" in checked()
    wait_for_publication(tmp_path, before)
    assert hits in checked()


@pytest.mark.parametrize("imported", [False, True])
@pytest.mark.parametrize("sizes", [(500, 800), (500,), (3, 800), (500, 3)])
def test_object_loop_survives_mixed_pack_before_call_limit(tmp_path, monkeypatch, imported, sizes):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    lib = tmp_path / "rates.py"
    source = """\
def cost(keys, prices):
    amount = 0.0
    seen = {}
    for key in keys:
        if key not in seen:
            seen[key] = 1
            amount += prices[key]
    return amount

def report(keys, prices):
    return cost(keys, prices)
"""
    if imported:
        lib.write_text(source)
        source = "from rates import report\n"
    script = tmp_path / "app.py"
    script.write_text(source + f"sizes = {sizes!r}\n" + """\
import sys
class Prices(dict):
    def __getitem__(self, key):
        print('lookup', key)
        return super().__getitem__(key) + 1.5

prices = {'cat': 1.25, 'dog': 2.75}
keys = ['cat', 'dog', 'dog']
if 'override' in sys.argv:
    prices = Prices(prices)
if 'absent' in sys.argv:
    keys.append('fish')
try:
    for size in sizes:
        print(report(keys * size, prices))
except KeyError as exc:
    print('missing', exc.args)
""" + WORK + RUN)

    def checked(*args):
        plain = invoke(tmp_path, script, *args, plain=True)
        result = invoke(tmp_path, script, *args)
        assert result.returncode == plain.returncode == 0, result.stderr
        assert result.stdout == plain.stdout
        return result.stderr

    cold = checked()
    assert b"cost" in cold, cold
    wait_for_publication(tmp_path)
    warm = checked()
    assert b"entry='hot'" in warm, warm
    if len(sizes) == 1 or min(sizes) < 500:
        assert b"layout_hits=" not in warm, warm
        return
    assert b"layout_hits=2 " in warm and b"stencil_reused=1" in warm, warm
    for arg in ("override", "absent"):
        fallback = checked(arg)
        assert b"layout_hits=0 " in fallback, fallback


def test_imported_global_recipe_preserves_earlier_trained_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    lib = tmp_path / "billing.py"
    lib.write_text("""\
def charge(prices, keys):
    seen = {}
    total = 0.0
    for key in keys:
        if key not in seen:
            seen[key] = 1
            total += prices[key]
    return total

def report():
    choices = [str(i) for i in range(80)]
    prices = {key: i * 0.25 for i, key in enumerate(choices)}
    batch = [choices[(i * 3 + 7) % len(choices)] for i in range(12000)]
    total = 0.0
    for i in range(3):
        total += charge(prices, batch)
    return f"{total:.2f}"
""")
    script = tmp_path / "app.py"
    script.write_text("""\
import billing, sys
if 'replace' in sys.argv:
    billing.charge = lambda prices, keys: len(keys)
if 'dynamic' in sys.argv:
    vars(billing)[1] = 0
print(billing.report())
""")

    def checked(*args):
        plain = invoke(tmp_path, script, *args, plain=True)
        result = invoke(tmp_path, script, *args)
        assert result.returncode == plain.returncode == 0, result.stderr
        assert result.stdout == plain.stdout
        return result.stderr

    checked()
    wait_for_publication(tmp_path)
    warm = checked()
    assert b"layout_hits=3 " in warm and b"hits=4 " in warm, warm
    assert any(b"entry='report'" in line and b"attempts=1 " in line
               for line in warm.splitlines()), warm
    assert b"layout_hits=" not in checked("replace")
    assert b"layout_hits=3 " in checked("dynamic")


@pytest.mark.parametrize("exceptional", ["none", "tuple", "outer", "small"])
def test_row_feedback_requires_consistent_completed_list_reads(tmp_path, monkeypatch, exceptional):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    (tmp_path / "matrix.py").write_text("""\
def weighted(rows):
    total = 0
    for i in range(len(rows)):
        row = rows[i]
        for j in range(len(row)):
            total += row[j] * (j + 1)
    return total

def report(rows):
    return weighted(rows)
""")
    script = tmp_path / "app.py"
    script.write_text("""\
import matrix, sys
class Read:
    def __len__(self):
        return 1
    def __getitem__(self, index):
        print("item", index)
        return 123

rows = [list(range(80))] * 240
for i in range(20):
    values = rows
    if i == 4:
        mode = sys.argv[1]
        if mode == "tuple":
            values = [tuple(rows[0]), *rows[1:]]
        elif mode == "outer":
            values = tuple(rows)
        elif mode == "small":
            values = rows[:1]
        elif mode == "callback":
            values = [Read(), *rows[1:]]
        elif mode == "overflow":
            values = [[1 << 100], *rows[1:]]
    print(matrix.report(values))
""")

    def checked(mode):
        plain = invoke(tmp_path, script, mode, plain=True)
        result = invoke(tmp_path, script, mode)
        assert plain.returncode == result.returncode == 0, result.stderr
        assert result.stdout == plain.stdout
        return result.stderr

    cold = checked(exceptional)
    assert b"hits=20 " in cold, cold
    wait_for_publication(tmp_path)
    warm = checked("none")
    if exceptional == "none":
        assert b"entry='weighted'" in warm and b"attempts=20 deopts=0" in warm, warm
        assert b"layout_hits" not in warm
    else:
        assert b"layout_hits=20 " in warm and b"stencil_reused=1" in warm, warm
    checked("callback")
    checked("overflow")


@pytest.mark.parametrize("container", ["list", "tuple"])
def test_direct_numeric_iteration_survives_training(tmp_path, container, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    script = tmp_path / "app.py"
    script.write_text(f"""\
import sys
def weight(xs):
    total = 0
    for value in xs:
        total += value * value
    return total

class Override({container}):
    def __iter__(self):
        print("override")
        return iter((3, -4))

if sys.argv[1] == "changed":
    print(weight(Override([1, 2])))
    print(weight({container}([1 << 62, 7])))
    print(weight({container}([1.25, 2.5])))
else:
    print(weight({container}(range(int(sys.argv[1])))))
""")
    for size in ("5", "1300", "changed", "700"):
        expected = invoke(tmp_path, script, size, plain=True)
        actual = invoke(tmp_path, "--stats", script, size)
        assert expected.returncode == actual.returncode == 0, actual.stderr
        assert actual.stdout == expected.stdout
        if size != "changed":
            assert b" hits=1 " in actual.stderr or b" layout_hits=1 " in actual.stderr, actual.stderr
            assert b"retired=" not in actual.stderr
        if size == "5":
            wait_for_publication(tmp_path)
        elif size == "1300":
            assert b"stencil_reused=1" in actual.stderr, actual.stderr


@pytest.mark.parametrize("seed", ["empty", "none"])
def test_object_loop_trains_after_numeric_layout_misses(tmp_path, monkeypatch, seed):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "app.py"
    script.write_text("""\
import sys
class Item:
    pass

class Batch(list):
    pass

def score(rows, other):
    n = len(rows)
    for value in rows:
        if value != other:
            n += 2
    return n

items = [Item(), None, Item(), Item()]
rows = Batch(items * 12)
if sys.argv[1] == 'empty':
    print(score([], 1.25))
if sys.argv[1] == 'edit':
    Item.__ne__ = lambda self, other: other is None
print(sum(score(rows, items[i % 4]) for i in range(200)))
""")

    def checked(mode):
        plain = invoke(tmp_path, script, mode, plain=True)
        result = invoke(tmp_path, "--stats", script, mode)
        assert plain.returncode == result.returncode == 0, result.stderr
        assert plain.stdout == result.stdout
        return result.stderr

    cold = checked(seed)
    assert b"stencils=1(score)" in cold, cold
    if seed == "empty":
        assert b" hits=1 " in cold, cold
    wait_for_publication(tmp_path)
    warm = checked("none")
    assert b"entry='score'" in warm and b"attempts=200 deopts=0" in warm, warm
    checked("edit")


def test_warm_training_includes_late_sequence_feedback(tmp_path):
    # A scalar stencil can become eligible before either list kernel runs.
    # A premature snapshot leaves only the inner helper accelerated, or misses
    # the kernels entirely. Check native call counts instead of timing in CI.
    script = tmp_path / "app.py"
    script.write_text("""\
def scalar(n):
    s = 0
    for i in range(n):
        s += i * i
    return s

def weight(i, j):
    return 1.0 / (i + j + 1)

def apply(a, b):
    n = len(a)
    for i in range(n):
        total = 0.0
        for j in range(n):
            total += weight(i, j) * a[j]
        b[i] = total

def run():
    print(scalar(200000))
    a = [1.0] * 64
    b = [0.0] * 64
    for _ in range(20):
        apply(a, b)
    print(sum(b))

run()
""")
    plain = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, "--stats", script)
    assert plain.returncode == cold.returncode == 0, cold.stderr
    assert plain.stdout == cold.stdout
    assert b"apply" in cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script)
    assert (warm.returncode, warm.stdout) == (0, plain.stdout)
    assert b"mode=warm-cache" in warm.stderr
    assert b"retired=" not in warm.stderr
    hits = int(warm.stderr.split(b"hits=")[1].split()[0])
    assert 20 <= hits < 100, warm.stderr


def test_tier0_stencil_buffers_objects_inlining_and_transactional_rollback():
    import array
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil

    if not hasattr(adapter, "install_stencil"):
        pytest.skip("requires fork adapter with Tier-0 stencil engine")

    ns = {}
    exec("""\
from math import exp, sqrt

class Point:
    def __init__(self, x, y, mass):
        self.x = x
        self.y = y
        self.mass = mass

def eval_pair(i, j):
    ij = i + j
    return 1.0 / (ij * (ij + 1) // 2 + i + 1)

def matvec(u, out):
    n = len(u)
    for i in range(n):
        s = 0.0
        for j in range(n):
            s += eval_pair(i, j) * u[j]
        out[i] = s

def conv1d(src, dst, k0, k1, k2):
    n = len(src) - 1
    for i in range(1, n):
        dst[i] = k0 * src[i - 1] + k1 * src[i] + k2 * src[i + 1]

def exp_scale(x, out):
    n = len(x)
    s = 0.0
    for i in range(n):
        v = exp(x[i])
        out[i] = v
        s += v
    return s

def local_perm(n):
    a = list(range(n))
    b = [0] * n
    for i in range(n):
        b[i] = a[n - 1 - i]
    s = 0
    for i in range(n):
        s += b[i] * (i + 1)
    return s, b[-1]

def step_points(pts, dt, steps):
    n = len(pts)
    for _ in range(steps):
        for i in range(n):
            p1 = pts[i]
            for j in range(i + 1, n):
                p2 = pts[j]
                dx = p1.x - p2.x
                dy = p1.y - p2.y
                d2 = dx * dx + dy * dy
                mag = dt / (d2 * sqrt(d2))
                p1.x = p1.x - dx * p2.mass * mag
                p2.x = p2.x + dx * p1.mass * mag

def nudge_points(pts, dx):
    n = len(pts)
    for i in range(n):
        p = pts[i]
        p.x = p.x + dx
""", ns)

    Point = ns["Point"]
    matvec = ns["matvec"]
    conv1d = ns["conv1d"]
    exp_scale = ns["exp_scale"]
    local_perm = ns["local_perm"]
    step_points = ns["step_points"]
    nudge_points = ns["nudge_points"]

    # Reference outputs in plain CPython
    u = [float(i + 1) * 0.25 for i in range(24)]
    out_ref = [0.0] * 24
    matvec(u, out_ref)

    arr_x = array.array("d", [float(i % 7) * 0.2 - 0.5 for i in range(40)])
    arr_dst_ref = array.array("d", [0.0] * 40)
    conv1d(arr_x, arr_dst_ref, 0.25, 0.5, 0.25)

    # Aliased in-place conv1d(a, a, ...)
    alias_ref = array.array("d", arr_x)
    conv1d(alias_ref, alias_ref, 0.25, 0.5, 0.25)

    arr_out_ref = array.array("d", [0.0] * 40)
    exp_sum_ref = exp_scale(arr_x, arr_out_ref)

    perm_ref = local_perm(12)

    pts_ref = [Point(0.0, 0.0, 2.0), Point(1.5, 0.5, 0.5), Point(-1.0, 2.0, 0.25)]
    step_points(pts_ref, 0.001, 50)

    # Duplicate object alias reference (must add 2 * dx to dup_p.x)
    dup_p = Point(1.0, 2.0, 0.5)
    dup_ref = [dup_p, Point(2.5, -0.5, 0.25), dup_p]
    nudge_points(dup_ref, 0.25)
    dup_expected_x = dup_p.x

    handles = []
    try:
        for fn in (matvec, conv1d, exp_scale, local_perm, step_points, nudge_points):
            spec = compile_stencil(fn, require_loop=True)
            assert spec is not None, fn.__name__
            handles.append(adapter.install_stencil(fn, *spec))

        out_got = [0.0] * 24
        matvec(u, out_got)
        assert out_got == out_ref

        arr_dst_got = array.array("d", [0.0] * 40)
        conv1d(arr_x, arr_dst_got, 0.25, 0.5, 0.25)
        assert arr_dst_got.tobytes() == arr_dst_ref.tobytes()

        alias_got = array.array("d", arr_x)
        conv1d(alias_got, alias_got, 0.25, 0.5, 0.25)
        assert alias_got.tobytes() == alias_ref.tobytes()

        arr_out_got = array.array("d", [0.0] * 40)
        assert exp_scale(arr_x, arr_out_got) == exp_sum_ref
        assert arr_out_got.tobytes() == arr_out_ref.tobytes()

        assert local_perm(12) == perm_ref

        pts_got = [Point(0.0, 0.0, 2.0), Point(1.5, 0.5, 0.5), Point(-1.0, 2.0, 0.25)]
        step_points(pts_got, 0.001, 50)
        assert [p.x for p in pts_got] == [p.x for p in pts_ref]

        # Duplicate object ref in mutated list must decline cleanly and match CPython!
        dup_p2 = Point(1.0, 2.0, 0.5)
        dup_got = [dup_p2, Point(2.5, -0.5, 0.25), dup_p2]
        nudge_points(dup_got, 0.25)
        assert dup_p2.x == dup_expected_x

        # Transactional rollback checks: mid-loop exceptions must match CPython exact state!
        short_dst = array.array("d", [9.0] * 5)
        with pytest.raises(IndexError):
            conv1d(arr_x, short_dst, 0.25, 0.5, 0.25)
        # CPython writes indices 1..4 before raising IndexError at index 5; verify exact match!
        short_ref = array.array("d", [9.0] * 5)
        handles[1].close()
        handles.pop(1)
        with pytest.raises(IndexError):
            conv1d(arr_x, short_ref, 0.25, 0.5, 0.25)
        assert short_dst.tobytes() == short_ref.tobytes()

        ovf_in = array.array("d", [0.0, 1.0, 1000.0, 2.0])
        ovf_out = array.array("d", [0.0] * 4)
        with pytest.raises(OverflowError):
            exp_scale(ovf_in, ovf_out)
        assert ovf_out[0] == 1.0 and ovf_out[2] == 0.0

        bad_pts = [Point(1.0, 1.0, 1.0), Point(1.0, 1.0, 1.0)]
        with pytest.raises(ZeroDivisionError):
            step_points(bad_pts, 0.01, 3)
    finally:
        for h in handles:
            h.close()


def test_tier0_stencil_adversarial_soundness_and_fuzz():
    import array
    import math
    import random
    import struct
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import ST_ARG_F64, ST_ARG_I64, compile_stencil

    if not hasattr(adapter, "install_stencil"):
        pytest.skip("requires fork adapter with Tier-0 stencil engine")

    def bits(v):
        if type(v) is float:
            return ("float", struct.pack("<d", v))
        return (type(v).__name__, v)

    def run_ref_and_stencil(fn, cases, arg_kinds=None):
        refs = []
        for args in cases:
            try:
                refs.append(("ok", bits(fn(*args))))
            except Exception as e:
                refs.append(("err", type(e).__name__))
        spec = compile_stencil(fn, arg_kinds=arg_kinds)
        assert spec is not None, fn.__name__
        h = adapter.install_stencil(fn, *spec)
        try:
            for args, exp in zip(cases, refs):
                try:
                    got = ("ok", bits(fn(*args)))
                except Exception as e:
                    got = ("err", type(e).__name__)
                assert got == exp, f"{fn.__name__}{args}: got {got}, expected {exp}"
        finally:
            h.close()

    # 1. Exact int/int division at > 2^53 (1-ULP trap) + mixed int==float precision trap
    def int_truediv(a, b):
        return a / b

    def mixed_eq(a, b):
        return 1 if a == b else 0

    def mixed_lt(a, b):
        return 1 if a < b else 0

    big = (1 << 53) + 3
    run_ref_and_stencil(int_truediv, [
        (big, 3), (-big, 3), (big, -3), ((1 << 60) + 1, 3),
        (7, 2), (0, 1), (1, 0), (-(1 << 63), -1), (1 << 100, 3),
    ], [ST_ARG_I64, ST_ARG_I64])
    run_ref_and_stencil(mixed_eq, [
        ((1 << 53) + 1, float(1 << 53)),
        (1 << 53, float(1 << 53)),
        (-(1 << 53) - 1, float(-(1 << 53))),
        (0, -0.0), (1, float("nan")), (1, float("inf")),
    ], [ST_ARG_I64, ST_ARG_F64])
    run_ref_and_stencil(mixed_lt, [
        ((1 << 53) + 1, float(1 << 53)),
        ((1 << 53) - 1, float(1 << 53)),
        (0, -0.0), (1, float("nan")), (1, float("-inf")),
    ], [ST_ARG_I64, ST_ARG_F64])

    # 2. All int64 boundary values across every integer op
    int_edges = [-(1 << 63) - 1, -(1 << 63), -(1 << 63) + 1, -(1 << 62), -7, -1, 0, 1, 7, 62, 63, 64, (1 << 62), (1 << 63) - 1, (1 << 63)]
    def i_ops(a, b, mode):
        if mode == 0: return a + b
        if mode == 1: return a - b
        if mode == 2: return a * b
        if mode == 3: return a // b
        if mode == 4: return a % b
        if mode == 5: return a & b
        if mode == 6: return a | b
        if mode == 7: return a ^ b
        if mode == 8: return a << b
        if mode == 9: return a >> b
        if mode == 10: return -a
        return abs(a)

    i_cases = [(a, b, m) for m in range(12) for a in (-(1 << 63), -7, -1, 0, 1, 7, (1 << 62), (1 << 63) - 1)
               for b in (-7, -1, 0, 1, 3, 62, 63, 64)]
    run_ref_and_stencil(i_ops, i_cases, [ST_ARG_I64, ST_ARG_I64, ST_ARG_I64])

    # 3. IEEE-754 special floats (+0.0, -0.0, inf, -inf, nan, max, subnormal)
    ns_f = {}
    exec("""\
from math import exp, sin, cos, log, sqrt
def f_ops(a, b, mode):
    if mode == 0: return a + b
    if mode == 1: return a - b
    if mode == 2: return a * b
    if mode == 3: return a / b
    if mode == 4: return -a
    if mode == 5: return abs(a)
    if mode == 6: return sqrt(a)
    if mode == 7: return exp(a)
    if mode == 8: return sin(a)
    if mode == 9: return cos(a)
    return log(a)
""", ns_f)
    f_edges = [0.0, -0.0, 1.0, -1.0, 0.5, 1e-310, 1e308, 1000.0, -1000.0, float("inf"), float("-inf"), float("nan")]
    f_cases = [(a, b, m) for m in range(11) for a in f_edges for b in (0.0, -0.0, 1.5, float("inf"), float("nan"))]
    run_ref_and_stencil(ns_f["f_ops"], f_cases, [ST_ARG_F64, ST_ARG_F64, ST_ARG_F64])

    # 4. No silent int->float coercion on scalar/list args, and bool must decline
    def add_one(x):
        return x + 1
    run_ref_and_stencil(add_one, [(1.5,), (1,), (True,)], [ST_ARG_F64])

    def copy_seq(src, dst):
        for i in range(len(src)):
            dst[i] = src[i]
    spec_cp = compile_stencil(copy_seq, require_loop=True)
    h_cp = adapter.install_stencil(copy_seq, *spec_cp)
    try:
        li_src, li_dst = [1, 2, 3], [0, 0, 0]
        copy_seq(li_src, li_dst)
        assert li_dst == [1, 2, 3] and all(type(x) is int for x in li_dst)
        # Overlapping memoryview slice must decline cleanly and match CPython!
        mv_base_ref = array.array("d", [1.0, 2.0, 3.0, 4.0, 5.0])
        mv_base_got = array.array("d", [1.0, 2.0, 3.0, 4.0, 5.0])
        # Copy overlapping slice mv[0:4] -> mv[1:5]
        copy_seq(memoryview(mv_base_got)[:4], memoryview(mv_base_got)[1:])
        h_cp.close()
        h_cp = None
        copy_seq(memoryview(mv_base_ref)[:4], memoryview(mv_base_ref)[1:])
        assert mv_base_got.tobytes() == mv_base_ref.tobytes()
    finally:
        if h_cp is not None:
            h_cp.close()

    # 5. Adversarial @property / custom __getattribute__ must decline with exact side-effect counts!
    prop_reads = [0]
    class Tracked:
        def __init__(self, v):
            self._x = v
        @property
        def x(self):
            prop_reads[0] += 1
            return self._x
        @x.setter
        def x(self, v):
            self._x = v

    def sum_x(objs):
        s = 0.0
        for i in range(len(objs)):
            o = objs[i]
            s += o.x
        return s

    spec_sx = compile_stencil(sum_x, require_loop=True)
    h_sx = adapter.install_stencil(sum_x, *spec_sx)
    try:
        items = [Tracked(1.0), Tracked(2.0), Tracked(3.0)]
        assert sum_x(items) == 6.0
        assert prop_reads[0] == 3  # property getter ran exact count in CPython!
    finally:
        h_sx.close()

    # 6. Randomized differential fuzzing of generated loop+branch numeric functions (25 programs)
    rng = random.Random(20261127)
    for idx in range(25):
        op1 = rng.choice(["+", "-", "*", "//", "%", "^", "&", "|"])
        op2 = rng.choice(["+", "-", "*"])
        cmp_op = rng.choice(["<", "<=", "==", "!=", ">", ">="])
        src_fn = (
            f"def fuzz_{idx}(n, a, b):\n"
            f"    acc = 0\n"
            f"    facc = 0.25\n"
            f"    d = b\n"
            f"    if d == 0:\n"
            f"        d = 1\n"
            f"    for i in range(n):\n"
            f"        v = (a {op1} d) + i\n"
            f"        if v {cmp_op} a:\n"
            f"            acc += v\n"
            f"        else:\n"
            f"            acc -= i\n"
            f"        facc = facc {op2} (i * 0.125 + 0.5)\n"
            f"    if facc > 10.0:\n"
            f"        return acc\n"
            f"    return acc + 1\n"
        )
        fns = {}
        exec(src_fn, fns)
        fuzz_cases = [(rng.randint(-2, 12), rng.randint(-50, 50), rng.randint(-10, 10)) for _ in range(10)]
        run_ref_and_stencil(fns[f"fuzz_{idx}"], fuzz_cases, [ST_ARG_I64, ST_ARG_I64, ST_ARG_I64])


def test_tier0_automatic_generator_fusion(tmp_path):
    import array
    import math
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil

    if not hasattr(adapter, "install_stencil"):
        pytest.skip("requires fork adapter with Tier-0 stencil engine")

    def f_sum_filter(a, t):
        return sum(x * x for x in a if x > t)

    def f_sum_start(a):
        return sum((x * 2.0 for x in a), 1.5)

    def f_sum_direct(a):
        return sum(a)

    def f_sum_int(n):
        return sum(i * i for i in range(n) if i % 3 == 0)

    def f_max_gen(a):
        return max(x * x - x for x in a)

    def f_min_gen(a):
        return min(x * x - x for x in a)

    def f_any_gen(a, t):
        return any(x > t for x in a)

    def f_all_gen(a, t):
        return all(x > t for x in a)

    def f_chain(a, t):
        g1 = (x * x for x in a if x > 0.0)
        g2 = (y + 1.0 for y in g1 if y < t)
        return sum(g2)

    def f_for_gen(a, t):
        s = 0.0
        for y in (x * 2.0 for x in a if x > t):
            if y > 50.0:
                break
            s += y
        return s

    def f_nested_gen(a, b):
        return sum(x * y for x in a for y in b)

    class Body:
        def __init__(self, x, m):
            self.x = x
            self.m = m

    def f_obj_gen(bodies):
        return sum(b.x * b.m for b in bodies)

    xs = [float(i) * 0.25 - 10.0 for i in range(200)]
    ys = [float(i) * 0.1 for i in range(50)]
    arr = array.array("d", xs)
    bodies = [Body(float(i), 1.5) for i in range(100)]

    def verify(fn, args, *, expect_hit=True):
        expected = fn(*args)
        spec = compile_stencil(fn, require_loop=True)
        assert spec is not None, fn.__name__
        obs_buf = spec[5][4]
        h = adapter.install_stencil(fn, *spec)
        try:
            got = fn(*args)
            assert type(got) is type(expected)
            if isinstance(expected, float):
                if math.isnan(expected):
                    assert math.isnan(got)
                else:
                    assert got == expected
                    assert math.copysign(1.0, got) == math.copysign(1.0, expected)
            else:
                assert got == expected
            assert bool(obs_buf[0]) is expect_hit, fn.__name__
        finally:
            h.close()

    verify(f_sum_filter, (xs, 2.0))
    verify(f_sum_filter, (arr, 2.0))
    verify(f_sum_start, (xs,))
    verify(f_sum_direct, (xs,))
    # Exact CPython 3.14 Neumaier compensated float summation
    verify(f_sum_direct, ([1e16, 1.0, -1e16, 1.0],))
    verify(f_sum_int, (1000,))
    verify(f_max_gen, (xs,))
    verify(f_min_gen, (xs,))
    verify(f_any_gen, (xs, 35.0))
    verify(f_any_gen, (xs, 999.0))
    verify(f_all_gen, (xs, -20.0))
    verify(f_all_gen, (xs, 0.0))
    verify(f_chain, (xs, 50.0))
    verify(f_for_gen, (xs, 0.0))
    verify(f_nested_gen, (xs[:40], ys))
    verify(f_obj_gen, (bodies,))

    # Soundness edge cases: empty filter returns int 0, empty max raises ValueError, NaN falls back
    verify(f_sum_filter, (xs, 1e9), expect_hit=False)
    verify(f_max_gen, ([1.0, float("nan"), 2.0],), expect_hit=False)
    spec_max = compile_stencil(f_max_gen, require_loop=True)
    h_max = adapter.install_stencil(f_max_gen, *spec_max)
    try:
        with pytest.raises(ValueError):
            f_max_gen([])
    finally:
        h_max.close()

    # Guard invalidation: shadowing sum/any in module globals must decline cleanly
    ns = {}
    exec(
        "def s_fn(a):\n"
        "    return sum(x * 2.0 for x in a)\n"
        "def a_fn(a, t):\n"
        "    return any(x > t for x in a)\n",
        ns,
    )
    s_fn, a_fn = ns["s_fn"], ns["a_fn"]
    hs = adapter.install_stencil(s_fn, *compile_stencil(s_fn, require_loop=True))
    ha = adapter.install_stencil(a_fn, *compile_stencil(a_fn, require_loop=True))
    try:
        assert s_fn([1.0, 2.0]) == 6.0
        assert a_fn([1.0, 2.0], 1.5) is True
        ns["sum"] = lambda it: -999.0
        ns["any"] = lambda it: "shadowed"
        assert s_fn([1.0, 2.0]) == -999.0
        assert a_fn([1.0, 2.0], 1.5) == "shadowed"
    finally:
        hs.close()
        ha.close()

    # End-to-end zero-flag CLI run
    script = tmp_path / "gen_fusion.py"
    script.write_text(
        "import array, math\n"
        "def f_chain(a, t):\n"
        "    g1 = (x * x for x in a if x > 0.0)\n"
        "    g2 = (y + 1.0 for y in g1 if y < t)\n"
        "    return sum(g2)\n"
        "def f_any(a, t):\n"
        "    return any(x > t for x in a)\n"
        "a = array.array('d', [math.sin(i * 0.01) * 5.0 for i in range(1000)])\n"
        "print(f_chain(a, 10.0), f_any(a, 4.9), f_any(a, 99.0))\n",
        encoding="utf-8",
    )
    ref_run = invoke(tmp_path, str(script), plain=True)
    got_run = invoke(tmp_path, str(script))
    assert ref_run.returncode == 0 and got_run.returncode == 0
    assert got_run.stdout == ref_run.stdout


def test_numpy_fusion_after_scalar_call(tmp_path):
    pytest.importorskip("numpy")
    pytest.importorskip("llvmlite")
    (tmp_path / "app.py").write_text("""\
import numpy as np
def square_plus(x):
    return (x * x + 1.0) * (x - 2.0)
print(square_plus(3.0))
print(square_plus(np.arange(70000, dtype=np.float64)).tobytes().hex())
""")
    expected = invoke(tmp_path, "app.py", plain=True)
    actual = invoke(tmp_path, "--stats", "app.py")
    assert actual.returncode == expected.returncode == 0, actual.stderr
    assert actual.stdout == expected.stdout
    assert b"numpy_fused=1(square_plus)" in actual.stderr


def test_automatic_numpy_chain_fusion(tmp_path):
    np = pytest.importorskip("numpy")
    import math
    from _recompyler_adapter import adapter
    from recompyler._numpy_fusion import compile_fused_np

    if not hasattr(adapter, "install_fused_np"):
        pytest.skip("requires fork adapter with fused NumPy dispatcher")

    ns = {"np": np}
    exec(
        "def f_hypot(a, b):\n"
        "    return np.sqrt(a * a + b * b)\n"
        "def f_masked_sum(a, b, t):\n"
        "    y = np.sqrt(a * a + b * b)\n"
        "    return y[y > t].sum()\n"
        "def f_masked_mean(a, b, t):\n"
        "    y = np.sqrt(a * a + b * b)\n"
        "    return y[y > t].mean()\n"
        "def f_masked_max(a, b, t):\n"
        "    y = np.sqrt(a * a + b * b)\n"
        "    return y[y > t].max()\n"
        "def f_unmasked_max(a, b):\n"
        "    return np.sqrt(a * a + b * b).max()\n"
        "def f_where_exp(a, b):\n"
        "    return np.where(a > b, np.exp(-a), np.exp(-b))\n"
        "def f_dot_expr(a, b):\n"
        "    return np.dot(a + b, a - b)\n"
        "def f_poly_div(a, b, c, d):\n"
        "    return (a * b + c * d) / (a + b + 1.0)\n"
        "def f_any_cmp(a, t):\n"
        "    return (a > t).any()\n"
        "def f_all_cmp(a, t):\n"
        "    return (a > t).all()\n"
        "def f_maxmin(a, b):\n"
        "    return np.maximum(a * 2.0, b + 1.0) - np.minimum(a, b)\n",
        ns,
    )
    f_hypot = ns["f_hypot"]
    f_masked_sum = ns["f_masked_sum"]
    f_masked_mean = ns["f_masked_mean"]
    f_masked_max = ns["f_masked_max"]
    f_unmasked_max = ns["f_unmasked_max"]
    f_where_exp = ns["f_where_exp"]
    f_dot_expr = ns["f_dot_expr"]
    f_poly_div = ns["f_poly_div"]
    f_any_cmp = ns["f_any_cmp"]
    f_all_cmp = ns["f_all_cmp"]
    f_maxmin = ns["f_maxmin"]

    rng = np.random.default_rng(123)
    N = 10_003  # non-multiple of 4 to exercise both AVX2 body and scalar tail!
    a = rng.uniform(0.1, 5.0, N)
    b = rng.uniform(0.1, 5.0, N)
    c = rng.uniform(0.1, 5.0, N)
    d = rng.uniform(0.1, 5.0, N)

    class _Frame:
        def __init__(self, locs):
            self.f_locals = locs

    cases = [
        (f_hypot, (a, b), None, False),
        (f_masked_sum, (a, b, 3.0), None, False),
        (f_masked_mean, (a, b, 3.0), None, False),
        (f_masked_max, (a, b, 3.0), None, False),
        (f_unmasked_max, (a, b), None, False),
        (f_where_exp, (a, b), None, False),
        (f_dot_expr, (a, b), None, True),
        (f_poly_div, (a, b, c, d), _Frame({"a": a, "b": b, "c": c, "d": d}), False),
        (f_any_cmp, (a, 4.99), None, False),
        (f_any_cmp, (a, 99.0), None, False),
        (f_all_cmp, (a, 0.0), None, False),
        (f_all_cmp, (a, 3.0), None, False),
        (f_maxmin, (a, b), None, False),
    ]

    for fn, args, fr, use_fast in cases:
        ref = fn(*args)
        res = compile_fused_np(fn, frame=fr, fast_math=use_fast)
        assert res is not None, fn.__name__
        spec, obs = res
        h = adapter.install_fused_np(fn, *spec)
        try:
            got = fn(*args)
            assert obs[0] == 1, f"{fn.__name__} did not hit fused kernel"
            assert type(got) is type(ref)
            if isinstance(ref, np.ndarray):
                assert np.array_equal(got, ref), fn.__name__
            elif isinstance(ref, (np.bool_, bool)):
                assert got == ref
            elif not use_fast:
                # Default mode MUST be 100% bit-exact (0 ULP diff) even for masked sum/mean!
                assert np.float64(got).view(np.uint64) == np.float64(ref).view(np.uint64), f"{fn.__name__}: {got!r} != {ref!r}"
            else:
                rel = abs(float(got) - float(ref)) / max(1.0, abs(float(ref)))
                assert rel < 1e-13, f"{fn.__name__}: {got} vs {ref}"
        finally:
            h.close()

    # Soundness edge cases:
    # 1. 2D np.dot must decline cleanly to NumPy matmul (and default mode declines np.dot)
    m1 = np.ones((4, 4), dtype=np.float64)
    m2 = np.ones((4, 4), dtype=np.float64) * 2.0
    assert compile_fused_np(f_dot_expr) is None
    spec_dot, obs_dot = compile_fused_np(f_dot_expr, fast_math=True)
    h_dot = adapter.install_fused_np(f_dot_expr, *spec_dot)
    try:
        r2d = f_dot_expr(m1, m2)
        assert obs_dot[0] == 0 and r2d.shape == (4, 4)
        assert np.array_equal(r2d, np.dot(m1 + m2, m1 - m2))
    finally:
        h_dot.close()

    # 2. Active NaN in unmasked max declines cleanly to NumPy; empty masked max raises ValueError
    a_nan = a[:16].copy()
    a_nan[5] = float("nan")
    spec_um, obs_um = compile_fused_np(f_unmasked_max)
    h_um = adapter.install_fused_np(f_unmasked_max, *spec_um)
    try:
        r_nan = f_unmasked_max(a_nan, b[:16])
        assert obs_um[0] == 0 and math.isnan(r_nan)
    finally:
        h_um.close()

    spec_mm, obs_mm = compile_fused_np(f_masked_max)
    h_mm = adapter.install_fused_np(f_masked_max, *spec_mm)
    try:
        # Filtered-out NaN (NaN > 0.0 is False) stays fused and exact!
        assert f_masked_max(a_nan, b[:16], 0.0) == np.sqrt(a_nan * a_nan + b[:16] * b[:16])[np.sqrt(a_nan * a_nan + b[:16] * b[:16]) > 0.0].max()
        assert obs_mm[0] == 1
        with pytest.raises(ValueError):
            f_masked_max(a[:16], b[:16], 1e9)
    finally:
        h_mm.close()

    # 3. Non-contiguous slice, float32 dtype, shape mismatch decline cleanly
    spec_hy, obs_hy = compile_fused_np(f_hypot)
    h_hy = adapter.install_fused_np(f_hypot, *spec_hy)
    try:
        got_nc = f_hypot(a[:20:2], b[:20:2])
        assert obs_hy[0] == 0 and np.array_equal(got_nc, np.sqrt(a[:20:2] ** 2 + b[:20:2] ** 2))
        a32 = a[:16].astype(np.float32)
        b32 = b[:16].astype(np.float32)
        got_32 = f_hypot(a32, b32)
        assert obs_hy[0] == 0 and got_32.dtype == np.float32
    finally:
        h_hy.close()

    # 4. Exact signed-zero np.maximum / np.minimum + np.errstate(all='raise') FP-exception traps
    exec(
        "def f_smax(a, b): return np.maximum(a * 1.0, b * 1.0)\n"
        "def f_smin(a, b): return np.minimum(a * 1.0, b * 1.0)\n"
        "def f_div_err(a, b): return (a + b) / b\n"
        "def f_sqrt_err(a, b): return np.sqrt(a - b)\n"
        "def f_log_err(a, b): return np.log(a - b)\n"
        "def f_exp_err(a, b): return np.exp(a + b)\n"
        "def f_ovf_err(a, b): return (a + b) * 2.0\n",
        ns,
    )
    a0 = np.array([-0.0, +0.0, float("nan"), 1.0, -0.0, +0.0, -2.0, 2.0])
    b0 = np.array([+0.0, -0.0, 1.0, float("nan"), -0.0, +0.0, -2.0, 2.0])
    for fname in ("f_smax", "f_smin"):
        fn = ns[fname]
        ref = fn(a0, b0)
        spec_s, obs_s = compile_fused_np(fn)
        h_s = adapter.install_fused_np(fn, *spec_s)
        try:
            got = fn(a0, b0)
            assert obs_s[0] == 1
            for i in range(len(a0)):
                if math.isnan(ref[i]) and math.isnan(got[i]):
                    continue
                assert got.view(np.uint64)[i] == ref.view(np.uint64)[i], f"{fname}[{i}] sign-bit mismatch"
        finally:
            h_s.close()

    trap_cases = [
        (ns["f_div_err"], np.array([1.0, 2.0, 3.0, 4.0]), np.array([1.0, 0.0, 1.0, 1.0])),
        (ns["f_div_err"], np.array([0.0, 2.0, 3.0, 4.0]), np.array([0.0, 1.0, 1.0, 1.0])),
        (ns["f_sqrt_err"], np.array([1.0, 1.0, 3.0, 4.0]), np.array([0.0, 5.0, 1.0, 1.0])),
        (ns["f_log_err"], np.array([2.0, 1.0, 3.0, 4.0]), np.array([1.0, 1.0, 1.0, 1.0])),
        (ns["f_exp_err"], np.array([1.0, 500.0, 2.0, 3.0]), np.array([1.0, 500.0, 1.0, 1.0])),
        (ns["f_ovf_err"], np.array([1.0, 1e308, 2.0, 3.0]), np.array([1.0, 1e308, 1.0, 1.0])),
        (ns["f_ovf_err"], np.array([1.0, float("inf"), 2.0, 3.0]), np.array([1.0, float("-inf"), 1.0, 1.0])),
    ]
    for fn, ta, tb in trap_cases:
        spec_t, obs_t = compile_fused_np(fn, frame=_Frame({"a": ta, "b": tb}))
        h_t = adapter.install_fused_np(fn, *spec_t)
        try:
            with np.errstate(all="raise"):
                with pytest.raises(FloatingPointError):
                    fn(ta, tb)
            assert obs_t[0] == 0, f"{fn.__name__} failed to decline on FP exception!"
        finally:
            h_t.close()

    # 4b. In-place ndarray mutation (+=, -=, *=, /=) MUST NOT be fused (must preserve caller mutation!)
    #     and trapping ops inside .any()/.all() or masked scalar tail MUST NOT skip late FP exceptions!
    exec(
        "def f_inplace(a, b):\n"
        "    a += b\n"
        "    return np.square(a) + b\n"
        "def f_any_div(a, b):\n"
        "    return ((a / b) > 0.0).any()\n"
        "def f_masked_tail_div(a, b, c):\n"
        "    y = a / b\n"
        "    return y[c > 0.0].max()\n",
        ns,
    )
    assert compile_fused_np(ns["f_inplace"], frame=_Frame({"a": a[:16], "b": b[:16]})) is None

    # ((a / b) > 0).any() with zero in LAST denominator must raise FloatingPointError (even after earlier True!)
    spec_ad, obs_ad = compile_fused_np(ns["f_any_div"], frame=_Frame({"a": a[:17], "b": b[:17]}))
    h_ad = adapter.install_fused_np(ns["f_any_div"], *spec_ad)
    try:
        # Valid non-zero denominators still fuse cleanly
        assert ns["f_any_div"](a[:17], b[:17]) == np.bool_(True)
        assert obs_ad[0] == 1
        obs_ad[0] = 0
        for sz in (16, 17):
            da = np.ones(sz, dtype=np.float64)
            db = np.ones(sz, dtype=np.float64)
            db[-1] = 0.0
            with np.errstate(divide="raise"):
                with pytest.raises(FloatingPointError):
                    ns["f_any_div"](da, db)
            assert obs_ad[0] == 0
    finally:
        h_ad.close()

    # Masked max scalar tail must still detect b[-1] == 0.0 even when c[-1] <= 0.0
    spec_mt, obs_mt = compile_fused_np(ns["f_masked_tail_div"], frame=_Frame({"a": a[:17], "b": b[:17], "c": c[:17]}))
    h_mt = adapter.install_fused_np(ns["f_masked_tail_div"], *spec_mt)
    try:
        da = np.ones(17, dtype=np.float64)
        db = np.ones(17, dtype=np.float64)
        dc = np.ones(17, dtype=np.float64)
        db[-1] = 0.0
        dc[-1] = -1.0
        with np.errstate(divide="raise"):
            with pytest.raises(FloatingPointError):
                ns["f_masked_tail_div"](da, db, dc)
        assert obs_mt[0] == 0
    finally:
        h_mt.close()

    # 5. Default mode keeps sum/mean bit-exact (NP_RET_EXACT_*), declines np.dot; --fast enables register reductions
    assert compile_fused_np(f_dot_expr) is None
    assert compile_fused_np(f_dot_expr, fast_math=True) is not None
    assert compile_fused_np(f_masked_sum)[0][2] == 4   # NP_RET_EXACT_SUM
    assert compile_fused_np(f_masked_mean)[0][2] == 5  # NP_RET_EXACT_MEAN
    assert compile_fused_np(f_masked_sum, fast_math=True)[0][2] == 1  # NP_RET_F64

    # 6. End-to-end zero-flag CLI run: multi-workload script with `import numpy` must NEVER
    #    compile importlib internals AND must accelerate BOTH generator AND NumPy pipelines bit-exactly!
    script = tmp_path / "np_and_gen.py"
    script.write_text(
        "import array, math, numpy as np\n"
        "def gen_pipe(arr, t):\n"
        "    g1 = (x * x for x in arr if x > 0.0)\n"
        "    g2 = (y + 1.0 for y in g1 if y < t)\n"
        "    return sum(g2)\n"
        "def np_pipe(a, b, c, d, t):\n"
        "    mag = np.sqrt(a * a + b * b)\n"
        "    score = (mag * c + d) / (mag + 1.0)\n"
        "    return score[score > t].mean()\n"
        "arr = array.array('d', [math.sin(i * 0.01) * 5.0 for i in range(5000)])\n"
        "rng = np.random.default_rng(7)\n"
        "a = rng.uniform(0.1, 5.0, 70000)\n"
        "b = rng.uniform(0.1, 5.0, 70000)\n"
        "c = rng.uniform(0.1, 5.0, 70000)\n"
        "d = rng.uniform(0.1, 5.0, 70000)\n"
        "g = gen_pipe(arr, 10.0)\n"
        "m1 = float(np_pipe(a, b, c, d, 1.0))\n"
        "m2 = float(np_pipe(a, b, c, d, 1.0))\n"
        "print(g.hex(), m1.hex(), m2.hex())\n",
        encoding="utf-8",
    )
    ref_run = invoke(tmp_path, str(script), plain=True)
    got_run = invoke(tmp_path, "--stats", str(script))
    fast_run = invoke(tmp_path, "--fast", "--stats", str(script))
    assert ref_run.returncode == 0 and got_run.returncode == 0 and fast_run.returncode == 0
    # Default mode: 100% hex-bit-identical to stock Python + NumPy!
    assert got_run.stdout == ref_run.stdout
    err = got_run.stderr.decode("utf-8", errors="replace")
    assert "stencils=1(gen_pipe)" in err, err
    assert "numpy_fused=1(np_pipe)" in err, err
    assert "tier1_jit=" not in err, f"importlib leaked into tier1_jit: {err}"
    assert "fast=on" in fast_run.stderr.decode("utf-8", errors="replace")


def test_cli_product_commands_and_stats(tmp_path):
    env = dict(
        os.environ,
        PYTHONPATH=str(ROOT),
        PYTHON_JIT="0",
        RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
    )

    ver = subprocess.run([sys.executable, "-m", "recompyler", "--version"], env=env, capture_output=True, text=True)
    assert ver.returncode == 0 and ver.stdout.strip().startswith("recompyler ")

    doc = subprocess.run([sys.executable, "-m", "recompyler", "doctor"], env=env, capture_output=True, text=True)
    assert doc.returncode == 0
    assert "Native hook:   available" in doc.stdout
    assert "Tier-0 Stencils + Generator Fusion" in doc.stdout
    assert "NumPy AVX2 DAG Fusion" in doc.stdout

    script = tmp_path / "hello_gen.py"
    script.write_text(
        "import array\n"
        "def f_sum(a):\n"
        "    return sum(x * 2.0 for x in a)\n"
        "print(f_sum(array.array('d', [1.0, 2.0, 3.0, 4.0])))\n",
        encoding="utf-8",
    )

    # Drop-in shorthand `recompyler script.py`
    short = subprocess.run([sys.executable, "-m", "recompyler", str(script)], env=env, capture_output=True, text=True)
    assert short.returncode == 0 and short.stdout.strip() == "20.0"

    # `--stats` telemetry on stderr without polluting stdout
    st = subprocess.run([sys.executable, "-m", "recompyler", "run", "--stats", str(script)], env=env, capture_output=True, text=True)
    assert st.returncode == 0 and st.stdout.strip() == "20.0"
    assert "[recompyler]" in st.stderr and "stencils=1(f_sum)" in st.stderr

    # `cache info` & `cache clean`
    cinfo = subprocess.run([sys.executable, "-m", "recompyler", "cache", "info"], env=env, capture_output=True, text=True)
    assert cinfo.returncode == 0 and "Cache dir:" in cinfo.stdout
    cclean = subprocess.run([sys.executable, "-m", "recompyler", "cache", "clean"], env=env, capture_output=True, text=True)
    assert cclean.returncode == 0 and ("Cleared" in cclean.stdout or "already empty" in cclean.stdout)


def test_tier0_general_stream_fusion(tmp_path):
    import array
    from math import sqrt
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil

    if not hasattr(adapter, "install_stencil"):
        pytest.skip("requires fork adapter with Tier-0 stencil engine")

    def f_listcomp_chain(a, t):
        xs = [x * x for x in a if x > 0.0]
        ys = [y + 1.0 for y in xs if y < t]
        return sum(ys)

    def f_listcomp_len(a, t):
        return len([x for x in a if x > t])

    def f_zip_dot(a, b):
        return sum(x * y for x, y in zip(a, b))

    def f_zip_listcomp(a, b):
        return sum([x * y for x, y in zip(a, b) if x > 0.0])

    def f_enum_sum(a):
        return sum(i * x for i, x in enumerate(a, 1))

    def f_map_filter_lam(a, t):
        return sum(map(lambda x: x * x, filter(lambda x: x > t, a)))

    ns_sqrt = {"sqrt": sqrt}
    exec("def f_map_sqrt(a): return max(map(sqrt, filter(lambda x: x > 0.0, a)))\n", ns_sqrt)
    f_map_sqrt = ns_sqrt["f_map_sqrt"]

    def f_filter_none(a):
        return sum(filter(None, a))

    def f_escape(a):
        xs = [x * 2.0 for x in a]
        return xs

    def f_mut_var(a, t):
        xs = [x for x in a if x > t]
        t = -999.0
        return sum(xs)

    assert compile_stencil(f_escape) is None
    assert compile_stencil(f_mut_var) is None

    xs = [float(i) * 0.25 - 10.0 for i in range(200)]
    ys = [float(i) * 0.1 - 5.0 for i in range(150)]  # shorter length for zip!
    arr_x = array.array("d", xs)
    arr_y = array.array("d", ys)

    for fn, args in [
        (f_listcomp_chain, (xs, 50.0)),
        (f_listcomp_chain, (arr_x, 50.0)),
        (f_listcomp_len, (xs, 2.0)),
        (f_zip_dot, (xs, ys)),
        (f_zip_dot, (arr_x, arr_y)),
        (f_zip_listcomp, (xs, ys)),
        (f_enum_sum, (xs,)),
        (f_map_filter_lam, (xs, 2.0)),
        (f_map_sqrt, (xs,)),
        (f_filter_none, (xs,)),
    ]:
        expected = fn(*args)
        spec = compile_stencil(fn, require_loop=True)
        assert spec is not None, fn.__name__
        obs = spec[5][4]
        h = adapter.install_stencil(fn, *spec)
        try:
            got = fn(*args)
            assert type(got) is type(expected) and got == expected
            assert obs[0] == 1, fn.__name__
        finally:
            h.close()

    # Shadowing zip / enumerate / map / filter must invalidate guards cleanly
    ns = {}
    exec(
        "def z_fn(a, b): return sum(x * y for x, y in zip(a, b))\n"
        "def e_fn(a): return sum(i * x for i, x in enumerate(a))\n"
        "def m_fn(a): return sum(map(abs, a))\n"
        "def f_fn(a): return sum(filter(None, a))\n",
        ns,
    )
    handles = [adapter.install_stencil(ns[k], *compile_stencil(ns[k], require_loop=True))
               for k in ("z_fn", "e_fn", "m_fn", "f_fn")]
    try:
        assert ns["z_fn"]([2.0, 3.0], [4.0, 5.0]) == 23.0
        assert ns["e_fn"]([2.0, 3.0]) == 3.0
        assert ns["m_fn"]([-2.0, 3.0]) == 5.0
        assert ns["f_fn"]([0.0, 3.0]) == 3.0
        ns["zip"] = lambda a, b: [(10.0, 10.0)]
        ns["enumerate"] = lambda a: [(7, 2.0)]
        ns["map"] = lambda fn, a: [99.0]
        ns["filter"] = lambda fn, a: [42.0]
        assert ns["z_fn"]([2.0, 3.0], [4.0, 5.0]) == 100.0
        assert ns["e_fn"]([2.0, 3.0]) == 14.0
        assert ns["m_fn"]([-2.0, 3.0]) == 99.0
        assert ns["f_fn"]([0.0, 3.0]) == 42.0
    finally:
        for h in handles:
            h.close()

    # End-to-end zero-flag CLI run with chained listcomps + zip + map/filter
    script = tmp_path / "stream_fusion.py"
    script.write_text(
        "import array, math\n"
        "def f_lc(a, t):\n"
        "    xs = [x * x for x in a if x > 0.0]\n"
        "    ys = [y + 1.0 for y in xs if y < t]\n"
        "    return sum(ys)\n"
        "def f_zip(a, b):\n"
        "    return sum(x * y for x, y in zip(a, b))\n"
        "def f_mf(a, t):\n"
        "    return sum(map(lambda x: x * x, filter(lambda x: x > t, a)))\n"
        "a = array.array('d', [math.sin(i * 0.01) * 5.0 for i in range(2000)])\n"
        "b = array.array('d', [math.cos(i * 0.01) * 5.0 for i in range(2000)])\n"
        "print(f_lc(a, 10.0).hex(), f_zip(a, b).hex(), f_mf(a, 1.0).hex())\n",
        encoding="utf-8",
    )
    ref_run = invoke(tmp_path, str(script), plain=True)
    got_run = invoke(tmp_path, "--stats", str(script))
    assert ref_run.returncode == 0 and got_run.returncode == 0
    assert got_run.stdout == ref_run.stdout
    err = got_run.stderr.decode("utf-8", errors="replace")
    assert "f_lc" in err and "f_zip" in err and "f_mf" in err


def test_dependency_selection_keeps_helpers_and_native_feedback(tmp_path):
    from recompyler._run_cache_worker import _select_dependencies

    def wrapper(x):
        return str(x)

    def score(x):
        return x * x + x

    for n in range(40):
        score(n)

    def record(fn, synth=()):
        code = fn.__code__
        return code, ((code, ((1, None),), code._co_code_adaptive, (), synth, ()),)

    dep = str(tmp_path / "site-packages" / "dep.py")
    functions = {n: record(wrapper) for n in range(7)}
    functions[7] = record(score)
    bindings = {"wrapper": (True, 0)}
    job = {"dep": (dep, (), functions, bindings),
           "__main__": (dep, (), {0: record(wrapper)}, {}),
           "local": (str(tmp_path / "local.py"), (), {0: record(wrapper)}, {})}
    _select_dependencies(job)
    assert functions[0][1][0][1] == ((1, None),)
    functions[8] = record(wrapper, ((2, "BINARY_OP_ADD_INT"),))
    _select_dependencies(job)
    assert len(functions) == 9 and job["dep"][3] == bindings
    assert functions[0][1][0][1] == ()
    assert functions[0][1][0][2] == wrapper.__code__._co_code_adaptive
    assert functions[7][1][0][1] and functions[8][1][0][1]
    assert all(job[name][2][0][1][0][1] for name in ("__main__", "local"))


def test_dependency_loop_density_preserves_long_loops_and_stencil_hints():
    import dis
    from recompyler._run_cache_worker import _dependency_candidate

    def kernel(values):
        total = 0
        for i in range(len(values)):
            total += values[i]
        return total

    for _ in range(40):
        kernel([1, 2, 3])
    code = kernel.__code__
    offset = next(op.offset for op in dis.get_instructions(code) if op.opname == "JUMP_BACKWARD")
    obs = (code, ((1, None), (4, offset)), code._co_code_adaptive, (), (), ())
    assert _dependency_candidate(obs)
    assert _dependency_candidate((*obs, False))
    assert not _dependency_candidate((*obs, True))
    assert _dependency_candidate((*obs[:4], ((6, "BINARY_OP_ADD_INT"),), (), True))


@pytest.mark.parametrize("size", [1, 32])
def test_dependency_loop_density_uses_starts_at_first_hot_backedge(tmp_path, monkeypatch, size):
    monkeypatch.delenv("RECOMPYLER_DEPENDENCIES", raising=False)
    site = tmp_path / "site-packages"
    site.mkdir()
    wrappers = "".join(f"def tiny{i}(n): return str(n)\n" for i in range(12))
    (site / "benchpkg.py").write_text(wrappers + """
class Aggregate:
    def accumulate(self, items):
        total = self.start
        for x in items:
            total += x
        return total
""")
    # By exit both profiles have saturated the start and backedge counters.
    calls = "".join(f"    benchpkg.tiny{i}(j)\n" for i in range(12))
    script = tmp_path / "app.py"
    script.write_text(f"""\
import sys
sys.path.insert(0, {str(site)!r})
import benchpkg
a = benchpkg.Aggregate()
a.start = 2
items = list(range({size}))
for j in range(200):
{calls}    print(a.accumulate(items))
""")
    expected = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, script)
    assert cold.returncode == expected.returncode == 0 and cold.stdout == expected.stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", "app.py")
    assert warm.returncode == 0 and warm.stdout == expected.stdout
    if size == 1:
        assert b"mode=warm-passthrough" in warm.stderr, warm.stderr
    else:
        assert b"mode=warm-cache modules=[benchpkg] hits=200 " in warm.stderr, warm.stderr


def test_filtered_dependency_invalidation_and_full_cache_separation(tmp_path, monkeypatch):
    monkeypatch.delenv("RECOMPYLER_DEPENDENCIES", raising=False)
    site = tmp_path / "site-packages"
    site.mkdir()
    dep = site / "wrappers.py"
    dep.write_text("".join(f"def f{i}(x): return str(x)\n" for i in range(10)))
    script = tmp_path / "app.py"
    script.write_text(
        f"import sys\nsys.path.insert(0, {str(site)!r})\nimport wrappers as w\n"
        "for x in range(50):\n    print(" +
        ", ".join(f"w.f{i}(x)" for i in range(10)) + ")\n"
    )
    expected = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, "--stats", "app.py")
    assert cold.returncode == expected.returncode == 0 and cold.stdout == expected.stdout
    stamp = wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", "app.py")
    assert warm.stdout == expected.stdout and b"mode=warm-passthrough" in warm.stderr
    assert str(dep) in dict(marshal.loads(stamp[0][0].read_bytes())[3])
    monkeypatch.setenv("RECOMPYLER_DEPENDENCIES", "full")
    full = invoke(tmp_path, "--stats", "app.py")
    assert full.stdout == expected.stdout and b"mode=cold" in full.stderr
    stamp = wait_for_publication(tmp_path, stamp)
    assert len(stamp) == 2
    monkeypatch.delenv("RECOMPYLER_DEPENDENCIES")
    dep.write_text(dep.read_text() + "# edited\n")
    changed = invoke(tmp_path, "--stats", "app.py")
    assert changed.stdout == expected.stdout and b"mode=cold" in changed.stderr
    wait_for_publication(tmp_path, stamp)


def test_retired_warm_entry_detaches_and_keeps_stats(tmp_path, monkeypatch):
    script = tmp_path / "app.py"
    script.write_text("""\
import sys

def plus_one(value):
    return value + 1

class Other:
    def __add__(self, rhs):
        return 2

value = 1
if 'miss' in sys.argv:
    import gc
    value = Other()
    handles = [x for x in gc.get_objects() if type(x).__name__ == 'RPNativeHandle'
               and type(x.owner).__name__ == 'ForkExecutionOwner' and x.active]
    assert handles

for i in range(200):
    assert plus_one(value) == 2
if 'miss' in sys.argv:
    assert any(not h.active and h.owner is None for h in handles)
print('ok')
""")
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    cold = invoke(tmp_path, script)
    assert cold.returncode == 0, cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, script, "miss")
    assert warm.returncode == 0, warm.stderr
    assert warm.stdout == cold.stdout
    assert b"entry='plus_one'" in warm.stderr
    assert b"attempts=16 deopts=16 retired=1" in warm.stderr


def test_warm_entry_stats_are_opt_in_and_match_runtime(tmp_path, monkeypatch):
    import re

    monkeypatch.delenv("RECOMPYLER_ENTRY_STATS", raising=False)
    (tmp_path / "app.py").write_text(WORK + "\nfor _ in range(40): print(hot(2000))\n")
    cold = invoke(tmp_path, "app.py")
    assert cold.returncode == 0, cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", "app.py")
    assert b"[recompyler] entry=" not in warm.stderr
    assert b"[recompyler] warm_phases " not in warm.stderr
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    detailed = invoke(tmp_path, "app.py")
    assert detailed.returncode == warm.returncode == 0
    assert detailed.stdout == warm.stdout == cold.stdout
    assert b"entry='hot'" in detailed.stderr
    line, = (row for row in detailed.stderr.splitlines() if row.startswith(b"[recompyler] warm_phases "))
    phases = {key: int(value) for key, value in re.findall(rb"(\w+)=(\d+)", line)}
    assert phases[b"loaded"] > 0
    assert phases[b"delivery_ns"] == sum(phases[k] for k in
                                        (b"hook_ns", b"signature_ns", b"pack_ns", b"register_ns"))
    assert phases[b"load_ns"] >= phases[b"resolve_ns"] + phases[b"map_ns"]
    rows = re.findall(rb"attempts=(\d+) deopts=(\d+) retired=(\d+)", detailed.stderr)
    hits = re.search(rb" hits=(\d+)", detailed.stderr)
    assert rows and hits and int(hits[1]) > 0, detailed.stderr
    assert sum(int(n) - int(d) for n, d, _ in rows) == int(hits[1])


@pytest.mark.parametrize("wrapper_count", [0, 20])
def test_site_packages_dependency_acceleration(tmp_path, wrapper_count):
    sp_root = tmp_path / "site-packages"
    pkg_dir = sp_root / "fastdep"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "scorer.py").write_text(
        "".join(f"def fmt{i}(x): return str(x)\n" for i in range(wrapper_count))
        + "def score_dep(n):\n"
        "    acc = 0.0\n"
        "    for i in range(n):\n"
        "        acc += (i * 0.125) / (i + 1.0)\n"
        "    return acc\n",
        encoding="utf-8",
    )
    app = tmp_path / "app.py"
    app.write_text(
        f"import sys\n"
        f"sys.path.insert(0, {str(sp_root)!r})\n"
        f"from fastdep.scorer import score_dep\n"
        "from fastdep import scorer\n"
        "for i in range(40):\n"
        + "".join(f"    scorer.fmt{n}(i)\n" for n in range(wrapper_count))
        + "    pass\n"
        "print(score_dep(50000).hex())\n",
        encoding="utf-8",
    )

    ref = invoke(tmp_path, str(app), plain=True)
    cold = invoke(tmp_path, "--stats", str(app))
    assert ref.returncode == 0 and cold.returncode == 0
    assert cold.stdout == ref.stdout
    err = cold.stderr.decode("utf-8", errors="replace")
    assert "stencils=1(score_dep)" in err, err
    assert "accelerated=0" not in err, err

    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", str(app))
    assert warm.returncode == 0 and warm.stdout == ref.stdout
    werr = warm.stderr.decode("utf-8", errors="replace")
    assert "mode=warm-cache" in werr and "fastdep.scorer" in werr, werr


def test_numpy_float32_and_multicore_fusion(tmp_path):
    np = pytest.importorskip("numpy")
    pytest.importorskip("llvmlite")
    from _recompyler_adapter import adapter
    from recompyler._numpy_fusion import (
        NP_FLAG_F32,
        NP_FLAG_PAR_OK,
        NP_RET_BASE_MASK,
        compile_fused_np,
    )

    if not hasattr(adapter, "install_fused_np"):
        pytest.skip("requires fork adapter with NumPy DAG fusion")

    class _Frame:
        def __init__(self, loc):
            self.f_locals = loc

    rng = np.random.default_rng(123)
    n_par = 300_000  # > FUSED_NP_PAR_MIN_N (262,144) to exercise Win32 threadpool!
    a32 = rng.uniform(0.5, 5.0, n_par).astype(np.float32)
    b32 = rng.uniform(0.5, 5.0, n_par).astype(np.float32)
    c32 = rng.uniform(-2.0, 2.0, n_par).astype(np.float32)
    d32 = rng.uniform(-1.0, 1.0, n_par).astype(np.float32)

    ns = {"np": np}
    exec(
        "def f_hypot32(a, b): return np.sqrt(a * a + b * b)\n"
        "def f_pipe32(a, b, c, d, t):\n"
        "    mag = np.sqrt(a * a + b * b)\n"
        "    score = (mag * c + d) / (mag + 1.0)\n"
        "    return score[score > t].mean()\n"
        "def f_unmasked_sum32(a, b): return np.sqrt(a * a + b * b).sum()\n"
        "def f_any_div32(a, b): return ((a / b) > 0.0).any()\n"
        "def f_exp32(a, b): return np.where(a > b, np.exp(-a), np.exp(-b))\n"
        "def f_add_s32(a, s): return (a + s) * 2.0\n",
        ns,
    )
    f_hypot32 = ns["f_hypot32"]
    f_pipe32 = ns["f_pipe32"]
    f_unmasked_sum32 = ns["f_unmasked_sum32"]
    f_any_div32 = ns["f_any_div32"]
    f_exp32 = ns["f_exp32"]
    f_add_s32 = ns["f_add_s32"]

    # float32 exp rejected in bit-exact default mode, enabled under --fast
    assert compile_fused_np(f_exp32, dtype=np.float32, fast_math=False) is None
    assert compile_fused_np(f_exp32, dtype=np.float32, fast_math=True) is not None

    # Bit-exact float32 array (multicore), masked mean, and unmasked exact sum (multicore)
    for fn, args, expect_par in [
        (f_hypot32, (a32, b32), True),
        (f_pipe32, (a32, b32, c32, d32, 0.5), False),
        (f_unmasked_sum32, (a32, b32), True),
    ]:
        ref = fn(*args)
        spec, obs = compile_fused_np(fn, dtype=np.float32, fast_math=False)
        rk = spec[2]
        assert (rk & NP_FLAG_F32) != 0
        assert bool(rk & NP_FLAG_PAR_OK) is expect_par
        h = adapter.install_fused_np(fn, *spec)
        try:
            got = fn(*args)
            assert obs[0] == 1
            if isinstance(ref, np.ndarray):
                assert got.dtype == np.float32
                assert np.array_equal(got.view(np.uint32), ref.view(np.uint32))
            else:
                assert type(got) is type(ref) and got.tobytes() == ref.tobytes()
        finally:
            h.close()

    # NEP 50 scalar guard: Python float & np.float32 hit; np.float64 declines -> float64
    spec_s, obs_s = compile_fused_np(f_add_s32, frame=_Frame({"a": a32[:1024], "s": 1.5}), fast_math=False)
    h_s = adapter.install_fused_np(f_add_s32, *spec_s)
    try:
        out_f32 = f_add_s32(a32[:1024], np.float32(1.5))
        assert obs_s[0] == 1 and out_f32.dtype == np.float32
        obs_s[0] = 0
        out_f64 = f_add_s32(a32[:1024], np.float64(1.5))
        assert obs_s[0] == 0 and out_f64.dtype == np.float64
    finally:
        h_s.close()

    # Late div-by-zero in float32 any() must still raise under errstate(divide="raise")
    spec_a, obs_a = compile_fused_np(f_any_div32, dtype=np.float32, fast_math=False)
    h_a = adapter.install_fused_np(f_any_div32, *spec_a)
    try:
        b32_z = b32[:4096].copy()
        b32_z[-1] = np.float32(0.0)
        with np.errstate(divide="raise"):
            with pytest.raises(FloatingPointError):
                f_any_div32(a32[:4096], b32_z)
        assert obs_a[0] == 0
    finally:
        h_a.close()

    # End-to-end CLI test with float32 + multicore (1-thread vs default MT bit-exact!)
    script = tmp_path / "f32_mt.py"
    script.write_text(
        "import numpy as np\n"
        "def hypot32(a, b):\n"
        "    return np.sqrt(a * a + b * b)\n"
        "a = np.linspace(0.5, 5.0, 300000, dtype=np.float32)\n"
        "b = np.linspace(1.0, 4.0, 300000, dtype=np.float32)\n"
        "r1 = hypot32(a, b)\n"
        "r2 = hypot32(a, b)\n"
        "print(r2.dtype, int(r2.view(np.uint32).sum()))\n",
        encoding="utf-8",
    )
    ref_run = invoke(tmp_path, str(script), plain=True)
    mt_run = invoke(tmp_path, "--stats", str(script))
    assert ref_run.returncode == 0 and mt_run.returncode == 0
    assert mt_run.stdout == ref_run.stdout
    err = mt_run.stderr.decode("utf-8", errors="replace")
    assert "numpy_fused=1(hypot32)" in err and "tier1_jit=" not in err, err


def test_nested_ordinary_function_compilation(tmp_path):
    script = tmp_path / "merge_sort_nested.py"
    script.write_text(
        "import random\n"
        "def merge_sort(arr):\n"
        "    if len(arr) <= 1:\n"
        "        return arr\n"
        "    mid = len(arr) // 2\n"
        "    left = merge_sort(arr[:mid])\n"
        "    right = merge_sort(arr[mid:])\n"
        "    def merge(l, r):\n"
        "        out = []\n"
        "        i = j = 0\n"
        "        while i < len(l) and j < len(r):\n"
        "            if l[i] <= r[j]:\n"
        "                out.append(l[i])\n"
        "                i += 1\n"
        "            else:\n"
        "                out.append(r[j])\n"
        "                j += 1\n"
        "        out.extend(l[i:])\n"
        "        out.extend(r[j:])\n"
        "        return out\n"
        "    return merge(left, right)\n"
        "rng = random.Random(7)\n"
        "data = [rng.randint(0, 100000) for _ in range(4000)]\n"
        "res = merge_sort(data)\n"
        "print(len(res), res[0], res[-1])\n",
        encoding="utf-8",
    )
    ref = invoke(tmp_path, str(script), plain=True)
    cold = invoke(tmp_path, "--stats", str(script))
    assert ref.returncode == 0 and cold.returncode == 0 and cold.stdout == ref.stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", str(script))
    assert warm.returncode == 0 and warm.stdout == ref.stdout
    werr = warm.stderr.decode("utf-8", errors="replace")
    assert "mode=warm-cache" in werr and "__main__" in werr, werr
    assert "hits=" in werr and "hits=0" not in werr, werr
    assert "retired=" not in werr, werr


def test_warm_cache_does_not_require_optional_type_imports(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("""\
import sys
sys.modules.pop('array', None)
sys.modules.pop('itertools', None)

def gather(n):
    values = [str(i) for i in range(50)]
    items = [values[i % len(values)] for i in range(n)]
    return len(items)

print(gather(1000))
for finder in sys.meta_path:
    if type(finder).__name__ == '_TypedCacheSession':
        print(finder.stats['loaded'], finder.stats['rejected'],
              'array' in sys.modules, 'itertools' in sys.modules)
""")
    cold = invoke(tmp_path, script)
    assert cold.returncode == 0 and cold.stdout.strip() == b"1000", cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script)
    assert warm.returncode == 0 and b"mode=warm-cache" in warm.stderr, warm.stderr
    value, loaded, rejected, array, itertools = warm.stdout.split()
    assert value == b"1000" and int(loaded) > 0, warm.stdout
    assert (rejected, array, itertools) == (b"0", b"False", b"False")


def test_itertools_count_and_self_retiring_entries(tmp_path):
    import itertools
    from recompyler.ir import _fork_entry_native as fork, typed

    def count_loop(n):
        s = 0
        for k in itertools.count(1):
            if k > n:
                break
            s += k * k
        return s

    for _ in range(5):
        assert count_loop(20) == 2870
    plan = typed.Plan(count_loop)
    assert "bytes" not in plan.iter_source.values(), plan.iter_source

    def sum_bytes_guarded(data):
        total = 0
        for b in data:
            total += b
        return total

    assert sum_bytes_guarded(b"\x01\x02\x03" * 20) == 120
    typed.compile_typed(sum_bytes_guarded)
    try:
        before = fork.runtime_stats()
        for _ in range(200):
            assert sum_bytes_guarded(range(5)) == 10
        after = fork.runtime_stats()
        deopts = after["deopts"] - before["deopts"]
        retired = after["retired"] - before["retired"]
        assert retired >= 1 and 16 <= deopts <= 32, (deopts, retired)
    finally:
        handle = typed._HANDLES.pop(sum_bytes_guarded, None)
        if handle is not None:
            handle.close()


def test_call_monitor_bounded(tmp_path):
    # Loop-free .test() methods and caught KeyErrors do not trigger foreground Tier-1 JIT.
    script = tmp_path / "oop_regex.py"
    script.write_text(
        "import re\n"
        "class P:\n"
        "    RE = re.compile(r'^#\\s+(.*)$')\n"
        "    def test(self, s): return bool(self.RE.match(s))\n"
        "def run(items):\n"
        "    p = P()\n"
        "    c = {}\n"
        "    hits = 0\n"
        "    for x in items:\n"
        "        try:\n"
        "            hits += c[x]\n"
        "            continue\n"
        "        except KeyError:\n"
        "            pass\n"
        "        if p.test(x):\n"
        "            hits += 1\n"
        "    return hits\n"
        "print(run([f'# h{i}' if i % 2 == 0 else f'p{i}' for i in range(5000)]))\n",
        encoding="utf-8",
    )
    ref = invoke(tmp_path, str(script), plain=True)
    cold = invoke(tmp_path, "--stats", str(script))
    assert ref.returncode == 0 and cold.returncode == 0 and cold.stdout == ref.stdout
    err = cold.stderr.decode("utf-8", errors="replace")
    assert "tier1_jit=" not in err, err


@pytest.mark.parametrize("seed", ["wide", "small"])
def test_wide_integer_profile_survives_input_changes(tmp_path, monkeypatch, seed):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "weighted.py"
    script.write_text("""\
import sys
class Values(tuple):
    pass

def accumulate(values, exclude):
    result = len(values)
    for v in values:
        if v != exclude:
            result += v + exclude
    return result

calls = []
class Changed(int):
    def __add__(self, other):
        calls.append(other)
        if other == 2:
            raise ValueError('changed')
        return 73

mode = sys.argv[1]
step = 1 << 110 if mode == 'wide' else 1
data = [step * i for i in range(1, 51)]
if mode == 'callback':
    data[7] = Changed(90)
if mode == 'transient':
    data[21] = 1 << 100
items = Values(data)
total = 0
for i in range(200):
    try:
        total += accumulate(items, i % 4)
    except ValueError as exc:
        total -= len(str(exc))
print(total, len(calls), sum(calls))
""")

    def checked(mode):
        plain = invoke(tmp_path, script, mode, plain=True)
        run = invoke(tmp_path, "--stats", script, mode)
        assert plain.returncode == run.returncode == 0, run.stderr
        assert run.stdout == plain.stdout
        return run.stderr

    checked(seed)
    wait_for_publication(tmp_path)
    for mode in (seed, 'callback', 'transient', 'small', 'wide', seed):
        stats = checked(mode)
        rows = [line for line in stats.splitlines() if b"entry='accumulate'" in line]
        if mode == 'small':
            assert any(b'event=start' in row and b'attempts=200 deopts=0' in row
                       for row in rows), stats
        elif mode == seed:
            assert any(b'event=backedge' in row and b'deopts=0' in row
                       and b'attempts=0 ' not in row for row in rows), stats


@pytest.mark.parametrize('fail_sample', [False, True])
def test_missed_stencil_observes_completed_accumulator(tmp_path, monkeypatch, fail_sample):
    monkeypatch.setenv('RECOMPYLER_ENTRY_STATS', '1')
    script = tmp_path / "changes.py"
    script.write_text(f"""\
import sys

def differences(xs, unused):
    n = 0
    for i in range(1, len(xs)):
        n += xs[i] - xs[i-1]
    return n

size = int(sys.argv[1])
xs = [i << size for i in range(55)]
bad = [0, None]
total = 0
for i in range(160):
    try:
        total += differences(bad if {fail_sample} and i == 16 else xs, [])
    except TypeError:
        total -= i
print(total)
""")

    def check(shift):
        expected = invoke(tmp_path, script, str(shift), plain=True)
        result = invoke(tmp_path, '--stats', script, str(shift))
        assert expected.returncode == result.returncode == 0, result.stderr
        assert result.stdout == expected.stdout
        return [line for line in result.stderr.splitlines() if b"entry='differences'" in line]

    check(95)
    wait_for_publication(tmp_path)
    wide = check(95)
    assert any(b'event=backedge' in line and b'retired=0' in line
               and b'attempts=0 ' not in line for line in wide), wide
    small = check(0)
    assert any(b'event=start' in line and b'attempts=160 ' in line
               and b'retired=0' in line for line in small), small


@pytest.mark.parametrize('first', [True, False])
def test_return_width_needs_a_taken_backedge(tmp_path, first):
    (tmp_path / "sitecustomize.py").write_text("""\
from recompyler import _run_training as training
original = training._snapshot
def capture(*args, **kwargs):
    job = original(*args, **kwargs)
    with open("width.txt", "w") as out:
        for _, _, functions, _ in job.values():
            for code, observations in functions.values():
                if code.co_name == 'until':
                    for row in observations:
                        print(row[7] if len(row) > 7 else 0, file=out)
    return job
training._snapshot = capture
""")
    script = tmp_path / 'early.py'
    script.write_text(f"""\
def until(values, unused):
    n = 0
    for x in values:
        n += x
        if x > 10000000:
            return n
    return n

values = ([] if {first} else [1, 2, 3]) + [1 << 98] * 160
total = 0
for j in range(160):
    total += until(values, [])
print(total)
""")
    result = invoke(tmp_path, script, startup=tmp_path)
    assert result.returncode == 0, result.stderr
    wait_for_publication(tmp_path)
    assert bool(int((tmp_path / 'width.txt').read_text())) == (not first)


@pytest.mark.parametrize("fail_sample", [False, True])
def test_wide_loop_result_can_cancel_before_return(tmp_path, monkeypatch, fail_sample):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "cancel.py"
    script.write_text(f"""\
import sys

def balance(left, right):
    result = 0
    i = 0
    while i < len(left):
        result += left[i]
        i += 1
    i = 0
    while i < len(right):
        result -= right[i]
        i += 1
    return result

items = [j << int(sys.argv[1]) for j in range(1, 74)]
totals = 0
bad = [items[0], None]
for call in range(160):
    try:
        left = [] if 'skip' in sys.argv else items
        totals += balance(bad if {fail_sample} and call == 16 else left, items)
    except TypeError:
        totals -= call
print(totals)
""")

    def check(*args):
        reference = invoke(tmp_path, script, *args, plain=True)
        run = invoke(tmp_path, "--stats", script, *args)
        assert reference.returncode == run.returncode == 0, run.stderr
        assert reference.stdout == run.stdout
        return [row for row in run.stderr.splitlines() if b"entry='balance'" in row]

    check("83")
    wait_for_publication(tmp_path)
    for skip in (False, True):
        rows = check("83", "skip" if skip else "full")
        loops = [line for line in rows if b"event=backedge" in line]
        assert len(loops) == 2, rows
        assert b"attempts=0 " not in loops[int(skip)]
        assert b"retired=0" in loops[int(skip)]
    assert any(b"event=start" in row and b"retired=0" in row and b"attempts=160 " in row
               for row in check("0"))


@pytest.mark.parametrize("skip", [False, True])
def test_mixed_width_keeps_only_observed_recovery_loops(tmp_path, monkeypatch, skip):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "mixed.py"
    script.write_text(f"""\
import sys

def balance(xs, ys):
    total = 0
    for i in range(len(xs)):
        total += xs[i]
    for i in range(len(ys)):
        total -= ys[i]
    return total

large = [j << 92 for j in range(1, 81)]
small = list(range(1, 81))
out = 0
for j in range(400):
    wide = sys.argv[1] == 'large' or (sys.argv[1] == 'mix' and j < 60)
    values = large if wide else small
    out += balance([] if wide and {skip} else values, values[::-1])
print(out)
""")

    def check(mode):
        expected = invoke(tmp_path, script, mode, plain=True)
        result = invoke(tmp_path, "--stats", script, mode)
        assert result.returncode == expected.returncode == 0, result.stderr
        assert result.stdout == expected.stdout
        return result.stderr

    # First-tier completions outnumber misses by exit. They must not
    # discard an earlier observed jump or create one in a skipped loop.
    cold = check("mix")
    assert b"hits=340 " in cold, cold
    wait_for_publication(tmp_path)
    for mode in ("small", "large", "mix"):
        rows = [row for row in check(mode).splitlines() if b"entry='balance'" in row]
        loops = [row for row in rows if b"event=backedge" in row]
        assert len(loops) == (1 if skip else 2), rows
        if skip:
            continue
        if mode == "small":
            assert any(b"event=start" in row and b"attempts=400 deopts=0" in row
                       for row in rows), rows
        elif mode == "large":
            assert b"attempts=400 deopts=0" in loops[0], rows
        else:
            assert b"attempts=76 deopts=0" in loops[0], rows
            assert any(b"event=start" in row and b"attempts=340 deopts=16 retired=0" in row
                       for row in rows), rows


@pytest.mark.parametrize('op', ['//', '%'])
def test_wide_division_preserves_cached_guards(tmp_path, monkeypatch, op):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "divide.py"
    script.write_text(f"""\
import sys

def reduce_values(xs, ys):
    total = xs[0]
    for i in range(len(xs)):
        total += xs[i] {op} ys[i]
    return total

seen = []
class Override(int):
    def apply(self, x):
        seen.append(x)
        return 11
    __rmod__ = __rfloordiv__ = apply

mode = sys.argv[1]
xs = [i << (0 if mode == 'small' else 110) for i in range(1, 98)]
ys = list(range(-99, -2))
if mode == 'miss':
    ys[30] = Override(7)
    ys[43] = 0
if mode == 'large':
    ys[37] = -(1 << 30)
result = 0
for j in range(180):
    try:
        result += reduce_values(xs, ys)
    except ZeroDivisionError as exc:
        seen.append(str(exc))
print(result, len(seen), seen[:4])
""")

    def check(mode):
        expected = invoke(tmp_path, script, mode, plain=True)
        run = invoke(tmp_path, "--stats", script, mode)
        assert run.returncode == expected.returncode == 0, run.stderr
        assert run.stdout == expected.stdout
        return [row for row in run.stderr.splitlines() if b"entry='reduce_values'" in row]

    check("wide")
    wait_for_publication(tmp_path)
    for mode, event in (("wide", b"backedge"), ("small", b"start")):
        rows = check(mode)
        assert any(b"event=" + event in row and b"attempts=180 deopts=0" in row
                   for row in rows), rows
    check("miss")
    check("large")


def test_mixed_width_preserves_both_paths_to_one_loop_header(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "paths.py"
    script.write_text("""\
import sys

def count(xs, unused):
    total = 0
    high = 0
    for i in range(len(xs)):
        total += xs[i]
        if total > 0:
            high += 1
    total = 0
    return high

wide = [j << 92 for j in range(1, 41)]
small = list(range(1, 41))
if sys.argv[1] == 'neg':
    wide = [-x for x in wide]
# The first trip and the final cancellation take different jumps.
wide = wide + [-x for x in reversed(wide)]
out = 0
for j in range(400):
    values = small if j >= 60 and sys.argv[1] == 'mix' else wide
    out += count(values, [])
print(out)
""")

    def check(mode):
        reference = invoke(tmp_path, script, mode, plain=True)
        run = invoke(tmp_path, "--stats", script, mode)
        assert reference.returncode == run.returncode == 0, run.stderr
        assert reference.stdout == run.stdout
        return run.stderr

    assert b"hits=340 " in check("mix")
    wait_for_publication(tmp_path)
    active = []
    for mode in ("pos", "neg"):
        rows = [r for r in check(mode).splitlines()
                if b"entry='count'" in r and b"event=backedge" in r]
        assert len(rows) == 2, rows
        pc, = [r.split(b"pc=")[1].split()[0] for r in rows if b"attempts=400 deopts=0" in r]
        active.append(pc)
    assert active[0] != active[1]


def test_wide_recovery_retries_start_only_after_sustained_small_values(tmp_path, monkeypatch):
    import re

    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "phases.py"
    script.write_text("""\
import sys

def accumulate(xs, box):
    result = 0
    for i in range(len(xs)):
        box[0] += 1
        result -= xs[i]
    return result

box = [0]
wide = [j << 90 for j in range(1, 52)]
small = [j for j in range(1, 52)]
late = small[:3] + wide[3:]
broken = small[:3] + [None]
total = 0
for letter in sys.argv[1]:
    xs = wide if letter == "w" else late if letter == "l" else small
    try:
        total += accumulate(broken if letter == "b" else xs, box)
    except TypeError:
        total -= box[0]
print(total, box)
""")

    def check(phases):
        reference = invoke(tmp_path, script, phases, plain=True)
        result = invoke(tmp_path, "--stats", script, phases)
        assert reference.returncode == result.returncode == 0, result.stderr
        assert result.stdout == reference.stdout
        return {event: tuple(map(int, (tries, misses, retired)))
                for event, tries, misses, retired in re.findall(
                    rb"entry='accumulate' .*?event=(\w+) pc=\d+ attempts=(\d+) deopts=(\d+) retired=(\d+)",
                    result.stderr)}

    wide = "w" * 80
    small = "s" * 160
    check(wide)
    wait_for_publication(tmp_path)
    for phases in (wide * 6, wide + "sw" * 200, wide + "s" * 15):
        rows = check(phases)
        assert rows[b"start"] == (16, 16, 1), rows
        assert rows[b"backedge"] == (len(phases), 0, 0), rows
    # A small value at the jump followed by a failing operation must not
    # count as a completed sixteenth small fallback.
    rows = check(wide + ("s" * 15 + "b") * 12)
    assert rows[b"start"] == (16, 16, 1), rows
    assert rows[b"backedge"] == (272, 12, 0), rows
    for count in (1, 3):
        rows = check((wide + small) * count)
        assert rows[b"start"] == (160 * count, 16 * count, 0), rows
        assert rows[b"backedge"] == (96 * count, 0, 0), rows
    # The first item fits again, but a later element still overflows.
    # That misleading signal must not fund an unbounded series of retries.
    rows = check((wide + "l" * 80) * 4)
    assert rows[b"start"] == (32, 32, 1), rows
    assert rows[b"backedge"] == (640, 0, 0), rows


@pytest.mark.parametrize("aborts", [False, True])
def test_latch_samples_are_bounded_and_wait_for_return(tmp_path, aborts):
    (tmp_path / "sitecustomize.py").write_text("""\
from _recompyler_adapter import adapter
from recompyler import _run_training as training
read_width = adapter.wide_locals
snapshot = training._snapshot
samples = []

def measure(code):
    mask = read_width(code)
    if code.co_name == "cancel":
        samples.append(mask or 0)
    return mask

def capture(*args, **kwargs):
    job = snapshot(*args, **kwargs)
    with open("samples.txt", "w") as out:
        for _, _, functions, _ in job.values():
            for code, rows in functions.values():
                if code.co_name == "cancel":
                    for row in rows:
                        print(row[7] if len(row) > 7 else 0, *samples, file=out)
    return job

adapter.wide_locals = measure
training._snapshot = capture
""")
    script = tmp_path / "events.py"
    script.write_text(f"""\
def cancel(xs, ys):
    result = 0
    for i in range(len(xs)):
        result += xs[i]
    for j in range(len(ys)):
        result -= ys[j]
    return result

xs = [1 << 90] * 512
ys = xs[:-1] + [None] if {aborts} else xs
for call in range(120):
    try:
        cancel(xs, ys)
    except TypeError:
        pass
""")
    result = invoke(tmp_path, script, startup=tmp_path)
    assert result.returncode == 0, result.stderr
    wait_for_publication(tmp_path)
    published, *samples = map(int, (tmp_path / "samples.txt").read_text().split())
    # Two loop sites, hundreds of trips. Only a normal return commits
    # their intermediate evidence, even though the final total is zero.
    assert samples == ([4, 4] if aborts else [4, 4, 0])
    assert published == (0 if aborts else 4)


def test_real_jump_sample_preserves_side_effects_on_overflow(tmp_path, monkeypatch):
    monkeypatch.setenv('RECOMPYLER_ENTRY_STATS', '1')
    script = tmp_path / 'count.py'
    script.write_text("""\
def count(items, counter):
    n = len(items)
    for x in items:
        counter[0] += 1
        n -= x
    return n

items = [(i-8) << 89 for i in range(143)]
counter = [0]
total = 0
for turn in range(200):
    total += count(items, counter)
print(total, counter)
""")
    plain = invoke(tmp_path, script, plain=True)
    cold = invoke(tmp_path, '--stats', script)
    assert cold.returncode == plain.returncode == 0 and cold.stdout == plain.stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, '--stats', script)
    assert warm.returncode == 0 and warm.stdout == plain.stdout
    assert any(b"entry='count'" in row and b'event=backedge' in row
               and b'attempts=200 deopts=0' in row for row in warm.stderr.splitlines()), warm.stderr


def test_binary_slice_extend_and_bigint_count_warm_cache(tmp_path):
    from recompyler.ir import typed

    # 1. Exhaustive binary_slice edge cases on list, tuple, and str
    def slice_fn(seq, a, b):
        return seq[a:b]

    for seq in ([10, 20, 30, 40, 50], (1, 2, 3, 4, 5), "abcdefg"):
        for a, b in [(None, None), (1, 4), (2, None), (None, 3), (-3, None), (None, -2), (-100, 100), (4, 1)]:
            assert slice_fn(seq, a, b) == seq[a:b]

    typed.compile_typed(slice_fn)
    try:
        for seq in ([10, 20, 30, 40, 50], (1, 2, 3, 4, 5), "abcdefg"):
            for a, b in [(None, None), (1, 4), (2, None), (None, 3), (-3, None), (None, -2), (-100, 100), (4, 1)]:
                assert slice_fn(seq, a, b) == seq[a:b]
    finally:
        h = typed._HANDLES.pop(slice_fn, None)
        if h is not None:
            h.close()

    # 2. Integer partitions with itertools.count(1) and >64-bit bigints must publish
    #    to warm cache and run with ZERO deopts and ZERO retirements!
    script = tmp_path / "partitions_bigint.py"
    script.write_text(
        "import itertools\n"
        "import sys\n"
        "if sys.argv[1:] == ['real-defaultdict']:\n"
        "    from collections import defaultdict\n"
        "    print(defaultdict(lambda: 7)[0])\n"
        "elif sys.argv[1:] == ['replaced-defaultdict']:\n"
        "    import _collections\n"
        "    _collections.defaultdict = type('defaultdict', (dict,), {'__module__': 'collections'})\n"
        "def partitions(n):\n"
        "    p = [1]\n"
        "    for m in range(1, n + 1):\n"
        "        s = 0\n"
        "        for k in itertools.count(1):\n"
        "            g1 = k * (3 * k - 1) // 2\n"
        "            if g1 > m:\n"
        "                break\n"
        "            sign = 1 if (k & 1) else -1\n"
        "            s += sign * p[m - g1]\n"
        "            g2 = k * (3 * k + 1) // 2\n"
        "            if g2 <= m:\n"
        "                s += sign * p[m - g2]\n"
        "        p.append(s)\n"
        "    return p[n]\n"
        "print(partitions(1000))\n",
        encoding="utf-8",
    )
    ref = invoke(tmp_path, str(script), plain=True)
    cold = invoke(tmp_path, "--stats", str(script))
    assert ref.returncode == 0 and cold.returncode == 0 and cold.stdout == ref.stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", str(script))
    assert warm.returncode == 0 and warm.stdout == ref.stdout
    werr = warm.stderr.decode("utf-8", errors="replace")
    assert "mode=warm-cache" in werr and "__main__" in werr, werr
    assert "hits=" in werr and "hits=0" not in werr, werr
    assert "deopts=" not in werr and "retired=" not in werr, werr

    real = invoke(tmp_path, "--stats", str(script), "real-defaultdict")
    assert (real.returncode, real.stdout) == (0, b"7\r\n" + ref.stdout)
    assert b"mode=warm-cache modules=[__main__] hits=1 " in real.stderr

    replaced = invoke(tmp_path, "--stats", str(script), "replaced-defaultdict")
    assert (replaced.returncode, replaced.stdout) == (0, ref.stdout)
    # Generic reads no longer probe a defaultdict, so a list-only reader
    # must remain usable when the unrelated runtime binding changes.
    assert b"mode=warm-cache modules=[__main__] hits=1 " in replaced.stderr


def test_generic_store_rechecks_defaultdict_binding(tmp_path):
    script = tmp_path / "write_mapping.py"
    script.write_text("""\
import sys
import _collections
if sys.argv[1:]:
    _collections.defaultdict = type('defaultdict', (dict,), {'__module__': 'collections'})

def fill(out, n):
    for i in range(n):
        out['last'] = i + 1
    return out['last']

print(fill(_collections.defaultdict(), 5000))
""", encoding="utf-8")
    cold = invoke(tmp_path, "--stats", str(script))
    assert (cold.returncode, cold.stdout) == (0, b"5000\r\n")
    wait_for_publication(tmp_path)
    real = invoke(tmp_path, "--stats", str(script))
    assert (real.returncode, real.stdout) == (0, cold.stdout)
    assert b"mode=warm-cache modules=[__main__] hits=1 " in real.stderr
    replaced = invoke(tmp_path, "--stats", str(script), "replace")
    assert (replaced.returncode, replaced.stdout) == (0, cold.stdout)
    assert b"mode=warm-cache modules=[__main__] hits=0 " in replaced.stderr


def test_numpy_underflow_errstate_and_signed_zero_minmax():
    import math
    import types
    np = pytest.importorskip("numpy")
    from recompyler import _numpy_fusion as nf
    from recompyler.ir import _fork_entry_native as fork

    ns = {"np": np}
    exec(
        "def f_mul(a, b): return a * b + 1.0\n"
        "def f_div(a, b): return a / b + 1.0\n"
        "def f_sq(a): return np.square(a) + 1.0\n"
        "def f_exp(a): return np.exp(a) + 1.0\n"
        "def f_min(a, b): return (a + b).min()\n"
        "def f_max(a, b): return (a + b).max()\n",
        ns,
    )
    f_mul, f_div, f_sq, f_exp, f_min, f_max = (
        ns["f_mul"], ns["f_div"], ns["f_sq"], ns["f_exp"], ns["f_min"], ns["f_max"]
    )

    def _frame(fn, args):
        return types.SimpleNamespace(f_locals=dict(zip(fn.__code__.co_varnames[:len(args)], args)))

    for dtype in (np.float64, np.float32):
        tiny = np.full(1024, 1e-200 if dtype is np.float64 else 1e-25, dtype=dtype)
        big = np.full(1024, 1e200 if dtype is np.float64 else 1e25, dtype=dtype)
        neg = np.full(1024, -1000.0 if dtype is np.float64 else -100.0, dtype=dtype)
        cases = [(f_mul, (tiny, tiny)), (f_div, (tiny, big)), (f_sq, (tiny,))]
        if dtype is np.float64:
            cases.append((f_exp, (neg,)))
        for fn, args in cases:
            res = nf.compile_fused_np(fn, frame=_frame(fn, args), min_size=16)
            assert res is not None, (fn.__name__, dtype)
            h = fork.install_fused_np(fn, *res[0])
            try:
                with np.errstate(under="raise"):
                    with pytest.raises(FloatingPointError):
                        fn(*args)
            finally:
                h.close()
        for pair in ([-0.0, 0.0], [0.0, -0.0], [-0.0, -0.0], [0.0, 0.0]):
            arr = np.array(pair * 64, dtype=dtype)
            z = np.zeros_like(arr)
            for fn in (f_min, f_max):
                ref = fn(arr, z)
                res = nf.compile_fused_np(fn, frame=_frame(fn, (arr, z)), min_size=16)
                assert res is not None
                h = fork.install_fused_np(fn, *res[0])
                try:
                    got = fn(arr, z)
                    assert math.copysign(1.0, float(got)) == math.copysign(1.0, float(ref))
                finally:
                    h.close()


def test_math_attrs_is_integer_pow_isqrt_iir_and_scalar_bigint_warm_cache(tmp_path):
    import math
    from recompyler.ir import typed

    # Direct edge-case verification for (-0.0) ** 0.5 == +0.0, float.is_integer(), and math.isqrt
    def pow_edge(x):
        return (x ** 0.5, x ** 2.0, x.is_integer())

    def isqrt_edge(n):
        return math.isqrt(n)

    for v in (0.0, -0.0, 4.0, 2.25):
        ref = pow_edge(v)
        assert ref[0] == v ** 0.5
    typed.compile_typed(pow_edge)
    typed.compile_typed(isqrt_edge)
    try:
        for v in (0.0, -0.0, 4.0, 2.25, float("inf"), float("nan")):
            r0, r1, r2 = pow_edge(v)
            if v == 0.0:
                assert math.copysign(1.0, r0) == 1.0  # (-0.0) ** 0.5 is +0.0
            assert r2 is v.is_integer()
        for n in (0, 1, 2, 3, 4, 15, 16, 17, (1 << 50) - 1, 1 << 50, (1 << 50) + 1, 1 << 60):
            assert isqrt_edge(n) == math.isqrt(n)
    finally:
        for fn in (pow_edge, isqrt_edge):
            h = typed._HANDLES.pop(fn, None)
            if h is not None:
                h.close()

    # End-to-end warm cache test covering: import math + math.sin, multi-store_attr method inlining,
    # float.is_integer() + ** 0.5 inlining, and scalar bigint recurrence (fib_digits).
    script = tmp_path / "general_warm.py"
    script.write_text(
        "import math\n"
        "def is_pent(n):\n"
        "    return (((1 + 24 * n) ** 0.5 + 1) / 6).is_integer()\n"
        "def count_pent(limit):\n"
        "    c = 0\n"
        "    for i in range(1, limit):\n"
        "        if is_pent(i):\n"
        "            c += 1\n"
        "    return c\n"
        "class IIR:\n"
        "    def __init__(self, b0, b1, b2, a1, a2):\n"
        "        self.b0, self.b1, self.b2, self.a1, self.a2 = b0, b1, b2, a1, a2\n"
        "        self.x1 = self.x2 = self.y1 = self.y2 = 0.0\n"
        "    def process(self, x):\n"
        "        y = self.b0 * x + self.b1 * self.x1 + self.b2 * self.x2 - self.a1 * self.y1 - self.a2 * self.y2\n"
        "        self.x2 = self.x1\n"
        "        self.x1 = x\n"
        "        self.y2 = self.y1\n"
        "        self.y1 = y\n"
        "        return y\n"
        "def run_iir(n):\n"
        "    f = IIR(0.25, 0.5, 0.25, -0.5, 0.2)\n"
        "    s = 0.0\n"
        "    for i in range(n):\n"
        "        s += f.process(math.sin(i * 0.01))\n"
        "    return s\n"
        "def fib_digits(target):\n"
        "    a, b = 1, 1\n"
        "    idx = 2\n"
        "    limit = 10 ** (target - 1)\n"
        "    while b < limit:\n"
        "        a, b = b, a + b\n"
        "        idx += 1\n"
        "    return idx\n"
        "print(count_pent(5000), run_iir(5000).hex(), fib_digits(1000))\n",
        encoding="utf-8",
    )
    ref = invoke(tmp_path, str(script), plain=True)
    cold = invoke(tmp_path, "--stats", str(script))
    assert ref.returncode == 0 and cold.returncode == 0 and cold.stdout == ref.stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", str(script))
    assert warm.returncode == 0 and warm.stdout == ref.stdout
    werr = warm.stderr.decode("utf-8", errors="replace")
    assert "mode=warm-cache" in werr and "__main__" in werr, werr
    assert "hits=" in werr and "hits=0" not in werr, werr
    assert "retired=" not in werr, werr
    # Only the one-time CPython inline-cache specialization (<=8) may deopt on IIR attributes.
    if "deopts=" in werr:
        deopts = int(werr.split("deopts=", 1)[1].split()[0])
        assert deopts <= 8, werr


def test_deopt_ratio_self_retirement_and_generic_roi_gate():
    from recompyler.ir import _fork_entry_native as fork
    from recompyler.ir import typed

    # 1. Alternating 50% hit/deopt self-retires at 64 entries.
    def flaky_add(x):
        return x + 1

    for _ in range(100):
        flaky_add(1)

    class _Custom:
        def __add__(self, other):
            return 99

    custom = _Custom()
    typed.compile_typed(flaky_add)
    try:
        st0 = fork.runtime_stats()
        for i in range(200):
            assert flaky_add(1 if i % 2 == 0 else custom) == (2 if i % 2 == 0 else 99)
        st1 = fork.runtime_stats()
        assert st1["retired"] - st0["retired"] >= 1
        assert st1["entries"] - st0["entries"] == 64
        assert st1["deopts"] - st0["deopts"] == 32
    finally:
        h = typed._HANDLES.pop(flaky_add, None)
        if h is not None:
            h.close()

    # 2. Compile-time ROI gate declines small loop-free generic start entries when trained.
    def tiny_generic(x):
        return str(x) + "!"

    tiny_generic(42)
    with pytest.raises(typed.UnsupportedBytecode):
        typed.compile_typed(tiny_generic, install=False, _observed={id(tiny_generic.__code__): {(1, None)}})


def test_call_site_specialization_higher_order_warm_cache(tmp_path):
    import dis
    from recompyler.ir import _fork_entry_native as fork
    from recompyler.ir import typed

    # 1. Anonymous lambda repeated calls hit natively via code/globals identity guard.
    def mk_lam():
        return lambda x: x * x + 1.0

    def map_sum(fn, n):
        s = 0.0
        for i in range(n):
            s += fn(i * 0.001)
        return s

    lam0 = mk_lam()
    ref = map_sum(lam0, 1000)
    fb = {("call", id(map_sum.__code__), ins.offset): lam0
          for ins in dis.get_instructions(map_sum) if ins.opname == "CALL" and ins.offset > 16}
    typed.compile_typed(map_sum, _feedback=fb)
    try:
        st0 = fork.runtime_stats()
        assert map_sum(mk_lam(), 1000) == ref
        assert map_sum(mk_lam(), 1000) == ref
        st1 = fork.runtime_stats()
        assert st1["deopts"] == st0["deopts"]
        assert st1["completions"] - st0["completions"] >= 2
        # Passing a different lambda must bail cleanly and produce the exact result.
        alt_ref = 0.0
        for i in range(100):
            alt_ref += i * 0.001 + 2.0
        assert map_sum(lambda x: x + 2.0, 100) == alt_ref
    finally:
        h = typed._HANDLES.pop(map_sum, None)
        if h is not None:
            h.close()

    # 2. End-to-end zero-flag CLI + warm-cache publication on higher-order Simpson integration.
    script = tmp_path / "simpson_ho.py"
    script.write_text(
        "import math\n"
        "def integrand(x):\n"
        "    return math.sin(x) * math.exp(-0.1 * x)\n"
        "def simpson(f, a, b, n):\n"
        "    h = (b - a) / n\n"
        "    s = f(a) + f(b)\n"
        "    for i in range(1, n):\n"
        "        x = a + i * h\n"
        "        if i & 1:\n"
        "            s += 4.0 * f(x)\n"
        "        else:\n"
        "            s += 2.0 * f(x)\n"
        "    return s * h / 3.0\n"
        "print(simpson(integrand, 0.0, math.pi, 10000).hex())\n",
        encoding="utf-8",
    )
    ref_run = invoke(tmp_path, str(script), plain=True)
    cold = invoke(tmp_path, "--stats", str(script))
    assert ref_run.returncode == 0 and cold.returncode == 0 and cold.stdout == ref_run.stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", str(script))
    assert warm.returncode == 0 and warm.stdout == ref_run.stdout
    werr = warm.stderr.decode("utf-8", errors="replace")
    assert "mode=warm-cache" in werr and "__main__" in werr, werr
    assert "hits=" in werr and "hits=0" not in werr, werr
    assert "deopts=" not in werr and "retired=" not in werr, werr


def test_inline_set_contains_len_tombstones_dict_get_and_isinstance():
    from recompyler.ir import typed

    # 1. len(set) with tombstones must read PySetObject.used (offset 24), never fill (offset 16).
    def get_len(c):
        return len(c)

    s = set(range(100))
    for k in range(0, 80, 2):
        s.remove(k)
    assert get_len(s) == 60
    typed.compile_typed(get_len)
    try:
        assert get_len(s) == 60
        assert get_len(frozenset(s)) == 60
        assert get_len({"a": 1, "b": 2}) == 2
        assert get_len([1, 2, 3]) == 3
    finally:
        h = typed._HANDLES.pop(get_len, None)
        if h is not None:
            h.close()

    # 2. Inline set/frozenset membership with ints, strings, tombstones, and CustomEq soundness.
    def count_in_set(st, n):
        c = 0
        for i in range(n):
            if i in st:
                c += 1
        return c

    def count_str_in_set(st, words):
        c = 0
        for w in words:
            if w in st:
                c += 1
        return c

    class CustomEq:
        def __hash__(self): return 42
        def __eq__(self, other): return other == 42

    assert count_in_set(s, 100) == 60
    kws = {"if", "else", "def", "return"}
    words = ["if", "x", "def", "y", "return"] * 50
    assert count_str_in_set(kws, words) == 150
    typed.compile_typed(count_in_set)
    typed.compile_typed(count_str_in_set)
    try:
        assert count_in_set(s, 100) == 60
        assert count_in_set(frozenset(s), 100) == 60
        assert count_in_set({CustomEq(), 1.0, True}, 100) == 2
        assert count_str_in_set(kws, words) == 150
    finally:
        for fn in (count_in_set, count_str_in_set):
            h = typed._HANDLES.pop(fn, None)
            if h is not None:
                h.close()

    # 3. Sync-free dict.get(k, default) and isinstance(x, cls) (including subclass & custom metaclass).
    class Node:
        pass

    class SubNode(Node):
        pass

    class CustomMeta(type):
        def __instancecheck__(cls, inst):
            return inst == 777

    class Magic(metaclass=CustomMeta):
        pass

    def sum_dict_get(d, keys):
        tot = 0
        for k in keys:
            tot += d.get(k, 5)
        return tot

    def check_inst(items, cls):
        c = 0
        for x in items:
            if isinstance(x, cls):
                c += 1
        return c

    d = {"a": 10, "b": 20}
    ks = ["a", "b", "c"] * 50
    objs = [Node(), SubNode(), 777, "hi"] * 40
    assert sum_dict_get(d, ks) == 1750
    assert check_inst(objs, Node) == 80
    typed.compile_typed(sum_dict_get)
    typed.compile_typed(check_inst)
    try:
        assert sum_dict_get(d, ks) == 1750
        assert check_inst(objs, Node) == 80
        assert check_inst(objs, Magic) == 40  # Custom metaclass __instancecheck__ must bail cleanly!
    finally:
        for fn in (sum_dict_get, check_inst):
            h = typed._HANDLES.pop(fn, None)
            if h is not None:
                h.close()


def test_cold1_general_stencils_zero_llvm_and_guards(tmp_path):
    import math
    from recompyler._stencil_compile import compile_stencil
    from recompyler.ir import _fork_entry_native as fork

    # 1. Verify math.<fn> module-attribute guard catches monkey-patching math.sin!
    ns_sin = {}
    exec(
        "import math\n"
        "def sum_sin(n):\n"
        "    s = 0.0\n"
        "    for i in range(n):\n"
        "        s += math.sin(i * 0.1)\n"
        "    return s\n",
        ns_sin,
    )
    sum_sin = ns_sin["sum_sin"]

    spec = compile_stencil(sum_sin, require_loop=True)
    assert spec is not None
    h = fork.install_stencil(sum_sin, *spec)
    orig_sin = math.sin
    try:
        ref = sum(orig_sin(i * 0.1) for i in range(20))
        assert abs(sum_sin(20) - ref) < 1e-12
        math.sin = lambda x: 1.0
        assert sum_sin(20) == 20.0  # mguard must detect patched math.sin and bail cleanly!
    finally:
        math.sin = orig_sin
        h.close()

    # 2. Verify (-0.0) ** 0.5 == +0.0 and custom metaclass __instancecheck__ bailout in stencils.
    def pow_half(x):
        return x ** 0.5

    sp_pow = compile_stencil(pow_half, arg_kinds=[1])  # ST_ARG_F64
    assert sp_pow is not None
    hp = fork.install_stencil(pow_half, *sp_pow)
    try:
        r_neg0 = pow_half(-0.0)
        assert r_neg0 == 0.0 and math.copysign(1.0, r_neg0) == 1.0
    finally:
        hp.close()

    ns_meta = {}
    exec(
        "class Meta(type):\n"
        "    def __instancecheck__(cls, inst):\n"
        "        return isinstance(inst, int)\n"
        "class Custom(metaclass=Meta):\n"
        "    pass\n"
        "def count_custom(items, cls):\n"
        "    c = 0\n"
        "    for x in items:\n"
        "        if isinstance(x, cls):\n"
        "            c += 1\n"
        "    return c\n",
        ns_meta,
    )
    count_custom = ns_meta["count_custom"]
    Custom = ns_meta["Custom"]
    sp_cc = compile_stencil(count_custom, require_loop=True)
    assert sp_cc is not None
    hcc = fork.install_stencil(count_custom, *sp_cc)
    try:
        assert count_custom([1, "a", 2, 3], Custom) == 3
    finally:
        hcc.close()

    # 3. End-to-end zero-flag Cold #1 CLI run: ALL 5 workloads must accelerate on Cold #1 via stencils (zero tier1_jit)!
    script = tmp_path / "cold1_general_stencils.py"
    script.write_text(
        "import math\n"
        "def is_pent(n):\n"
        "    return (((1 + 24 * n) ** 0.5 + 1) / 6).is_integer()\n"
        "def euler44(limit):\n"
        "    best = 10**18\n"
        "    for j in range(1, limit):\n"
        "        pj = j * (3 * j - 1) // 2\n"
        "        for k in range(j - 1, 0, -1):\n"
        "            pk = k * (3 * k - 1) // 2\n"
        "            d = pj - pk\n"
        "            if d >= best:\n"
        "                break\n"
        "            if is_pent(pj + pk) and is_pent(d):\n"
        "                best = d\n"
        "    return best\n"
        "def integrand(x):\n"
        "    return math.sin(x) * math.exp(-0.1 * x)\n"
        "def simpson(f, a, b, n):\n"
        "    h = (b - a) / n\n"
        "    s = f(a) + f(b)\n"
        "    for i in range(1, n):\n"
        "        x = a + i * h\n"
        "        if i & 1:\n"
        "            s += 4.0 * f(x)\n"
        "        else:\n"
        "            s += 2.0 * f(x)\n"
        "    return s * h / 3.0\n"
        "def count_in_set(s, n):\n"
        "    c = 0\n"
        "    for i in range(n):\n"
        "        if i in s:\n"
        "            c += 1\n"
        "    return c\n"
        "class Node: pass\n"
        "class SubNode(Node): pass\n"
        "def count_nodes(items):\n"
        "    c = 0\n"
        "    for x in items:\n"
        "        if isinstance(x, Node):\n"
        "            c += 1\n"
        "    return c\n"
        "def sum_isqrt(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += math.isqrt(i)\n"
        "    return s\n"
        "s = set(range(0, 2000, 2))\n"
        "for k in range(0, 1000, 4): s.remove(k)\n"
        "items = [Node(), SubNode(), 1, 'a'] * 500\n"
        "print(euler44(300), simpson(integrand, 0.0, math.pi, 5000).hex(),\n"
        "      count_in_set(s, 5000), count_nodes(items), sum_isqrt(5000))\n",
        encoding="utf-8",
    )
    ref = invoke(tmp_path, str(script), plain=True)
    cold = invoke(tmp_path, "--stats", str(script))
    assert ref.returncode == 0 and cold.returncode == 0 and cold.stdout == ref.stdout
    err = cold.stderr.decode("utf-8", errors="replace")
    assert "mode=cold" in err, err
    assert "tier1_jit=" not in err, f"should stay zero-LLVM on Cold #1: {err}"
    for fn_name in ("euler44", "simpson", "count_in_set", "count_nodes", "sum_isqrt"):
        assert fn_name in err, f"{fn_name} did not compile as a Cold-1 stencil: {err}"


def test_stage2_pyobj_containers_recursion_and_osr_deopt():
    import sys
    from recompyler._stencil_compile import (
        ST_ARG_I64_SEQ_RW, ST_ARG_PY_LIST, compile_stencil,
    )
    from _recompyler_adapter import adapter as fork

    if not hasattr(fork, "install_stencil"):
        pytest.skip("requires fork adapter with Tier-0 stencil engine")

    ns = {}
    exec(
        "def fib(n):\n"
        "    if n < 2:\n"
        "        return n\n"
        "    return fib(n - 1) + fib(n - 2)\n"
        "def build_squares(n):\n"
        "    out = []\n"
        "    for i in range(n):\n"
        "        out.append(i * i)\n"
        "    return out\n"
        "def count_words(words):\n"
        "    d = {}\n"
        "    for w in words:\n"
        "        d[w] = d.get(w, 0) + 1\n"
        "    return d\n"
        "def unique_mod(n, m):\n"
        "    s = set()\n"
        "    for i in range(n):\n"
        "        s.add(i % m)\n"
        "    return s\n"
        "def append_squares(items, out):\n"
        "    for i in range(len(items)):\n"
        "        out.append(items[i] * items[i])\n"
        "    return len(out)\n"
        "def count_into(words, d):\n"
        "    for w in words:\n"
        "        d[w] = d.get(w, 0) + 1\n"
        "    return len(d)\n"
        "def copy_into(src, out):\n"
        "    for x in src:\n"
        "        out.append(x)\n"
        "    return len(out)\n"
        "def mixed_mutations(items, out):\n"
        "    for i in range(len(items)):\n"
        "        items[i] += 1\n"
        "        out.append(items[i] * items[i])\n"
        "    return len(out)\n",
        ns,
    )
    def compile_append_squares(items, out):
        return compile_stencil(ns["append_squares"], frame=sys._getframe(), require_loop=True)

    # A partial native exit cannot publish both shadow writes and live mutations.
    assert compile_stencil(
        ns["mixed_mutations"], arg_kinds=(ST_ARG_I64_SEQ_RW, ST_ARG_PY_LIST), require_loop=True,
    ) is None

    handles = []
    observations = {}
    try:
        for name in ("fib", "build_squares", "count_words", "unique_mod",
                     "append_squares", "count_into", "copy_into"):
            if name == "append_squares":
                spec = compile_append_squares([1], [])
            else:
                spec = compile_stencil(ns[name], require_loop=True)
            assert spec is not None, name
            handles.append(fork.install_stencil(ns[name], *spec))
            observations[name] = spec[-1][4]

        assert ns["fib"](25) == 75025
        assert ns["fib"](20) == 6765
        assert ns["build_squares"](1000) == [i * i for i in range(1000)]
        words = [f"tok_{i % 37}" for i in range(2000)]
        ref = {}
        for w in words:
            ref[w] = ref.get(w, 0) + 1
        assert ns["count_words"](words) == ref
        assert ns["unique_mod"](5000, 97) == set(range(97))

        # Mid-loop int64 overflow resumes in the interpreter at the exact bytecode (no double append).
        items = list(range(300))
        items[150] = 10 ** 12
        out = []
        before = fork.runtime_stats()["deopts"]
        assert ns["append_squares"](items, out) == 300
        assert out == [x * x for x in items]
        assert fork.runtime_stats()["deopts"] == before + 1

        # Mid-loop TypeError (unhashable key) leaves exactly CPython's partial dict state.
        bad = [f"k{i % 7}" for i in range(100)] + [[1, 2]] + ["after"]
        d = {}
        before = fork.runtime_stats()["deopts"]
        with pytest.raises(TypeError):
            ns["count_into"](bad, d)
        exp = {}
        for w in bad[:100]:
            exp[w] = exp.get(w, 0) + 1
        assert d == exp
        assert fork.runtime_stats()["deopts"] == before + 1

        # Keys with user-defined __hash__/__eq__ must never be hashed inside a stencil.
        calls = []

        class K:
            def __init__(self, v):
                self.v = v

            def __hash__(self):
                calls.append(self.v)
                return hash(self.v)

            def __eq__(self, other):
                return isinstance(other, K) and other.v == self.v

        keys = [K(i % 3) for i in range(30)]
        res = ns["count_words"](keys)
        assert sorted(k.v for k in res) == [0, 1, 2] and len(calls) == 60

        # An exact dict may still contain a key whose equality runs Python code.
        equal_calls = []

        class ExistingKey:
            def __hash__(self):
                return hash(1)

            def __eq__(self, other):
                equal_calls.append(other)
                return other == 1

        d = {ExistingKey(): 10}
        before = fork.runtime_stats()
        assert ns["count_into"]([1], d) == 1
        assert list(d.values()) == [11]
        assert equal_calls == [1, 1]
        assert fork.runtime_stats() == before

        # range(len(items)) bounds the aliased case even as append grows the list.
        src = [1, 2, 3]
        before = fork.runtime_stats()
        assert ns["append_squares"](src, src) == 6
        assert src == [1, 2, 3, 1, 4, 9]
        assert fork.runtime_stats() == before

        src = [1, 2, 3]
        out = []
        assert ns["append_squares"](src, out) == 3
        assert out == [1, 4, 9]
        d = {}
        assert ns["count_into"](["x", "x", "y"], d) == 2
        assert d == {"x": 2, "y": 1}
        assert ns["copy_into"](src, list(src)) == 6
        assert {name for name, obs in observations.items() if not obs[0]} == set()

        # Refcounts of non-immortal objects stay balanced.
        w = "".join(["ab", "cd"])
        before = sys.getrefcount(w)
        for _ in range(200):
            ns["count_words"]([w, w])
            ns["copy_into"]([w], [])
        assert sys.getrefcount(w) == before
    finally:
        for h in handles:
            h.close()


@pytest.mark.parametrize("vector", [False, True])
def test_repeated_storage_plans_restore_without_losing_guards(tmp_path, monkeypatch, vector):
    monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", "1")
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    script = tmp_path / "work.py"
    source = """from array import array
import sys
def apply(data):
    for i in range(len(data)):
        data[i] += 3.
        data[i] *= 0.5
data = array('d', [1., 2.] * 5000)
if 'boxed' in sys.argv:
    data = list(data)
for _ in range(4):
    apply(data)
print(sum(data))
""" if vector else """def apply(n):
    data = [0] * n
    total = 0
    for i in range(n):
        data[i] = i + 1
        total += data[i] * data[i]
    return total
print(apply(20000))
"""
    script.write_text(source)
    expected = invoke(tmp_path, script, plain=True)
    first = invoke(tmp_path, "--stats", script)
    assert first.returncode == expected.returncode == 0 and first.stdout == expected.stdout
    assert b"stencils=1(apply)" in first.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script)
    assert warm.returncode == 0 and warm.stdout == expected.stdout
    assert b"stencil_reused=1" in warm.stderr, warm.stderr
    if vector:
        assert b"simd_hits=4" in warm.stderr
        boxed = invoke(tmp_path, "--stats", script, "boxed")
        assert boxed.returncode == 0 and boxed.stdout == expected.stdout
        assert b"simd_hits=" not in boxed.stderr
        monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", "0")
        disabled = invoke(tmp_path, "--stats", script)
        assert disabled.returncode == 0 and disabled.stdout == expected.stdout
        assert b"simd_hits=" not in disabled.stderr
    script.write_text(source.replace("3.", "7.") if vector else source.replace("i + 1", "i + 3"))
    changed = invoke(tmp_path, "--stats", script)
    assert changed.stdout == invoke(tmp_path, script, plain=True).stdout != first.stdout
    assert b"stencil_reused=" not in changed.stderr


def test_short_update_still_trains_ordinary_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_SIMD", "1")
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    script = tmp_path / "tiny.py"
    script.write_text("""from array import array
def apply(data):
    for i in range(len(data)):
        data[i] += 3.
        data[i] *= 0.5
data = array('d', [1., 2.] * 10)
apply(data)
print(sum(data))
""")
    cold = invoke(tmp_path, "--stats", script)
    assert cold.returncode == 0 and b"stencils=1(apply)" in cold.stderr
    assert b"simd_hits=" not in cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script)
    assert warm.returncode == 0 and warm.stdout == cold.stdout
    assert b"mode=warm-cache" in warm.stderr and b"stencil_reused=" not in warm.stderr


def test_cached_circular_scratch_rechecks_length(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    script = tmp_path / "history.py"
    script.write_text("""import sys
def apply(n):
    a = [7] * n
    for i in range(n):
        a[i] = a[i-16] + i
    return a[-16] + a[-1]
print(sum(apply(int(sys.argv[1])) for _ in range(10)))
""")
    cold = invoke(tmp_path, "--stats", script, "200000")
    assert cold.returncode == 0 and b"stencils=1(apply)" in cold.stderr
    wait_for_publication(tmp_path)
    for n in ("200000", "33", "131072"):
        warm = invoke(tmp_path, "--stats", script, n)
        expected = invoke(tmp_path, script, n, plain=True)
        assert warm.returncode == expected.returncode == 0 and warm.stdout == expected.stdout
        assert b"stencil_reused=1" in warm.stderr and b"deopts=" not in warm.stderr, warm.stderr
        assert b"hits=10 " in warm.stderr, warm.stderr


def test_cached_generator_observes_only_taken_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    path = tmp_path / "gen.py"
    path.write_text("""import sys
def apply(n):
    a = [3] * n
    for i in range(n):
        a[i] = a[i-1] - a[i-2] + i
    return a[-1]
print(sum(apply(50000) if sys.argv[1] == 'yes' else 7 for _ in range(4)))
""")
    cold = invoke(tmp_path, "--stats", path, "yes")
    assert cold.returncode == 0 and b"stencils=1(apply)" in cold.stderr
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", path, "yes")
    assert warm.returncode == 0 and warm.stdout == cold.stdout
    assert b"stencil_reused=1" in warm.stderr and b"hits=4 " in warm.stderr, warm.stderr
    skipped = invoke(tmp_path, "--stats", path, "no")
    assert skipped.returncode == 0 and skipped.stdout.strip() == b"28"
    assert b"stencil_reused=" not in skipped.stderr and b"(apply)" not in skipped.stderr


@pytest.mark.parametrize("sequence", ["list", "tuple"])
def test_indexed_remainder_keeps_compact_start_and_recovers_wide_loop(tmp_path, monkeypatch, sequence):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "remainder.py"
    script.write_text(f"""\
import sys
events = []

def reduce_values(xs, ys):
    result = 0
    for i in range(len(xs)):
        result += xs[i] % ys[i]
    return result

class Change(list):
    def __getitem__(self, index):
        if index == 17:
            events.append(xs[index])
            xs[index] = 0
        return super().__getitem__(index)

class Other(int):
    def __rmod__(self, x):
        events.append(x)
        return 31

mode = sys.argv[1]
shift = 0 if mode == 'small' else 120
values = [(i << shift) - 3 for i in range(1, 121)]
ys = list(range(-123, -3))
if mode == 'change':
    ys = Change(ys)
if mode == 'error':
    ys[41] = Other(3)
    ys[52] = 0
if mode == 'boundary':
    ys[33] = 1 << 30
xs = {sequence}(values)
result = 0
for j in range(200):
    if mode == 'change':
        xs = list(values)
    try:
        result += reduce_values(xs, ys)
    except ZeroDivisionError as exc:
        events.append(str(exc))
print(result, len(events), events[:4])
""")

    def run(mode):
        plain = invoke(tmp_path, script, mode, plain=True)
        result = invoke(tmp_path, "--stats", script, mode)
        assert plain.returncode == result.returncode == 0, result.stderr
        assert plain.stdout == result.stdout
        return [row for row in result.stderr.splitlines() if b"entry='reduce_values'" in row]

    run("wide")
    wait_for_publication(tmp_path)
    for mode, entry in (("small", b"start"), ("wide", b"backedge")):
        rows = run(mode)
        assert any(b"event=" + entry in row and b"attempts=200 deopts=0" in row
                   for row in rows), rows
    for mode in ("change", "error", "boundary"):
        run(mode)


@pytest.mark.parametrize("body", [
    """    for x in range(n):
        if x % mod == 0:
            y = x * 2 + 1
            z = y * y - x
            v = (z ^ y) & 255
            yield v + z + y + x""",
    """    return (x*x + 2*x + 3 + (x*x - 1) for x in range(n) if x % mod == 0)""",
], ids=["function", "expression"])
def test_generator_jumps_leave_later_resume_training_open(tmp_path, monkeypatch, body):
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "steps.py"
    script.write_text(f"""import sys
def steps(n, mod):
{body}
print(sum(steps(3200, int(sys.argv[1]))))
""")
    sparse = invoke(tmp_path, "--stats", script, "4000")
    assert sparse.returncode == 0 and sparse.stdout == invoke(tmp_path, script, "4000", plain=True).stdout
    assert not list((tmp_path / "cache").rglob("feedback"))
    assert not list((tmp_path / "cache").rglob("ready"))
    dense = invoke(tmp_path, "--stats", script, "1")
    expected = invoke(tmp_path, script, "1", plain=True)
    assert dense.returncode == expected.returncode == 0 and dense.stdout == expected.stdout
    wait_for_publication(tmp_path)
    warm = invoke(tmp_path, "--stats", script, "1")
    assert warm.returncode == 0 and warm.stdout == expected.stdout
    assert b"event=resume" in warm.stderr and b"attempts=3200 deopts=0" in warm.stderr, warm.stderr
    changed = invoke(tmp_path, "--stats", script, "4000")
    assert changed.returncode == 0 and changed.stdout == sparse.stdout

"""Route decisions never require an extra script execution."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from recompyler._session_policy import SessionPolicy


def make(tmp_path, source, **options):
    path = tmp_path / "work.py"
    path.write_text(source)
    return SessionPolicy(path.read_bytes(), str(path), **options)


def test_guarded_imports_choose_three_routes_without_importing(tmp_path):
    (tmp_path / "counts.py").write_text("calls = 0\n")
    p = make(tmp_path, """
import sys as s
if s.argv[1] == 'worker':
    import atexit
    atexit.register(print, 'end')
if s.argv[1] == 'reset':
    import counts as c
    c.calls += 1
    print(c.calls)
print(s.argv[1])
""")
    assert p.choose(["worker"])[0] == "process"
    assert p.choose(["hello"])[0] == "shared"
    assert p.choose(["reset"])[0] == "local"
    assert p.choose([])[0] == "process"
    assert "counts" not in sys.modules


def test_no_evaluation_of_unknown_branch(tmp_path):
    p = make(tmp_path, """
import sys
if int(sys.argv[1]):
    open("should_not_exist", "w")
""")
    assert p.choose(["0"])[0] == "process"


@pytest.mark.parametrize("source", [
    "import random\nrandom.seed(123)",
    "import threading",
    "import atexit as a\na.register(print, 'end')",
    "import sys\nsys.foo=1",
    "import numpy as np\nnp.seterr(invalid='raise')",
    "import numpy as np\nnp.random.seed(100)",
    "import sys\nsys.stdout.close()",
    "import sys\nsys.argv[1] = 'x'\nif sys.argv[1]=='x': open('x')",
    "import sys\ns=sys\ns.argv.reverse()",
    "import sys\nsys=1\nif sys.argv[1]=='x': open('x')",
    "f=eval\nf('print(1)')",
    "def hidden():\n    import os\n    os.chdir('..')\nhidden()",
    "import importlib\nimportlib.import_module('os')",
    "getattr(print, 'x')",
    "class Complex: pass",
    "from package import helper",
    "import abc_unknown_plugin",
])
def test_uncertain_cases_use_process(tmp_path, source):
    assert make(tmp_path, source).choose(["y"])[0] == "process"


def test_helper_drift_and_module_shadow(tmp_path):
    helper = tmp_path / "my_counts.py"
    helper.write_text("count=0")
    p = make(tmp_path, "import my_counts\nmy_counts.count += 1")
    assert p.choose([])[0] == "local"
    helper.write_text("import atexit\natexit.register(print, 'bye')")
    assert p.choose([]) == ("process", "changed-helper")
    assert make(tmp_path, "import my_counts").choose([])[0] == "process"
    (tmp_path / "numpy.py").write_text("calls=0")
    assert make(tmp_path, "import numpy as np").choose([]) == ("process", "shadowed-import")


def test_changed_script_forces_new_interpreter(tmp_path):
    p = make(tmp_path, "print(2)")
    Path(p.filename).write_text("import random")
    assert p.choose([]) == ("process", "changed-script")


LOOP = "def total(n):\n    x=0\n    for i in range(n): x+=i\n    return x\nprint(total(100))"


def test_timing_requires_consistent_slow_work_and_clear_wins(tmp_path):
    p = make(tmp_path, LOOP)
    for time in [700, 3, 110]:
        p.observe(["1"], "shared", time)
    assert p.choose(["1"])[0] == "shared"
    p.observe(["1"], "shared", 130)
    for time in [80, 150, 81]:
        assert p.choose(["1"]) == ("process", "timing-trial")
        p.observe(["1"], "process", time)
    assert p.choose(["1"]) == ("process", "measured-faster")
    assert p.choose(["2"])[0] == "shared"
    p.observe(["1"], "process", 103)
    assert p.choose(["1"])[0] == "shared"


def test_timing_cannot_bypass_required_process(tmp_path):
    p = make(tmp_path, "import random\n" + LOOP)
    for _ in range(5):
        p.observe([], "process", 10000)
        p.observe([], "shared", 0.01)
    assert p.choose([]) == ("process", "unknown-import")


def test_history_bounded_and_no_trials_for_no_jit_or_module_loops(tmp_path):
    p = make(tmp_path, LOOP)
    for i in range(300):
        p.observe([str(i)], "shared", 120)
    p.observe(["x"*3000], "shared", 110)
    assert len(p.history) == 128 and ("0",) not in p.history and ("x"*3000,) not in p.history
    for source, learn in [(LOOP, False), ("for i in range(100): print(i)", True)]:
        p = make(tmp_path, source, learn=learn)
        for _ in range(4):
            p.observe([], "shared", 130)
        assert p.choose([])[0] == "shared" and not p.history


def test_cache_identity_partitions_import_roots(tmp_path, monkeypatch):
    import _recompyler_run as runner
    adapter = SimpleNamespace(COMPILER_DIGEST="one", run_cache_build=lambda: "build",
                              python_image=lambda: ("image",))
    def key():
        return runner._run_directory(adapter, str(tmp_path / "a.py"), str(tmp_path), "auto")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    packaged = key()
    monkeypatch.setenv("PYTHONPATH", os.fspath(tmp_path))
    other = key()
    assert other != packaged and other == key()
    monkeypatch.setattr(runner, "_ROOT", str(tmp_path / "alternate"))
    assert key() not in (packaged, other)


def test_persistent_choice_is_scoped_and_reversible(tmp_path, monkeypatch):
    from recompyler import _session_policy as policy

    marker = tmp_path / "choice"
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    monkeypatch.setattr(policy, "_marker", lambda filename: marker)
    path = tmp_path / "work.py"
    path.write_text(LOOP)
    def load(**options):
        return SessionPolicy(path.read_bytes(), str(path), persist=True, **options)

    argv = ["private-argument"]
    p = load()
    for _ in range(3):
        p.observe(argv, "shared", 150)
        p.observe(argv, "process", 60)
    p.save()
    assert b"private-argument" not in marker.read_bytes()
    assert load().choose(argv) == ("process", "cached-faster")
    assert load().choose(["different"])[0] == "shared"
    assert load(arrays=True).choose(argv)[0] == "shared"
    assert load(learn=False).choose(argv)[0] == "shared"
    with monkeypatch.context() as changed:
        changed.chdir(tmp_path)
        assert load().choose(argv)[0] == "shared"
    prior = load()
    assert prior.choose(argv)[1] == "cached-faster"
    for _ in range(2):
        prior.observe(argv, "process", 180)
    assert prior.choose(argv)[0] == "shared"
    prior.save()
    assert load().choose(argv)[0] == "shared"
    p.save()
    path.write_text(LOOP + "\n# revision")
    assert load().choose(argv)[0] == "shared"
    marker.write_bytes(b"\xff")
    assert load().choose(argv)[0] == "shared"


def test_no_persist_when_helper_or_external_effects_present(tmp_path, monkeypatch):
    from recompyler import _session_policy as policy
    monkeypatch.setattr(policy, "_marker", lambda filename: pytest.fail("unexpected cache access"))
    (tmp_path / "myhelper.py").write_text("calls = 0")
    for prefix in ["import random\n", "import myhelper\n"]:
        p = make(tmp_path, prefix + LOOP, persist=True)
        assert p.digest is None


def test_branch_unknown_effect_does_not_weaken_process_threshold(tmp_path):
    p = make(tmp_path, "import sys\nif sys.argv[1] != 'ok':\n    import random\nprint(2)")
    assert p.choose(["ok"])[0] == "shared"
    assert p.choose(["other"])[0] == "process"
    assert p.choose([])[0] == "process"

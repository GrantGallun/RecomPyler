"""A temporary layout must never close discovery or authorize a trained pack."""
import ctypes
import marshal
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
import _recompyler_run as runner
from recompyler import _run_training as train

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows build lease")


def job(*bodies):
    observations = [(SimpleNamespace(co_code=bytes(size), co_flags=flags, co_names=("field",)), locations)
                    for size, locations, flags in bodies]
    return {"__main__": ("main", (), {1: (None, observations)}, {})}


def test_only_broad_hot_profiles_with_short_runtime():
    limit = train._MAX_CODE
    hot = (limit, ((1, None),), 0)
    loop = (limit, ((4, 10),), 0)
    assert not train._preview_runs(job(hot), .001, .25)
    assert not train._preview_runs(job(hot, (limit, (), 0)), .001, .25)
    assert not train._preview_runs(job(hot, loop), .25, .25)
    assert train._preview_runs(job(hot, loop), .125, .25) == 4
    assert train._preview_runs(job(hot, loop), 0, .25) == runner._TRAINING_LIMIT
    for flags in (0x20, 0x80, 0x200):
        assert not train._preview_runs(job(hot, loop, (30, ((1, None),), flags)), .01, .25)


def test_local_work_keeps_peers_eligible():
    def constant():
        return True

    def compute(x):
        return (x * 5 + 1) ^ x

    broad = job((train._MAX_CODE, ((1, None),), 0))
    rows = broad["__main__"][2][1][1]
    rows.append((constant.__code__, ((1, None),)))
    assert train._preview_runs(broad, .001, .25)
    rows.append((compute.__code__, ((1, None),)))
    assert not train._preview_runs(broad, .001, .25)


@pytest.fixture
def saved(tmp_path):
    root = tmp_path / "cache"
    script, dep = tmp_path / "main.py", tmp_path / "helper.py"
    script.write_text("pass")
    dep.write_text("pass")
    inputs = tuple((str(path), runner.file_stamp(path)) for path in (script, dep))
    site = ((str(script), "<module>", 1), (str(script), "step", 2))
    stamp = inputs[0][1]
    train._publish_untrained(root, stamp, "12", (site,), inputs,
                             monitor=False, preview=("key", 2))
    def get(key="key", record=None):
        return runner._take_preview(root, runner._read_manifest(root) if record is None else record,
                                    key, str(script), runner.file_stamp(script))
    return root, get


def test_consumption_is_bounded_and_leased(saved):
    root, get = saved
    initial = runner._read_manifest(root)
    assert runner._ready(root, initial[0]) is None
    assert get("changed") is None
    lease = runner._build_lease(root, create=True)
    with lease:
        assert get() is None
    assert runner._read_manifest(root) == initial
    assert get() == ((), str(root / "12"))
    assert get(record=initial) is None
    assert get() == ((), str(root / "12"))
    assert get() is None
    assert runner._read_manifest(root)[7] == ("key", 0)
    assert not list(root.glob("*.tmp"))


@pytest.mark.parametrize("target", ["main.py", "helper.py", "cache/12/layouts"])
def test_stale_inputs_require_fresh_discovery(saved, target):
    root, get = saved
    (root.parent / target).write_bytes(b"changed data")
    assert get() is None
    assert runner._read_manifest(root)[7][1] == 2


def test_preview_cannot_replace_a_new_generation(saved):
    root, get = saved
    initial = runner._read_manifest(root)
    train._publish_untrained(root, initial[0], "14", (), (), monitor=False)
    assert get(record=initial) is None
    assert runner._read_manifest(root)[1] == "14"


@pytest.mark.parametrize("field,value", [
    (2, ("__main__",)), (4, 100), (5, (b"x" * 32,)), (6, "monitor"),
    (6, "passthrough"), (7, ("key", True)), (7, ("key", 17)), (7, ("key", -1)),
    (7, 1), (7, ()), (7, ["key", 1]),
])
def test_preview_rejects_ineligible_records(saved, field, value):
    root, get = saved
    record = list(runner._read_manifest(root))
    record[field] = value
    (root / "ready").write_bytes(marshal.dumps(tuple(record)))
    assert get() is None


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                    reason="requires fork native frames")
@pytest.mark.parametrize("request_mode", ["arguments", "tune", "fresh-tune"])
def test_promotion_after_reusing_layout(tmp_path, monkeypatch, request_mode):
    from test_typed_run_cli import invoke, wait_for_publication
    for name in ("JIT", "DEPENDENCIES", "STENCIL_CACHE", "ARRAY_LOOPS"):
        monkeypatch.delenv("RECOMPYLER_" + name, raising=False)
    script = tmp_path / "walk.py"
    body = """\
import sys, os
assert "_RECOMPYLER_TUNE_TRIAL" not in os.environ
assert "_RECOMPYLER_TUNE_SETUP" not in os.environ
class Node:
    def __init__(self, link):
        self.link = link
        self.hidden = True
    def skip(self):
        return self.hidden

def first(row):
    while row is not None:
        if row.skip():
            row = row.link
        else:
            return row

tail = Node(None)
tail.hidden = False
head = Node(Node(Node(tail)))
assert head.skip()
for i in range(40):
    assert first(head) is tail
n = int(sys.argv[1])
answer = 0
"""
    for i in range(24):
        body += f"""
class Cell{i}:
    def __init__(self):
        self.x = {i}
    def step(self, y):
        if y % 3:
            self.x += y
        else:
            self.x -= y
        return self.x
cell = Cell{i}()
for j in range(n):
    answer += cell.step(j)
"""
    script.write_text(body + "print(answer)\n")
    def check(n):
        plain = invoke(tmp_path, script, str(n), plain=True)
        result = invoke(tmp_path, "--stats", script, str(n))
        assert plain.returncode == result.returncode == 0, result.stderr
        assert plain.stdout == result.stdout
        return result.stderr
    if request_mode != "fresh-tune":
        assert b"hits=40 " in check(400)
        assert b"layout_hits=40 " in check(400)
    if request_mode != "arguments":
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
                   PYTHON_JIT="0", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
        result = subprocess.run([sys.executable, "-m", "recompyler", "tune", str(script), "400"],
                                env=env, cwd=tmp_path, capture_output=True, timeout=45)
        assert result.returncode == 0, result.stderr
        assert b"No warm native entries" not in result.stdout
        ready, = (tmp_path / "cache").rglob("ready")
        assert "__main__" in marshal.loads(ready.read_bytes(), allow_code=False)[2]
        return
    before = wait_for_publication(tmp_path)
    assert b"mode=cold" in check(1200)
    wait_for_publication(tmp_path, before)
    assert b"mode=warm-cache" in check(1200)

"""Exercise independent applications on the same per-user compiler cache."""
import ctypes
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires the frame fork")

LIB = """
SCALE = 3
def scale(i): return SCALE * i

def weight(i, bias=2): return scale(i) + bias

def other(i): return (i * 5) % 17
"""

APP = """
from weights import weight, other

def total(n):
    acc = 0
    for i in range(n):
        acc += weight(i)
    return acc

def sum_other(n):
    acc = 0
    for i in range(n):
        acc += other(i)
    return acc

print(total(300), sum_other(300))
"""


def launch(root, name, source, *, repeat=1, command="session", enabled=True, cache=None):
    app = root / (name + ".py")
    app.write_text(source)
    env = dict(os.environ, PYTHON_JIT="0", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               RECOMPYLER_LIBRARY_CACHE=str(cache or root / "cache"),
               RECOMPYLER_STENCIL_CACHE=str(int(enabled)))
    env.pop("RECOMPYLER_JIT", None)
    env.pop("PYTHONPYCACHEPREFIX", None)
    opts = ["--native", "--repeat", str(repeat)] if command == "session" else []
    result = subprocess.run([sys.executable, "-m", "recompyler", command, "--stats", *opts, app],
                            cwd=root, env=env, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    reference = subprocess.check_output([sys.executable, app], cwd=root, env=env, timeout=15)
    assert result.stdout == reference * repeat
    return [dict(re.findall(r"(\w+)=(\d+)", line)) for line in result.stderr.decode().splitlines()
            if " job=" in line] if command == "session" else result.stderr


def test_protected_reads_bound_oversized_files(tmp_path):
    from recompyler._stencil_cache import _read_blob

    path = tmp_path / "record"
    for size in (0, 1, 32767, 32768, 32769, 524289, 1048576):
        payload = (bytes(range(256)) * (size // 256 + 1))[:size]
        path.write_bytes(payload)
        assert _read_blob(path) == payload
    path.write_bytes(payload + b"x")
    with pytest.raises(ValueError):
        _read_blob(path)


def test_rebuild_only_changed_dependencies(tmp_path):
    lib = tmp_path / "weights.py"
    lib.write_text(LIB)
    first, second = launch(tmp_path, "a", APP, repeat=2)
    assert first["cache_saved"] == "2" and second["cache_reused"] == "2"
    moved = "\n\n" + APP.replace("def total", "# moved\ndef total")
    lib.write_text("# new header\n" + LIB + "\nunused = 12\n")
    warm, = launch(tmp_path, "b", moved)
    assert warm["cache_reused"] == "2" and warm["cache_hits"] == "2"
    for changed in (LIB.replace("SCALE = 3", "SCALE = 5"),
                    LIB.replace("bias=2", "bias=6"),
                    LIB.replace("SCALE * i", "SCALE + i")):
        lib.write_text(changed)
        job, = launch(tmp_path, "b", moved)
        assert job["cache_saved"] == job["cache_reused"] == job["cache_hits"] == "1"
    lib.write_text(LIB)
    restored, = launch(tmp_path, "a", APP)
    assert restored["cache_reused"] == "2"  # Switching back can reuse both versions.
    changed, = launch(tmp_path, "b", APP.replace("acc += other(i)", "acc += other(i) * 2"))
    assert changed["cache_reused"] == changed["cache_saved"] == "1"


def test_renamed_stencil_roots_keep_live_dependencies(tmp_path):
    lib = tmp_path / "weights.py"
    lib.write_text(LIB)
    cold, = launch(tmp_path, "producer", APP)
    assert cold["cache_saved"] == "2"
    renamed = APP.replace("total", "score").replace("sum_other", "secondary")
    warm, = launch(tmp_path, "different_app", renamed)
    assert warm["cache_reused"] == warm["cache_hits"] == "2"
    lib.write_text(LIB.replace("SCALE = 3", "SCALE = 19"))
    edited, = launch(tmp_path, "edited", renamed)
    assert edited["cache_reused"] == edited["cache_saved"] == "1"


def test_library_entry_and_layouts_across_programs(tmp_path):
    weights = tmp_path / "weights.py"
    weights.write_text("def weight(x): return x * 3 + 5")
    (tmp_path / "reduce_lib.py").write_text("""
from weights import weight
def combine(items):
    return sum(weight(x) for x in items)
""")
    source = """
import reduce_lib as pkg
print(pkg.combine(list(range(300))), pkg.combine([1.5, 3.5]))
"""
    cold, = launch(tmp_path, "producer", source)
    assert cold["cache_saved"] == "1"
    probe = source.replace("pkg", "library") + """
import sys
if 'recompyler' in sys.modules:
    assert 'recompyler._stencil_compile' not in sys.modules
"""
    warm, = launch(tmp_path, "consumer", probe)
    assert warm["library_direct_hits"] == warm["cache_hits"] == "2"
    assert warm["cache_reused"] == "1"
    weights.write_text(LIB)
    fallback, = launch(tmp_path, "consumer", source)
    assert fallback["cache_reused"] == "0"


def test_snapshot_precedes_mutation_and_unavailable_cache_is_harmless(tmp_path):
    (tmp_path / "weights.py").write_text(LIB)
    source = APP + """
import weights
weights.SCALE = 44
print(total(300))
"""
    launch(tmp_path, "a", source)
    job, = launch(tmp_path, "b", source)
    assert job["cache_hits"] == "2"
    bypass, = launch(tmp_path, "b", source, enabled=False)
    assert bypass["cache_reused"] == bypass["cache_saved"] == "0"
    blocked = tmp_path / "regular-file"
    blocked.write_text("unchanged")
    miss, = launch(tmp_path, "b", source, cache=blocked)
    assert miss["cache_saved"] == "0" and blocked.read_text() == "unchanged"
    files = list((tmp_path / "cache").rglob("*.rps"))
    assert len(files) == 2
    # A different but authentic group at this path must never supply code.
    different = APP.replace("weight(i)", "weight(i) + 8").replace("other(i)", "other(i) + 9")
    launch(tmp_path, "other", different, cache=tmp_path / "foreign")
    foreign = next((tmp_path / "foreign").rglob("*.rps"))
    os.replace(foreign, files[0])
    unchanged = files[1].stat().st_mtime_ns
    repaired, = launch(tmp_path, "c", source)
    assert repaired["cache_reused"] == repaired["cache_saved"] == "1"
    assert files[1].stat().st_mtime_ns == unchanged
    files[0].write_bytes(b"truncated")
    repaired, = launch(tmp_path, "c", source)
    assert repaired["cache_reused"] == repaired["cache_saved"] == "1"
    warm, = launch(tmp_path, "c", source)
    assert warm["cache_hits"] == "2"


def test_single_run_and_session_share_recipes(tmp_path):
    (tmp_path / "weights.py").write_text(LIB)
    launch(tmp_path, "first", APP)
    log = launch(tmp_path, "second", APP, command="run")
    assert b"stencil_reused=2" in log, log
    revised = APP.replace("weight(i)", "weight(i) + 7")
    launch(tmp_path, "third", revised, command="run")
    warm, = launch(tmp_path, "fourth", revised)
    assert warm["cache_reused"] == warm["cache_hits"] == "2"


def test_shared_identity_rejects_buffers_and_tracks_nested_code():
    from _recompyler_adapter import adapter

    class Constant:
        def __buffer__(self, flags):
            pytest.fail("fingerprinting should never invoke buffer hooks")

    def build(source, path):
        return compile(source, path, "exec").co_consts[0]

    # code.replace also changes private locals-plus metadata on the fork.
    source = "def body(items): return sum(x + 1 for x in items)"
    code = build(source, "a.py")
    digest = adapter.executable_digest(code)
    assert digest == adapter.executable_digest(build("\n\n" + source, "other.py"))
    assert digest != adapter.executable_digest(build(source.replace("+ 1", "+ 2"), "a.py"))
    renamed = build(source.replace("body", "renamed"), "b.py")
    assert adapter.executable_digest(renamed) != digest
    assert adapter.lowering_digest(code) == adapter.lowering_digest(renamed)
    for special in ("__init__", "sum"):
        # Special methods and root names used as operands remain distinct.
        assert adapter.lowering_digest(code) != adapter.lowering_digest(
            build(source.replace("body", special), "b.py"))
    assert adapter.lowering_digest(code) != adapter.lowering_digest(build(source.replace("+ 1", "+ 2"), "a.py"))
    with pytest.raises(ValueError):
        adapter.executable_digest(code.replace(co_consts=((Constant(),),)))
    with pytest.raises(ValueError):
        adapter.lowering_digest(code.replace(co_consts=((Constant(),),)))


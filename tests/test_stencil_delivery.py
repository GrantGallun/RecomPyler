"""Cross-process reuse must preserve ordinary Python execution and guards."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.bench_suite import WORKLOADS


ROOT = Path(__file__).resolve().parents[1]
fork = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                          reason="requires the patched interpreter")


def run(tmp_path, source, *args, enabled=True):
    path = tmp_path / "job.py"
    if not path.exists() or path.read_text() != source:
        path.write_text(source)
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHON_JIT="0",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "packs"),
               RECOMPYLER_STENCIL_CACHE=str(int(enabled)))
    env.pop("RECOMPYLER_JIT", None)
    expected = subprocess.check_output([sys.executable, str(path), *args], env=env, timeout=15)
    result = subprocess.run([sys.executable, "-m", "recompyler", "run", "--stats", str(path), *args],
                            env=env, cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected
    return result.stderr


@fork
@pytest.mark.parametrize("name", ["08_word_score", "11_dict_int_dp"])
def test_restore_and_repair(tmp_path, name):
    source = WORKLOADS[name] + "\nprint(run())\n"
    assert b"stencil_reused=" not in run(tmp_path, source)
    (path,) = (tmp_path / "packs").glob("run/*/stencils/*")
    assert b"stencil_reused=1" in run(tmp_path, source)
    assert b"stencil_reused=" not in run(tmp_path, source, enabled=False)
    blob = path.read_bytes()
    path.write_bytes(blob[:len(blob) // 2])
    assert b"stencil_reused=" not in run(tmp_path, source)
    assert b"stencil_reused=1" in run(tmp_path, source)
    edited = source.replace("total = 0", "total = 7")
    assert source != edited
    assert b"stencil_reused=" not in run(tmp_path, edited)
    assert b"stencil_reused=1" in run(tmp_path, edited)


@fork
def test_restored_function_still_checks_range(tmp_path):
    source = WORKLOADS["11_dict_int_dp"] + """
import sys
if len(sys.argv) > 1:
    range = lambda *args: ()
print(run())
"""
    run(tmp_path, source)
    assert b"stencil_reused=1" in run(tmp_path, source)
    run(tmp_path, source, "shadow")


def test_ineligible_operands():
    from _recompyler_run import _portable_stencil

    extra = [(), (), 0, (), bytearray([1, 1]), (), (), ()]
    def eligible(flags=0):
        return _portable_stencil(((), 1, (), flags, 0, tuple(extra)))

    assert eligible(9)
    assert not eligible(2)
    for i in [0, 1, 2, 5, 6]:
        extra[i], old = (object(),), extra[i]
        assert not eligible()
        extra[i] = old
    extra[4][1] = 0
    assert not eligible()


RECORDS = """
import sys

class Sample:
    def __init__(self, x, scale=2):
        self.x = x * scale

    def square(self):
        return self.x * self.x

def reduce_rows(rows):
    result = 0
    for row in rows:
        result += row.square()
    return result

def run(n):
    rows = [Sample(i) for i in range(n)]
    return reduce_rows(rows)
"""


@fork
def test_record_reuse_and_live_guards(tmp_path):
    source = RECORDS + """
print(run(100))
if 'warm' in sys.argv:
    assert 'recompyler._stencil_compile' not in sys.modules
Sample.__init__.__defaults__ = (3,)
print(run(100))
"""
    # Default mutation after the first hit must neither contaminate the
    # published dependencies nor slip past the restored entry's guards.
    run(tmp_path, source)
    stats = run(tmp_path, source, "warm")
    assert b"stencil_reused=1" in stats and b" hits=1 " in stats
    assert b"stencil_reused=" not in run(tmp_path, source, enabled=False)


@fork
@pytest.mark.parametrize("change", [
    "Sample.__init__.__defaults__ = (5,)",
    "Sample.__init__ = lambda self, x: setattr(self, 'x', x + 1)",
    "Sample.square = lambda self: self.x + 1",
    "reduce_rows = lambda rows: 321",
    "Sample.x = property(lambda self: 7, lambda self, x: None)",
    "Sample.__getattribute__ = lambda self, k: 11 if k == 'x' else object.__getattribute__(self, k)",
])
def test_record_recipe_rejects_rebinding(tmp_path, change):
    source = RECORDS + "\nif 'change' in sys.argv:\n    " + change + "\nprint(run(100))\n"
    run(tmp_path, source)
    assert b"stencil_reused=1" in run(tmp_path, source)
    assert b"stencil_reused=" not in run(tmp_path, source, "change")


@fork
def test_edited_method_invalidates_unchanged_caller(tmp_path):
    source = RECORDS + "\nprint(run(100))\n"
    edited = source.replace("return self.x * self.x", "return self.x + self.x")
    run(tmp_path, source)
    assert b"stencil_reused=1" in run(tmp_path, source)
    assert b"stencil_reused=" not in run(tmp_path, edited)
    assert b"stencil_reused=1" in run(tmp_path, edited)


@fork
def test_packed_recipe_rechecks_math_and_preserves_formatting(tmp_path):
    source = WORKLOADS["10_ray_oop"] + """
import sys
if 'change' in sys.argv:
    sqrt = lambda x: 1.0
print(run())
if 'warm' in sys.argv:
    assert 'recompyler._stencil_compile' not in sys.modules
"""
    run(tmp_path, source)
    stats = run(tmp_path, source, "warm")
    assert b"stencil_reused=1" in stats and b" hits=1 " in stats
    assert b"stencil_reused=" not in run(tmp_path, source, "change")

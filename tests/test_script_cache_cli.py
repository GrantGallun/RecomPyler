"""A shared large-script cache must preserve CPython's process entry semantics."""
import os

import pytest

from test_typed_run_cli import invoke, pytestmark


DEFINITIONS = "".join(f"def step_{i}(value): return value + {i}\n" for i in range(650))
SOURCE = '''"""A real script with Unicode data \u03bb."""
import __main__, atexit, sys
assert __main__.__dict__ is globals()
assert __builtins__ is sys.modules['builtins']
assert __package__ is __spec__ is __cached__ is None
print(sorted(globals()), __name__, __doc__, __file__)
print(type(__loader__).__name__, __loader__.name, __loader__.path)
print(sys.path[0], sys.argv, sys.orig_argv)
atexit.register(lambda: print(__main__ is sys.modules['__main__'],
                              '__file__' in globals(), '__cached__' in globals()))
''' + DEFINITIONS + '''
def outer():
    def fail():
        return step_649(8) // 0
    return fail

print(step_649(8), step_649.__code__.co_filename, outer().__code__.co_filename)
if sys.argv[1] == "trace":
    outer()()
if sys.argv[1] == "status":
    raise SystemExit(7)
if sys.argv[1] == "message":
    raise SystemExit("script exit")
'''


@pytest.fixture(autouse=True)
def cache_environment(monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    monkeypatch.setenv("RECOMPYLER_STENCIL_CACHE", "1")
    monkeypatch.delenv("RECOMPYLER_STATS", raising=False)
    monkeypatch.delenv("RECOMPYLER_ENTRY_STATS", raising=False)


def records(directory):
    return {path: (path.stat().st_ino, path.stat().st_mtime_ns)
            for path in (directory / "cache" / "script-code-v1").glob("*.rbc")}


def compare(directory, name, action, *, flags=(), status=0):
    args = (name, action, "--", "a b", "\u03bb")
    plain = invoke(directory, *args, plain=True, flags=flags)
    assert plain.returncode == status, plain.stderr
    actual = invoke(directory, *args, flags=flags)
    assert (actual.returncode, actual.stdout, actual.stderr) == (
        plain.returncode, plain.stdout, plain.stderr)
    return actual.stdout


def test_shared_script_preserves_main_loader_and_traceback(tmp_path):
    initial = tmp_path / "first path.py"
    moved = tmp_path / "second \u0394.py"
    initial.write_text(SOURCE, encoding="utf-8")
    compare(tmp_path, initial.name, "run")
    original = records(tmp_path)
    assert len(original) == 1
    compare(tmp_path, initial.name, "run")
    initial.rename(moved)
    hit = invoke(tmp_path, "--stats", moved.name, "run")
    assert hit.returncode == 0, hit.stderr
    assert b"script_cache=hit" in hit.stderr
    for action, status in (("run", 0), ("status", 7), ("message", 1), ("trace", 1)):
        compare(tmp_path, moved.name, action, status=status)
    assert records(tmp_path) == original


def test_skip_first_line_bypasses_cached_script(tmp_path):
    script = tmp_path / "skip.py"
    script.write_text("print('first line')\n" + DEFINITIONS + "print(step_649(8))\n")
    assert b"first line" in compare(tmp_path, script.name, "run")
    original = records(tmp_path)
    assert len(original) == 1
    assert b"first line" not in compare(tmp_path, script.name, "run", flags=("-x",))
    script.write_text("this is invalid Python\n" + DEFINITIONS + "print(step_649(8))\n")
    compare(tmp_path, script.name, "run", flags=("-x",))
    assert records(tmp_path) == original


def test_same_stamp_script_edit_and_bad_record_recover(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(DEFINITIONS + "print(step_649(1))\n")
    stamp = script.stat()
    assert compare(tmp_path, script.name, "run").strip() == b"650"
    record, = records(tmp_path)
    record.write_bytes(b"truncated")
    assert compare(tmp_path, script.name, "run").strip() == b"650"
    assert record.read_bytes() != b"truncated"
    script.write_text(DEFINITIONS + "print(step_649(2))\n")
    os.utime(script, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert script.stat().st_size == stamp.st_size
    assert compare(tmp_path, script.name, "run").strip() == b"651"
    assert compare(tmp_path, script.name, "run").strip() == b"651"


def test_compile_time_warnings_are_replayed_by_python(tmp_path):
    script = tmp_path / "warning.py"
    script.write_text(DEFINITIONS + "value = step_649(2)\nprint(value is 1)\n")
    for _ in range(2):
        compare(tmp_path, script.name, "warn", flags=("-Walways",))
    compare(tmp_path, script.name, "error", flags=("-Werror",), status=1)
    assert not records(tmp_path)


def test_explicit_source_encoding_uses_original_decoder(tmp_path):
    script = tmp_path / "encoded.py"
    source = "#!/usr/bin/env python\n# coding: latin-1\n" + DEFINITIONS + "print('caf\u00e9')\n"
    script.write_bytes(source.encode("latin-1"))
    for _ in range(2):
        assert compare(tmp_path, script.name, "codec").strip() == "caf\u00e9".encode()
    assert not records(tmp_path)


def test_optimization_and_debug_ranges_partition_script_cache(tmp_path):
    script = tmp_path / "flags.py"
    script.write_text(
        "'module doc'\n" + DEFINITIONS +
        "print(__debug__, __doc__, list(step_649.__code__.co_positions()))\n"
    )
    configurations = [(), ("-O",), ("-OO",), ("-X", "no_debug_ranges")]
    for count, flags in enumerate(configurations, 1):
        compare(tmp_path, script.name, "flags", flags=flags)
        assert len(records(tmp_path)) == count
    original = records(tmp_path)
    for flags in reversed(configurations):
        compare(tmp_path, script.name, "flags", flags=flags)
    assert records(tmp_path) == original

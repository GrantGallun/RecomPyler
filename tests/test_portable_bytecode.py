"""The portable runtime can import bundled sources without writing a cache."""
import importlib.util
import marshal
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.build_release import _compile_runtime


def test_checked_bytecode_survives_relocation_and_revalidates_edits(tmp_path):
    lib = tmp_path / "Lib"
    package = lib / "example"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    source = package / "nested.py"
    source.write_text("def value(): return 17\n")
    _compile_runtime(sys.executable, lib)
    for path in package.glob("*.py"):
        data = Path(importlib.util.cache_from_source(str(path), optimization="")).read_bytes()
        assert data[:4] == importlib.util.MAGIC_NUMBER
        assert int.from_bytes(data[4:8], "little") == 3
        assert data[8:16] == importlib.util.source_hash(path.read_bytes())
        assert Path(marshal.loads(data[16:]).co_filename) == path.relative_to(lib)

    moved = lib.rename(tmp_path / "moved library")
    source = moved / "example" / "nested.py"
    stamp = source.stat()
    check = """
import sys
sys.path.insert(0, sys.argv[1])
from example.nested import value
assert value.__code__.co_filename == sys.argv[2]
print(value())
"""

    def imported_value():
        return subprocess.check_output(
            [sys.executable, "-I", "-B", "-c", check, moved, source], text=True
        ).strip()

    assert imported_value() == "17"
    source.write_text("def value(): return 29\n")
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert imported_value() == "29"


@pytest.mark.skipif(not os.getenv("RECOMPYLER_TEST_LAUNCHER"), reason="needs portable release")
def test_portable_stdlib_has_checked_bytecode():
    launcher = Path(os.environ["RECOMPYLER_TEST_LAUNCHER"]).resolve()
    check = """
from importlib.util import MAGIC_NUMBER, cache_from_source, source_hash
from pathlib import Path
import sys
lib = Path(sys._stdlib_dir)
for path in lib.rglob("*.py"):
    if path.relative_to(lib).parts[0] == "site-packages":
        continue
    with open(cache_from_source(str(path)), "rb") as cache:
        header = cache.read(16)
    assert header == MAGIC_NUMBER + (3).to_bytes(4, "little") + source_hash(path.read_bytes()), path
"""
    subprocess.run([launcher.parent / "runtime" / "python.exe", "-I", "-B", "-c", check],
                   check=True, timeout=30)

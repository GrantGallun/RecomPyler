"""A source release must build the same native runtime as its checkout."""
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile


ROOT = Path(__file__).resolve().parents[1]


def test_sdist_contains_all_native_build_inputs(tmp_path):
    # Build from a fresh source tree so a cached egg-info manifest cannot help.
    for name in ("setup.py", "pyproject.toml", "README.md", "MANIFEST.in"):
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, tmp_path / name)
    package = Path("src/recompyler")
    shutil.copytree(ROOT / package, tmp_path / package, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyd", "*.so", "*.obj", "*.exp", "*.lib"))
    subprocess.run([sys.executable, "setup.py", "sdist"], cwd=tmp_path,
                   check=True, capture_output=True, text=True, timeout=90)
    archive, = (tmp_path / "dist").glob("*.tar.gz")
    with tarfile.open(archive) as release:
        members = {name.partition("/")[2] for name in release.getnames()}
    required = {p.relative_to(tmp_path).as_posix() for p in (tmp_path / package).rglob("*")
                if p.suffix in (".c", ".h")}
    assert not required - members, sorted(required - members)

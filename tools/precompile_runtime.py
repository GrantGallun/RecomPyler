"""Refresh this interpreter's checked-hash bytecode without importing recompyler."""

import argparse
import compileall
import sys
from pathlib import Path
from py_compile import PycInvalidationMode


ROOT = Path(__file__).resolve().parents[1]


def precompile_runtime(source_root=ROOT / "src"):
    """Compile only recompyler, including all standard optimization modes."""
    package = Path(source_root).resolve() / "recompyler"
    if not package.is_dir():
        raise FileNotFoundError(f"runtime package not found: {package}")
    prefix = sys.pycache_prefix
    try:
        sys.pycache_prefix = None
        return compileall.compile_dir(
            str(package), quiet=1, force=True, optimize=[0, 1, 2],
            invalidation_mode=PycInvalidationMode.CHECKED_HASH,
            limit_sl_dest=str(package),
        )
    finally:
        sys.pycache_prefix = prefix


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=ROOT / "src",
                        help="directory containing the recompyler package (default: checkout src)")
    args = parser.parse_args(argv)
    return 0 if precompile_runtime(args.source_root) else 1


if __name__ == "__main__":
    raise SystemExit(main())

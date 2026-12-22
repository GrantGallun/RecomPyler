"""Compare first and repeat runs in freshly extracted, writable Windows bundles."""
import argparse
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from bench_chains import driver, launch, wait_for_worker


def compare(archives, pairs, bundled):
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0", RECOMPYLER_ARRAY_LOOPS="1")
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE", "PYTHONDONTWRITEBYTECODE",
                "PYTHONPYCACHEPREFIX", "RECOMPYLER_ARRAY_SIMD", "RECOMPYLER_IMPORT_PACK"):
        env.pop(key, None)
    with TemporaryDirectory(prefix="rp writable ") as tmp:
        script = Path(tmp) / "logistic.py"
        script.write_text(driver("logistic"), encoding="utf-8")
        _, expected, _ = launch([sys.executable], script, env)
        if bundled:
            env["PYTHONNOUSERSITE"] = "1"
        results = [[[], []], [[], []]]
        for pair in range(pairs):
            for side in (pair % 2, 1 - pair % 2):
                with TemporaryDirectory(dir=tmp) as dest:
                    with ZipFile(archives[side]) as archive:
                        archive.extractall(dest)
                    launcher, = Path(dest).glob("*/recompyler.exe")
                    cache = Path(dest) / "cache"
                    settings = dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache))
                    for repeat in range(2):
                        ms, _, stderr = launch([str(launcher), "run", "--stats"], script, settings, expected)
                        wait_for_worker(cache)
                        if "backend=avx2" not in stderr:
                            raise RuntimeError(stderr)
                        if side and ("numpy_imports=" not in stderr or "numpy_imports=0" in stderr):
                            raise RuntimeError(stderr)
                        results[repeat][side].append(ms)
                    print(pair + 1, "new" if side else "old",
                          *(round(r[side][-1], 2) for r in results), flush=True)
        for name, (old, new) in zip(("first", "repeat"), results):
            wins = sum(a > b for a, b in zip(old, new))
            print(f"{name}: {median(old):.2f} vs {median(new):.2f} ms "
                  f"({median(old)/median(new):.2f}x, {wins}/{pairs} wins)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--bundled", action="store_true", help="disable user site in both portable runtimes")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("use a positive pair count")
    compare([args.previous, args.candidate], args.pairs, args.bundled)

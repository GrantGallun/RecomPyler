"""Compare complete batches, including interpreter startup and all output."""
import argparse
import os
from pathlib import Path
from statistics import geometric_mean, median
import sys
from tempfile import TemporaryDirectory

from bench_chains import CASES, WIDE_NATIVE, driver, launch, wait_for_worker


def check(stderr, name, count):
    backend = "avx2" if name in WIDE_NATIVE else "numpy"
    expected = 0 if name == "small" else count
    if stderr.count("numpy_loop=") != expected or stderr.count("backend=" + backend) != expected:
        raise RuntimeError(stderr)


def compare(root, name, args):
    script = root / f"{name}.py"
    script.write_text(driver(name), encoding="utf-8")
    env = dict(os.environ, PYTHON_JIT="0", PYTHONHASHSEED="0", RECOMPYLER_ARRAY_LOOPS="1")
    for key in ("PYTHONPATH", "PYTHONOPTIMIZE", "RECOMPYLER_ARRAY_SIMD", "RECOMPYLER_IMPORT_PACK"):
        env.pop(key, None)
    _, reference, _ = launch([sys.executable], script, env)
    expected = reference * args.jobs
    before, after, warm = [], [], []
    for pair in range(args.pairs):
        for side in (pair % 2, 1 - pair % 2):
            cache = root / f"{name}-{pair}-{side}"
            settings = dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache))
            if side == 0:
                total = 0
                for _ in range(args.jobs):
                    wall, _, log = launch([str(args.previous), "run", "--stats"], script, settings, reference)
                    total += wall
                    check(log, name, 1)
                    wait_for_worker(cache)
                before.append(total)
            else:
                cmd = [str(args.launcher), "session", "--arrays", "--stats", "--repeat", str(args.jobs)]
                wall, result, log = launch(cmd, script, settings, expected)
                del result
                check(log, name, args.jobs)
                timings = [float(line.split("wall_ms=")[1]) for line in log.splitlines()
                           if line.startswith("[recompyler] job=")]
                if len(timings) != args.jobs:
                    raise RuntimeError(log)
                warm.extend(timings[1:])
                after.append(wall)
    old, new = median(before), median(after)
    wins = sum(b < a for a, b in zip(before, after))
    print(f"{name:12} {old:9.2f} {new:9.2f} {old/new:6.2f} {median(warm):9.3f} {wins}/{args.pairs}",
          flush=True)
    return old / new, wins


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    args = parser.parse_args()
    if args.jobs < 2 or args.pairs < 1 or len(set(args.cases)) != len(args.cases):
        parser.error("use at least two jobs, a positive pair count and distinct cases")
    print("case          separate   session  ratio   warm_ms wins")
    with TemporaryDirectory(prefix="rp-session-") as folder:
        ratios, wins = zip(*(compare(Path(folder), name, args) for name in args.cases))
    print(f"Geometric mean {geometric_mean(ratios):.3f}x, wins {sum(wins)}/{len(wins)*args.pairs}")

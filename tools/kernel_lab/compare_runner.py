"""Measure unchanged large package drivers with two releases and stock Python."""
import argparse
import itertools
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory

from bench import launch, original, wait_for_worker


def compare(root, args, name):
    script = root / (name + "_driver.py")
    script.write_text(original(name, True), encoding="utf-8")
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    env.pop("PYTHONPATH", None)
    env.pop("RECOMPYLER_ARRAY_LOOPS", None)
    stock = [sys.executable]
    _, expected, _ = launch(stock, script, env)
    commands = [stock, [str(args.previous), "run"], [str(args.launcher), "run"]]
    times = [[], [], []]
    for i, order in enumerate(itertools.permutations(range(3))):
        for side in order:
            cache = root / f"{name}-{i}-{side}"
            settings = dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache))
            if side == 2 and name == "numpy":
                settings["RECOMPYLER_ARRAY_LOOPS"] = "1"
            ms, _, _ = launch(commands[side], script, settings, expected)
            times[side].append(ms)
            wait_for_worker(cache)
    py, old, new = map(median, times)
    wins = sum(a > b for a, b in zip(times[1], times[2]))
    print(f"{name:10} {py:8.2f} {old:8.2f} {new:8.2f} {old/new:6.2f} {py/new:6.2f} {wins}/6",
          flush=True)
    cache = root / (name + "-stats")
    env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
    if name == "numpy":
        env["RECOMPYLER_ARRAY_LOOPS"] = "1"
    for _ in range(2):
        _, _, stats = launch([*commands[2], "--stats"], script, env, expected)
        wait_for_worker(cache)
        print(stats.strip(), flush=True)
        if name == "numpy" and "numpy_loop=" not in stats:
            raise RuntimeError("expected a guarded NumPy entry")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", default=["numpy", "networkx", "yaml"],
                        choices=["numpy", "networkx", "yaml"])
    args = parser.parse_args()
    print("case          stock previous      new vs_old  vs_py wins")
    with TemporaryDirectory(prefix="rp-comparison-") as tmp:
        for case in args.cases:
            compare(Path(tmp), args, case)

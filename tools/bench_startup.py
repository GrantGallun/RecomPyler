"""Compare two portable launchers on first-run latency and cache publication.

Run with stock CPython. The default four programs were slower than stock
on a cold launch in the December 13 review. Pass --workloads to change them.
"""
import argparse
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

from bench_suite import WORKLOADS, wait_ready


def launch(command, env, expected, mode):
    start = time.perf_counter()
    result = subprocess.run(command, env=env, capture_output=True, text=True, check=True, timeout=90)
    elapsed = time.perf_counter() - start
    if result.stdout != expected:
        raise AssertionError(f"Output mismatch for {command!r}")
    if not any(line.startswith(f"[recompyler] mode={mode} ") for line in result.stderr.splitlines()):
        raise RuntimeError(f"Expected {mode} for {command!r}, got {result.stderr!r}")
    return elapsed


def compare(work, name, launchers, pairs, first):
    (work / f"w_{name}.py").write_text(WORKLOADS[name], encoding="utf-8")
    script = work / f"run_{name}.py"
    script.write_text(f"import w_{name} as m\nprint(m.run())\n", encoding="utf-8")
    env = dict(os.environ, PYTHON_JIT="0", PYTHONHASHSEED="0", PYTHONNOUSERSITE="1")
    env.pop("PYTHONPATH", None)
    expected = subprocess.run([sys.executable, script], env=env, capture_output=True,
                              text=True, check=True, timeout=90).stdout
    cold, ready = ([], []), ([], [])
    for pair in range(pairs):
        side = (first + pair) % 2
        for index in (side, 1 - side):
            cache = work / f"{name}-{pair}-{index}"
            env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
            command = [launchers[index], "run", "--stats", script]
            start = time.perf_counter()
            cold[index].append(1000 * launch(command, env, expected, "cold"))
            wait_ready(cache, timeout=45)
            ready[index].append(time.perf_counter() - start)
            # Verify the published generation actually loads before the next trial.
            launch(command, env, expected, "warm-cache")
    wins = sum(new < old for old, new in zip(*cold))
    print(f"{name:18} {median(cold[0]):7.2f} {median(cold[1]):7.2f}   "
          f"{median(ready[0]):7.2f} {median(ready[1]):7.2f}   {wins}/{pairs}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--workloads", choices=sorted(WORKLOADS), nargs="+",
                        default=["10_ray_oop", "05_dijkstra", "08_word_score", "11_dict_int_dp"])
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    launchers = [args.previous.resolve(strict=True), args.candidate.resolve(strict=True)]
    print("Workload           Cold ms old/new    Ready s old/new    Cold wins")
    with tempfile.TemporaryDirectory(prefix="recompyler-startup-") as tmp:
        for index, name in enumerate(dict.fromkeys(args.workloads)):
            compare(Path(tmp), name, launchers, args.pairs, index)


if __name__ == "__main__":
    main()

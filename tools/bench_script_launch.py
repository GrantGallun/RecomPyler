"""Compare portable launchers on deterministic, repeatable Python scripts.

Each pair uses empty compiler caches, then immediately runs the same scripts
again and times subsequent launches. This includes process creation and exit.
Use only trusted scripts that are safe to execute repeatedly in their own
directory. Each script runs once in the reference interpreter as well.
"""
import argparse
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time


def launch(command, cwd, env):
    start = time.perf_counter_ns()
    run = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=90)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    if run.returncode:
        raise RuntimeError(f"{command!r} failed with {run.returncode}, stderr {run.stderr[-500:]!r}")
    return elapsed, run.stdout


def wait_for_workers(root):
    # A detached compilation may outlive all timed runs. The lease file
    # persists, but Windows denies a read of its first byte while locked.
    deadline = time.monotonic() + 90
    for lease in root.glob("*/run/*/building.lease"):
        while True:
            try:
                with lease.open("rb", buffering=0) as stream:
                    stream.read(1)
                break
            except FileNotFoundError:
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.05)


def compare(script, reference, launchers, pairs, repeats, root):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RECOMPYLER_", "_RECOMPYLER_", "PYTHON"))}
    env.update(PYTHON_JIT="0", PYTHONDONTWRITEBYTECODE="1",
               PYTHONHASHSEED="0", PYTHONNOUSERSITE="1")
    _, expected = launch([reference, script], script.parent, env)
    samples = {k: ([], []) for k in ("empty", "second", "later")}
    for pair in range(pairs):
        pair_root = root / str(pair)
        caches = [dict(env, RECOMPYLER_LIBRARY_CACHE=str(pair_root / str(i)))
                  for i in range(2)]
        for turn, label in enumerate(["empty", "second"] + ["later"] * repeats):
            first = (pair + turn) % 2
            for i in (first, 1 - first):
                elapsed, stdout = launch([launchers[i], "run", script], script.parent, caches[i])
                if stdout != expected:
                    raise AssertionError(f"Output mismatch for {launchers[i]} running {script}")
                samples[label][i].append(elapsed)
        wait_for_workers(pair_root)
    for label, (previous, candidate) in samples.items():
        wins = sum(b < a for a, b in zip(previous, candidate))
        print(f"{script.name:24} {label:8} {median(previous):8.3f} {median(candidate):8.3f}"
              f" {wins}/{len(previous)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("scripts", nargs="+", type=Path)
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if min(args.pairs, args.repeats) < 1:
        parser.error("--pairs and --repeats must be positive")
    launchers = [p.resolve(strict=True) for p in (args.previous, args.candidate)]
    reference = (launchers[0].parent / "runtime" / "python.exe").resolve(strict=True)
    print("Script                   Cache      Old ms   New ms New wins")
    with tempfile.TemporaryDirectory(prefix="recompyler-launch-") as folder:
        for index, path in enumerate(args.scripts):
            compare(path.resolve(strict=True), reference, launchers, args.pairs,
                    args.repeats, Path(folder) / str(index))


if __name__ == "__main__":
    main()

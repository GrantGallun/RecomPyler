"""Compare a private native worker with fresh launches, using trusted scripts.

Run with the portable runtime's python.exe -I. Supply one --case per
application, followed by its arguments. Scripts must be safe to repeat,
deterministic and independent of Python startup hooks. Report elapsed
milliseconds, including IPC, stdout and exit checks. Empty-cache planning
and first binding are outside steady-state timing.
"""
import argparse
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
from time import perf_counter_ns

from recompyler.engine import NativeEngine


def compare(launcher, cases, repeats, cache):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHON_JIT="0", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONHASHSEED="0", RECOMPYLER_LIBRARY_CACHE=cache)
    python = launcher.parent / "runtime" / "python.exe"

    def process(command, path, args):
        return subprocess.run([*command, path, *args], env=env, cwd=path.parent,
                              capture_output=True, check=True, timeout=60)

    def check(result, expected):
        if result.returncode or (result.stdout, result.stderr) != (expected.stdout, expected.stderr):
            raise ValueError(f"output mismatch for {expected.args!r}, stderr {result.stderr[-250:]!r}")

    jobs = []
    with NativeEngine(launcher, env=env) as engine:
        for item in cases:
            path, args = Path(item[0]).resolve(strict=True), item[1:]
            expected = process([python], path, args)
            for _ in range(3):
                r = engine.run(path, args, cwd=path.parent, timeout=60)
                check(r, expected)
            if r.route == "reused":
                command = [launcher, "run", "--native"]
                verified = process([*command, "--stats"], path, args)
                if b"mode=native-run " not in verified.stderr or verified.stdout != expected.stdout:
                    raise ValueError(f"no one-shot native hit for {path}")
            elif r.route == "child":
                command = [python]
            else:
                raise ValueError(f"unexpected steady state {r.route} for {path}")
            jobs.append((path, args, expected, command, r.route, ([], [])))

        for j in range(repeats):
            for i, (path, args, expected, command, route, samples) in enumerate(jobs):
                first = (i + j) % 2
                for side in (first, 1 - first):
                    start = perf_counter_ns()
                    if side:
                        result = engine.run(path, args, cwd=path.parent)
                    else:
                        result = process(command, path, args)
                    elapsed = (perf_counter_ns() - start) / 1e6
                    check(result, expected)
                    if side and result.route != route:
                        raise ValueError(f"route changed for {path} to {result.route}")
                    samples[side].append(elapsed)
    print("Case | Fresh mode | Fresh ms | Worker route | Worker ms | Worker wins")
    for path, args, _, command, route, (fresh, resident) in jobs:
        wins = sum(b < a for a, b in zip(fresh, resident))
        print(path.name, *args, "|", "python" if command == [python] else "native", "|",
              f"{median(fresh):.4f} | {route} | {median(resident):.4f} | {wins}/{repeats}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("launcher", type=Path)
    parser.add_argument("--case", nargs="+", required=True, action="append")
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= len(args.case) <= 16 or args.repeats < 1:
        parser.error("use 1 through 16 cases and positive repeats")
    with tempfile.TemporaryDirectory(prefix="rp-engine-") as cache:
        compare(args.launcher.resolve(strict=True), args.case, args.repeats, cache)


if __name__ == "__main__":
    main()

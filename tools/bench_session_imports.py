"""Compare automatic sessions on trusted, deterministic scripts.

Uses each script's own directory, so use disposable inputs safe to execute
repeatedly. Bytecode writes are disabled unless --write-bytecode is given.
One untimed stats run verifies routing and reports actual work. The measured
pairs include process startup, output, job cleanup and shutdown.
"""
import argparse
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile

from bench_script_launch import launch, wait_for_workers


def inspect_jobs(command, script, env, expected, jobs):
    check = subprocess.run([*command, "--stats", script], cwd=script.parent, env=env,
                           capture_output=True, timeout=90, check=True)
    lines = [line for line in check.stderr.splitlines() if line.startswith(b"[recompyler] job=")]
    if len(lines) != jobs or check.stdout != expected:
        raise AssertionError(f"Unexpected output or job count for {script}")

    def total(key):
        return sum(int(match[1]) for line in lines
                   if (match := re.search(rb"\b" + key + rb"=(\d+)", line)))

    return (sum(b"state=local " in line for line in lines),
            sum(b"state=process " in line for line in lines),
            total(b"import_compiles"), total(b"import_code_hits"), total(b"native_hits"))


def compare(script, launchers, jobs, pairs, root, write_bytecode):
    base = {k: v for k, v in os.environ.items()
            if not k.startswith(("RECOMPYLER_", "_RECOMPYLER_", "PYTHON"))}
    base.update(PYTHON_JIT="0", PYTHONHASHSEED="0", PYTHONNOUSERSITE="1")
    if not write_bytecode:
        base["PYTHONDONTWRITEBYTECODE"] = "1"
    reference = launchers[0].parent / "runtime" / "python.exe"
    _, output = launch([reference, "-B", script], script.parent, base)
    expected = output * jobs
    commands = [[exe, "session", "--state", "auto", "--repeat", str(jobs)] for exe in launchers]
    env = [dict(base, RECOMPYLER_LIBRARY_CACHE=str(root / str(i))) for i in range(2)]
    checks = [inspect_jobs(commands[i], script, env[i], expected, jobs) for i in range(2)]
    if checks[0][:2] != checks[1][:2]:
        raise AssertionError(f"Different isolation routes for {script}: {checks}")
    wait_for_workers(root)
    old, new = samples = ([], [])
    for pair in range(pairs):
        for i in (pair % 2, 1 - pair % 2):
            elapsed, actual = launch([*commands[i], script], script.parent, env[i])
            if actual != expected:
                raise AssertionError(f"Output mismatch for {launchers[i]} running {script}")
            samples[i].append(elapsed)
    wait_for_workers(root)
    wins = sum(a > b for a, b in zip(old, new))
    local, child, compiles, hits, native = checks[1]
    print(f"{script.name:22} {jobs:5} {median(old):9.3f} {median(new):9.3f} {wins:2}/{pairs}"
          f" {local:5} {child:5} {compiles:5} {hits:5} {checks[0][-1]:6} {native:6}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("scripts", nargs="+", type=Path)
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--jobs", nargs="+", type=int, default=[1, 300])
    parser.add_argument("--write-bytecode", action="store_true")
    args = parser.parse_args()
    if min(args.pairs, *args.jobs) < 1:
        parser.error("pairs and job counts must be positive")
    launchers = [p.resolve(strict=True) for p in (args.previous, args.candidate)]
    print("Script                  Jobs    Old ms    New ms  Wins Local Child Build Reuse Native old/new")
    with tempfile.TemporaryDirectory(prefix="recompyler-jobs-") as folder:
        for index, path in enumerate(args.scripts):
            for n in args.jobs:
                compare(path.resolve(strict=True), launchers, n, args.pairs,
                        Path(folder) / str(index) / str(n), args.write_bytecode)


if __name__ == "__main__":
    main()

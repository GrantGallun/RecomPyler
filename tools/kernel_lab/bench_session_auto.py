"""Check all outputs against stock Python and time the automatic session policy."""
import argparse
from itertools import permutations
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from bench import wait_for_worker

MIXED = """import sys
import numpy as np
if sys.argv[1] == 'reset':
    import job_counter
    job_counter.calls += 1
    print(job_counter.calls, flush=True)
if sys.argv[1] == 'exit':
    import atexit
    atexit.register(sys.stdout.buffer.write, b'!')
x = np.linspace(float(sys.argv[2]), 0.95, 65537)
for i in range(64):
    x = 3.72 * x * (1.0 - x)
sys.stdout.buffer.write(x.tobytes())
"""
SCALAR = """def total(n):
    acc = 0
    for i in range(n):
        acc += (i*i) % 97
    return acc
print(total(5000000))
"""


def compare(root, launcher, name, rounds):
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    for key in ("PYTHONPATH", "RECOMPYLER_ARRAY_SIMD", "PYTHONOPTIMIZE", "RECOMPYLER_JIT"):
        env.pop(key, None)
    script = root / (name + ".py")
    mixed = name == "mixed"
    script.write_text(MIXED if mixed else SCALAR, encoding="utf8")
    (root / "job_counter.py").write_text("calls = 0\n", encoding="utf8")
    rows = [[kind, str(0.05 + i / 100)] for i, kind in enumerate(
        ["plain", "reset", "plain", "exit"] * 2)] if mixed else [[]] * 12
    expected = b"".join(subprocess.check_output([sys.executable, script, *row], env=env)
                        for row in rows)
    times = {key: [] for key in ("process", "local" if mixed else "shared", "auto")}
    repeats = {"process": [], "auto": []}
    for trial, order in enumerate(permutations(times)):
        if trial >= rounds:
            break
        for mode in order:
            command = [launcher, "session", "--state", mode, "--stats", "--jobs", "-"]
            if mixed:
                command.append("--arrays")
            payload = b"".join((json.dumps({"state": "process", "args": row}
                                            if mode == "local" and row[0] == "exit" else row)
                                  + "\n").encode() for row in rows)
            cache = root / f"{name}-{trial}-{mode}"
            settings = dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache))
            start = perf_counter_ns()
            r = subprocess.run([*command, script], env=settings, input=payload, capture_output=True,
                               check=True, timeout=90)
            times[mode].append((perf_counter_ns() - start) / 1e6)
            wait_for_worker(cache)
            if r.stdout != expected:
                raise RuntimeError(f"{mode}: output mismatch")
            if mixed and r.stderr.count(b"backend=avx2") != len(rows):
                raise RuntimeError(r.stderr)
            logs = [s for s in r.stderr.decode(errors="replace").splitlines()
                    if s.startswith("[recompyler] job=")]
            if len(logs) != len(rows):
                raise RuntimeError(r.stderr)
            if mode == "auto":
                routes = [s.split("state=")[1].split()[0] for s in logs]
                if mixed and routes != ["shared", "local", "shared", "process"] * 2:
                    raise RuntimeError(logs)
                print(name, trial + 1, *routes, flush=True)
            if not mixed and mode in repeats:
                start = perf_counter_ns()
                again = subprocess.run([*command, script], env=settings, input=payload, capture_output=True,
                                       check=True, timeout=90)
                repeats[mode].append((perf_counter_ns() - start) / 1e6)
                wait_for_worker(cache)
                if again.stdout != expected:
                    raise RuntimeError(f"{mode}: repeat output mismatch")
                if mode == "auto":
                    print("cached process choices", again.stderr.count(b"reason=cached-faster"), flush=True)
    for mode, samples in times.items():
        print(f"{name} {mode}: {median(samples):.2f} ms, "
              f"{median(samples)/median(times['auto']):.3f}x vs auto", flush=True)
    if not mixed:
        for mode, samples in repeats.items():
            print(f"{name} repeat {mode}: {median(samples):.2f} ms", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("launcher", type=Path)
    parser.add_argument("--rounds", type=int, choices=range(1, 7), default=6)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="rp auto ") as tmp:
        for case in ("mixed", "scalar"):
            compare(Path(tmp), args.launcher, case, args.rounds)

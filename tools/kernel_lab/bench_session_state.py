"""Compare fresh interpreters with selective isolation on a stateful workload."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Timer
from time import perf_counter_ns

from bench import wait_for_worker

SCRIPT = """import sys, atexit, helper
import numpy as np
if sys.argv[2] == 'isolated':
    assert not hasattr(sys, '_earlier_job')
    atexit.register(sys.stdout.buffer.write, b'!')
else:
    sys._earlier_job = True
helper.calls += 1
x = np.linspace(float(sys.argv[1]), 0.95, 65537)
for i in range(64):
    x = 3.72 * x * (1.0 - x)
sys.stdout.buffer.write(bytes([helper.calls]) + x.tobytes())
"""


def example(root):
    script = root / "example.py"
    script.write_text(SCRIPT, encoding="utf8")
    (root / "helper.py").write_text("calls = 0\n", encoding="utf8")
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0", RECOMPYLER_ARRAY_LOOPS="1")
    for key in ("PYTHONPATH", "RECOMPYLER_ARRAY_SIMD", "PYTHONOPTIMIZE"):
        env.pop(key, None)
    return script, env


def ready(root, launcher, pairs):
    script, env = example(root)
    row = ["0.05", "ordinary"]
    request = (json.dumps(row) + "\n").encode()
    reference = subprocess.check_output([sys.executable, script, *row], env=env)
    times = [[], []]
    for pair in range(pairs):
        for side in (pair % 2, 1 - pair % 2):
            command = [launcher, "session", "--stats", "--arrays", "--state", "local"]
            if side:
                command.append("--preload-numpy")
            command.extend(["--jobs", "-", script])
            start = perf_counter_ns()
            with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as child:
                timeout = Timer(30, child.kill)
                timeout.start()
                try:
                    line = child.stderr.readline()
                    if b"session=ready" not in line or f"preload_numpy={side}".encode() not in line:
                        raise RuntimeError(line)
                    sent = perf_counter_ns()
                    child.stdin.write(request)
                    child.stdin.flush()
                    result = child.stdout.read(len(reference))
                    end = perf_counter_ns()
                    rest, log = child.communicate(timeout=10)
                    if child.returncode or result != reference or rest or b"backend=avx2" not in log:
                        raise RuntimeError(log)
                    times[side].append(((sent-start)/1e6, (end-sent)/1e6, (end-start)/1e6))
                finally:
                    timeout.cancel()
                    if child.poll() is None:
                        child.kill()
    for label, rows in zip(("lazy", "preload"), times):
        startup, request, total = map(median, zip(*rows))
        print(f"{label}: ready {startup:.3f} ms, first reply after ready {request:.3f} ms, "
              f"launch to reply {total:.3f} ms")


def overhead(root, launcher, pairs):
    """Measure the price of reimporting a small, stateless helper on each job."""
    script, env = example(root)
    script.write_text(SCRIPT.replace("helper.calls += 1", "helper.scale(1.0)"), encoding="utf8")
    (root / "helper.py").write_text("calls = 0\ndef scale(x): return x * 2.0\n", encoding="utf8")
    row = ["0.05", "ordinary"]
    count = 64
    expected = subprocess.check_output([sys.executable, script, *row], env=env) * count
    samples = {"shared": [], "local": []}
    for i in range(pairs):
        for mode in (list(samples) if i % 2 == 0 else list(reversed(samples))):
            command = [launcher, "session", "--stats", "--arrays", "--preload-numpy",
                       "--state", mode, "--repeat", str(count), script, *row]
            r = subprocess.run(command, env=env, capture_output=True, timeout=60, check=True)
            if r.stdout != expected or r.stderr.count(b"backend=avx2") != count:
                raise RuntimeError("incorrect output or backend")
            times = [float(line.split(b"wall_ms=")[1]) for line in r.stderr.splitlines()
                     if line.startswith(b"[recompyler] job=")]
            if len(times) != count:
                raise RuntimeError("missing job times")
            samples[mode].extend(times[1:])
    a, b = map(median, samples.values())
    print(f"Later jobs: shared {a:.3f} ms, local {b:.3f} ms, difference {b-a:+.3f} ms")


def compare(root, launcher, pairs, isolated):
    script, env = example(root)
    rows = [[str(0.05 + i / 100), "isolated" if isolated and i % 4 == 3 else "ordinary"]
            for i in range(8)]
    reference = b"".join(subprocess.check_output([sys.executable, script, *row],
                                               stdin=subprocess.DEVNULL, env=env) for row in rows)
    payload = b"".join((json.dumps({"state": "process", "args": row}
                                    if row[1] == "isolated" else row) + "\n").encode() for row in rows)
    timings = [[], []]
    for pair in range(pairs):
        for side in (pair % 2, 1 - pair % 2):
            cache = root / f"cache-{isolated}-{pair}-{side}"
            mode = "local" if side else "process"
            command = [launcher, "session", "--stats", "--arrays", "--state", mode, "--jobs", "-", script]
            start = perf_counter_ns()
            r = subprocess.run(command, input=payload, env=dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache)),
                               capture_output=True, timeout=60, check=True)
            timings[side].append((perf_counter_ns() - start) / 1e6)
            wait_for_worker(cache)
            if r.stdout != reference:
                raise RuntimeError(f"output or shutdown order mismatch for {mode}")
            processes = 8 if not side else 2 if isolated else 0
            if (r.stderr.count(b"state=process status=0") != processes
                    or r.stderr.count(b"backend=avx2") != 8):
                raise RuntimeError(r.stderr.decode(errors="replace"))
    baseline, candidate = map(median, timings)
    wins = sum(a > b for a, b in zip(*timings))
    print(f"{'mixed' if isolated else 'local'}: {baseline:.2f} vs {candidate:.2f} ms "
          f"({baseline / candidate:.2f}x, {wins}/{pairs} wins)", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("launcher", type=Path)
    parser.add_argument("--pairs", type=int, default=6)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--ready", action="store_true", help="compare first replies with and without preloading")
    modes.add_argument("--overhead", action="store_true", help="compare local resets with shared imports")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("use a positive pair count")
    with TemporaryDirectory(prefix="rp isolation ") as folder:
        if args.overhead:
            overhead(Path(folder), args.launcher, args.pairs)
        elif args.ready:
            ready(Path(folder), args.launcher, args.pairs)
        else:
            for mixed in (False, True):
                compare(Path(folder), args.launcher, args.pairs, mixed)
